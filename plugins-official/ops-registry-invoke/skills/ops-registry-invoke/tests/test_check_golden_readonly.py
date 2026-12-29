#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Unit tests for check_golden_readonly.py."""

import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "check_golden_readonly.py"
SPEC = importlib.util.spec_from_file_location("check_golden_readonly", SCRIPT_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


class _FakeDtype:
    def __init__(self, name, is_floating_point):
        self._name = name
        self.is_floating_point = is_floating_point

    def __str__(self):
        return self._name


def _flatten_vals(data):
    if not isinstance(data, list):
        return [data]
    out = []
    for item in data:
        out.extend(_flatten_vals(item))
    return out


def _infer_shape(data):
    if not isinstance(data, list):
        return ()
    if not data:
        return (0,)
    return (len(data),) + _infer_shape(data[0])


def _clone_nested(data):
    if isinstance(data, list):
        return [_clone_nested(item) for item in data]
    return data


class _FakeTensor:
    def __init__(self, data, dtype, raw_bytes=None):
        self.is_scalar = not isinstance(data, list)
        self.data = [data] if self.is_scalar else _clone_nested(data)
        self.shape = () if self.is_scalar else _infer_shape(data)
        self.dtype = dtype
        self.raw_bytes = raw_bytes

    def item(self):
        flat = _flatten_vals(self.data)
        if len(flat) != 1:
            raise ValueError("only one element tensors can be converted to Python scalars")
        return flat[0]

    def contiguous(self):
        return self

    def reshape(self, *shape):
        return self

    def view(self, target_dtype):
        if target_dtype is _FakeTorch.uint8:
            flat = _flatten_vals(self.data)
            if self.dtype.is_floating_point:
                packed = b"".join(struct.pack("<d", float(v)) for v in flat)
            else:
                packed = b"".join(struct.pack("<q", int(v)) for v in flat)
            return _FakeTensor([], target_dtype, raw_bytes=packed)
        return self

    def clone(self):
        return _FakeTensor(self.data[0] if self.is_scalar else self.data, self.dtype, raw_bytes=self.raw_bytes)

    def detach(self):
        return self

    def cpu(self):
        return self


class _FakeTorch:
    bfloat16 = _FakeDtype("torch.bfloat16", True)
    float32 = _FakeDtype("torch.float32", True)
    float16 = _FakeDtype("torch.float16", True)
    int32 = _FakeDtype("torch.int32", False)
    int64 = _FakeDtype("torch.int64", False)
    uint8 = _FakeDtype("torch.uint8", False)
    bool = _FakeDtype("torch.bool", False)

    @staticmethod
    def tensor(vals, dtype=None):
        return _FakeTensor(vals, dtype)

    @staticmethod
    def equal(a, b):
        if a.raw_bytes is not None and b.raw_bytes is not None:
            return a.raw_bytes == b.raw_bytes
        return a.data == b.data


class TestCheckGoldenReadonly(unittest.TestCase):
    def test_inplace_pre_compare_mutation_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class BadGolden:
    @staticmethod
    def pre_compare(golden_out, actual_out):
        golden_out[golden_out == 0] = 0.0
        actual_out[actual_out == 0] = 0.0
        return golden_out, actual_out

__spec__ = {"DemoOp": "BadGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertEqual(len(findings), 2)
            self.assertEqual(findings[0]["hook"], "pre_compare")

    def test_inplace_compare_mutation_and_out_kwarg_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class BadCompareGolden:
    @staticmethod
    def compare(golden_out, actual_out, compare_context=None):
        g = golden_out
        g[0] = 0.0
        return {"pass": True, "precision": "PASS", "error_info": ""}

__spec__ = {"DemoOp": "BadCompareGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["hook"], "compare")

            out_kw = _write(
                Path(tmp) / "out_kw.py",
                """
import numpy as np

class OutKwCompareGolden:
    @staticmethod
    def compare(x, y):
        np.abs(x, out=x)
        return {"pass": True, "precision": "PASS"}

__spec__ = {"DemoOp": "OutKwCompareGolden"}
""",
            )
            findings_out = MOD.check_golden_readonly(out_kw)
            self.assertTrue(any(f["check"] == "ast_inplace_out_arg" for f in findings_out), findings_out)

    def test_ordered_ast_catches_write_before_later_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class OrderBugGolden:
    def compare(x, y):
        if x.dtype == y.dtype:
            x[0] = 0
        x = x.copy()
        return {"pass": True}

__spec__ = {"DemoOp": "OrderBugGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["check"], "ast_inplace_write")

    def test_ordered_ast_allows_write_after_copy_in_both_branches(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class SafeBranchCopyGolden:
    @staticmethod
    def compare(x, y):
        if hasattr(x, "detach"):
            x = x.detach().cpu().clone()
        else:
            x = x.astype(y.dtype, copy=True)
        x[0] = 0
        return {"pass": True}

__spec__ = {"DemoOp": "SafeBranchCopyGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(golden), [])

    def test_varargs_inplace_mutation_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class VarArgsBadGolden:
    def compare(*outputs):
        outputs[0][0] = 0
        return {"pass": True}

__spec__ = {"DemoOp": "VarArgsBadGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["hook"], "compare")

    def test_inplace_sort_and_byteswap_semantics(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_sort = _write(
                Path(tmp) / "bad_sort.py",
                """
class TopKLikeBadGolden:
    def pre_compare(actual, golden):
        actual.sort()
        return actual, golden

__spec__ = {"DemoOp": "TopKLikeBadGolden"}
""",
            )
            findings = MOD.check_golden_readonly(bad_sort)
            self.assertTrue(any(f["check"] == "ast_inplace_method" for f in findings), findings)

            safe_byteswap = _write(
                Path(tmp) / "safe_byteswap.py",
                """
class SafeByteswapGolden:
    @staticmethod
    def pre_compare(actual, golden):
        if hasattr(actual, "detach"):
            return actual.detach().cpu().clone(), golden.detach().cpu().clone()
        return actual.byteswap(inplace=False), golden.byteswap()

__spec__ = {"DemoOp": "SafeByteswapGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(safe_byteswap), [])

            bad_byteswap = _write(
                Path(tmp) / "bad_byteswap.py",
                """
class BadByteswapGolden:
    @staticmethod
    def pre_compare(actual, golden):
        actual.byteswap(inplace=True)
        return actual, golden

__spec__ = {"DemoOp": "BadByteswapGolden"}
""",
            )
            findings_bs = MOD.check_golden_readonly(bad_byteswap)
            self.assertTrue(any(f["check"] == "ast_inplace_method" for f in findings_bs), findings_bs)

    def test_container_slot_copy_then_mutate_passes_while_uncopied_slot_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = _write(
                Path(tmp) / "good_slot.py",
                """
class SafeSlotGolden:
    @staticmethod
    def pre_compare(*outputs):
        result = list(outputs)
        x = result[0]
        result[0] = x.detach().cpu().clone() if hasattr(x, "detach") else x.copy()
        result[0][result[0] == 0] = 0
        return result

__spec__ = {"DemoOp": "SafeSlotGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(good), [])

            bad = _write(
                Path(tmp) / "bad_slot.py",
                """
class BadUncopiedSlotGolden:
    @staticmethod
    def pre_compare(*outputs):
        result = list(outputs)
        x = result[0]
        result[0] = x.detach().cpu().clone() if hasattr(x, "detach") else x.copy()
        result[1][0] = 0
        return result

__spec__ = {"DemoOp": "BadUncopiedSlotGolden"}
""",
            )
            findings = MOD.check_golden_readonly(bad)
            self.assertTrue(any(f["check"] == "ast_inplace_write" for f in findings), findings)

    def test_local_copy_helper_with_local_var_allowed_while_alias_helper_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = _write(
                Path(tmp) / "helper_local_var.py",
                """
def _safe_copy(arr):
    if hasattr(arr, "detach"):
        buf = arr.detach().cpu().clone()
    else:
        buf = arr.copy()
    return buf

class HelperLocalCopyGolden:
    @staticmethod
    def pre_compare(actual, golden):
        a = _safe_copy(actual)
        g = _safe_copy(golden)
        a[a == 0] = 0
        g[g == 0] = 0
        return a, g

__spec__ = {"DemoOp": "HelperLocalCopyGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(good), [])

            bad = _write(
                Path(tmp) / "helper_alias.py",
                """
def _alias(arr):
    buf = arr
    return buf

class HelperAliasGolden:
    @staticmethod
    def pre_compare(actual, golden):
        a = _alias(actual)
        a[0] = 0
        return a, golden

__spec__ = {"DemoOp": "HelperAliasGolden"}
""",
            )
            findings = MOD.check_golden_readonly(bad)
            self.assertTrue(any(f["check"] == "ast_inplace_write" for f in findings), findings)

    def test_ttk_plain_and_varargs_and_multi_output_pre_compare_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
def _safe_copy(arr):
    return arr.detach().cpu().clone() if hasattr(arr, "detach") else arr.copy()

class TtkPlainGolden:
    def pre_compare(x, y):
        return _safe_copy(x), _safe_copy(y)

class VarArgsSafeGolden:
    def pre_compare(*args):
        return tuple(_safe_copy(a) for a in args)

class MultiOutputSafeGolden:
    def pre_compare(o1, o2, g1, g2):
        return _safe_copy(o1), _safe_copy(o2), _safe_copy(g1), _safe_copy(g2)

__spec__ = {
    "OpPlain": "TtkPlainGolden",
    "OpVar": "VarArgsSafeGolden",
    "OpMulti": "MultiOutputSafeGolden",
}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(golden), [])

    def test_ttk_required_init_args_without_hook_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class NeedsInitArgsGolden:
    def __init__(self, required_arg):
        self.required_arg = required_arg

__spec__ = {"DemoOp": "NeedsInitArgsGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(golden), [])

    def test_copy_before_modify_static_pre_compare_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class GoodGolden:
    @staticmethod
    def pre_compare(golden_out, actual_out):
        g = golden_out.detach().cpu().clone() if hasattr(golden_out, "detach") else golden_out.copy()
        a = actual_out.detach().cpu().clone() if hasattr(actual_out, "detach") else actual_out.copy()
        g[g == 0] = 0.0
        a[a == 0] = 0.0
        return g, a

__spec__ = {"DemoOp": "GoodGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(golden), [])

    def test_ast_torch_inplace_method_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
class TorchInplaceBadGolden:
    @staticmethod
    def pre_compare(actual, golden):
        actual.masked_fill_(actual == 0, 0.0)
        return actual, golden

__spec__ = {"DemoOp": "TorchInplaceBadGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["check"], "ast_inplace_method")

    def test_unbound_self_and_self_varargs_return_len_fail_matching_ttk(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                unbound = _write(
                    Path(tmp) / "unbound_self.py",
                    """
class UnboundSelfGolden:
    def pre_compare(self, actual, golden):
        return actual.detach().cpu().clone(), golden.detach().cpu().clone()

__spec__ = {"DemoOp": "UnboundSelfGolden"}
""",
                )
                findings = MOD.check_golden_readonly(unbound, num_outputs=1)
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0]["check"], "runtime_torch_probe_error")

                self_varargs = _write(
                    Path(tmp) / "self_varargs.py",
                    """
class SelfVarargsGolden:
    def pre_compare(self, *outputs):
        return outputs

__spec__ = {"DemoOp": "SelfVarargsGolden"}
""",
                )
                findings2 = MOD.check_golden_readonly(self_varargs, num_outputs=1)
                self.assertEqual(len(findings2), 1)
                self.assertEqual(findings2[0]["check"], "runtime_probe_return_contract_error")
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_chained_pre_compare_to_compare_and_deferred_compare_context(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                chained = _write(
                    Path(tmp) / "chained.py",
                    """
class ChainedHooksGolden:
    @staticmethod
    def pre_compare(actual, golden):
        return [actual.detach().cpu().clone().data], [golden.detach().cpu().clone().data]

    @staticmethod
    def compare(actual, golden):
        assert isinstance(actual[0], list) and isinstance(golden[0], list)
        return {"pass": True, "precision": "PASS", "error_info": ""}

__spec__ = {"Chained": "ChainedHooksGolden"}
""",
                )
                findings, deferred = MOD.check_golden_readonly_detailed(chained)
                self.assertEqual(findings, [])
                self.assertEqual(deferred, [])

                ctx_cmp = _write(
                    Path(tmp) / "ctx_cmp.py",
                    """
class ContextCompareGolden:
    @staticmethod
    def compare(actual, golden, *, compare_context):
        _ = compare_context.attributes["axis"]
        return {"pass": True, "precision": "PASS", "error_info": ""}

__spec__ = {"CtxOp": "ContextCompareGolden"}
""",
                )
                findings_ctx, deferred_ctx = MOD.check_golden_readonly_detailed(ctx_cmp)
                self.assertEqual(findings_ctx, [])
                self.assertEqual(len(deferred_ctx), 1)
                self.assertIn("compare_context", deferred_ctx[0])
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_heterogeneous_multi_output_spec_and_no_silent_value_error(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                spec = _write(
                    Path(tmp) / "spec.yaml",
                    """
op:
  name: data_and_count
outputs:
  - name: y
    dtype_rule: x.dtype
    shape_rule: x.shape
  - name: count
    dtype_rule: int32
    shape_rule: ()
""",
                )
                out_specs = MOD.parse_spec_outputs(spec)
                self.assertEqual(len(out_specs), 2)
                self.assertFalse(out_specs[0].is_scalar_int)
                self.assertTrue(out_specs[1].is_scalar_int)

                good_hetero = _write(
                    Path(tmp) / "good_hetero.py",
                    """
class DataAndCountGolden:
    @staticmethod
    def pre_compare(*outputs):
        y, cnt, ref_y, ref_cnt = outputs
        _ = cnt.item()
        _ = ref_cnt.item()
        return (
            y.detach().cpu().clone(),
            cnt.detach().cpu().clone(),
            ref_y.detach().cpu().clone(),
            ref_cnt.detach().cpu().clone(),
        )

__spec__ = {"DataAndCount": "DataAndCountGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(good_hetero, output_specs=out_specs), [])

                # Wrong arity (1 output -> 2 args) must FAIL rather than silently swallowing ValueError.
                bad_unpack = MOD.check_golden_readonly(good_hetero, num_outputs=1)
                self.assertTrue(any(f["check"] == "runtime_torch_probe_error" for f in bad_unpack), bad_unpack)

                # Mutate-then-raise ValueError must report readonly mutation.
                mut_then_raise = _write(
                    Path(tmp) / "mut_raise.py",
                    """
def _clobber_neg_zero(t):
    t.data[1] = 0.0

class MutRaiseGolden:
    @staticmethod
    def pre_compare(x, y):
        _clobber_neg_zero(x)
        raise ValueError("after mutation")

__spec__ = {"Op": "MutRaiseGolden"}
""",
                )
                findings_mr = MOD.check_golden_readonly(mut_then_raise)
                self.assertTrue(any(f["check"] == "runtime_torch_readonly_probe" for f in findings_mr), findings_mr)
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_context_free_compare_mutation_and_all_four_torch_dtypes(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                mut_cmp = _write(
                    Path(tmp) / "compare_mut.py",
                    """
def _helper_mutate(t):
    t.data[1] = 0.0

class CompareMutBad:
    @staticmethod
    def compare(actual, golden):
        _helper_mutate(actual)
        return {"pass": True, "precision": "PASS", "error_info": ""}

__spec__ = {"Bad": "CompareMutBad"}
""",
                )
                findings = MOD.check_golden_readonly(mut_cmp)
                self.assertTrue(any(f["check"] == "runtime_torch_readonly_probe" for f in findings), findings)

                seen_file = Path(tmp) / "seen.txt"
                dtype_tracker = _write(
                    Path(tmp) / "dtype_tracker.py",
                    f"""
class TrackDtypes:
    @staticmethod
    def pre_compare(x, y):
        with open({str(seen_file)!r}, "a", encoding="utf-8") as fh:
            fh.write(str(x.dtype) + "\\n")
        return x.detach().cpu().clone(), y.detach().cpu().clone()

__spec__ = {{"Track": "TrackDtypes"}}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(dtype_tracker), [])
                called = seen_file.read_text(encoding="utf-8").splitlines()
                self.assertEqual(called, ["torch.bfloat16", "torch.float32", "torch.float16", "torch.int32"])
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_require_torch_fails_when_torch_unavailable(self):
        orig_torch, orig_err = MOD.torch, MOD.TORCH_IMPORT_ERROR
        try:
            MOD.torch = None
            MOD.TORCH_IMPORT_ERROR = "ModuleNotFoundError: No module named 'torch'"
            with tempfile.TemporaryDirectory() as tmp:
                golden = _write(
                    Path(tmp) / "plain.py",
                    'class PlainGolden:\n    pass\n\n__spec__ = {"DemoOp": "PlainGolden"}\n',
                )
                findings = MOD.check_golden_readonly(golden, require_torch=True)
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0]["check"], "runtime_torch_unavailable")
                self.assertIn("ModuleNotFoundError", findings[0]["message"])
        finally:
            MOD.torch, MOD.TORCH_IMPORT_ERROR = orig_torch, orig_err

    def test_runtime_helper_inplace_mutation_caught_when_numpy_present(self):
        if MOD.np is None:
            self.skipTest("numpy not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
def _mutate(arr):
    arr[0] = 0

class HelperMutateGolden:
    @staticmethod
    def pre_compare(actual, golden):
        _mutate(actual)
        return actual, golden

__spec__ = {"DemoOp": "HelperMutateGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertTrue(any(f["check"] == "runtime_readonly_probe" for f in findings), findings)

    def test_bare_np_array_copy_and_dot_copy_fail_when_torch_present(self):
        if MOD.np is None or MOD.torch is None:
            self.skipTest("numpy and torch are required for live torch.bfloat16 probe test")
        with tempfile.TemporaryDirectory() as tmp:
            bad_np = _write(
                Path(tmp) / "bad_np.py",
                """
import numpy as np

class BareNpCopyGolden:
    @staticmethod
    def pre_compare(*outputs):
        return [np.array(arr, copy=True) for arr in outputs]

__spec__ = {"DemoOp": "BareNpCopyGolden"}
""",
            )
            findings = MOD.check_golden_readonly(bad_np)
            self.assertTrue(any(f["check"] == "runtime_torch_probe_error" for f in findings), findings)

            bad_copy = _write(
                Path(tmp) / "bad_copy.py",
                """
class BareDotCopyGolden:
    @staticmethod
    def pre_compare(actual, golden):
        return actual.copy(), golden.copy()

__spec__ = {"DemoOp": "BareDotCopyGolden"}
""",
            )
            findings2 = MOD.check_golden_readonly(bad_copy)
            self.assertTrue(any(f["check"] == "runtime_torch_probe_error" for f in findings2), findings2)

    def test_torch_helper_inplace_neg_zero_mutation_caught_when_torch_present(self):
        if MOD.torch is None:
            self.skipTest("torch is required for live torch.Tensor bitwise mutation test")
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                """
def _clobber_neg_zero(t):
    t[t == 0] = 0.0

class TorchBitwiseMutateGolden:
    @staticmethod
    def pre_compare(actual, golden):
        _clobber_neg_zero(actual)
        return actual, golden

__spec__ = {"DemoOp": "TorchBitwiseMutateGolden"}
""",
            )
            findings = MOD.check_golden_readonly(golden)
            self.assertTrue(any(f["check"] == "runtime_torch_readonly_probe" for f in findings), findings)

    def test_chained_copy_and_copy_comprehension_allowed_while_uncopied_views_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            good_chain = _write(
                Path(tmp) / "good_chain.py",
                """
import numpy as np

class ChainedCopyGolden:
    @staticmethod
    def pre_compare(actual, golden):
        if hasattr(actual, "detach"):
            a = actual.detach().cpu().clone()
            g = golden.detach().cpu().clone()
        else:
            a = np.array(actual, copy=True).reshape(-1)
            g = golden.copy().ravel()
            a[a == 0] = 0
            g[g == 0] = 0
        return a, g

class CompCopyGolden:
    @staticmethod
    def pre_compare(*args):
        if hasattr(args[0], "detach"):
            copied = [a.detach().cpu().clone() for a in args]
        else:
            copied = [np.array(a, copy=True).reshape(a.shape) for a in args]
            copied[0][0] = 0
            for item in copied:
                item[0] = 0
        return copied

__spec__ = {"ChainOp": "ChainedCopyGolden", "CompOp": "CompCopyGolden"}
""",
            )
            self.assertEqual(MOD.check_ast_inplace_mutation(good_chain), [])

            bad_view = _write(
                Path(tmp) / "bad_view.py",
                """
import numpy as np

class UncopiedViewGolden:
    @staticmethod
    def pre_compare(actual, golden):
        a = actual.reshape(-1)
        g = np.array(golden, copy=False).reshape(-1)
        a[0] = 0
        g[0] = 0
        return a, g

class UncopiedCompGolden:
    @staticmethod
    def pre_compare(*args):
        views = [a.reshape(-1) for a in args]
        views[0][0] = 0
        return views

__spec__ = {"BadView": "UncopiedViewGolden", "BadComp": "UncopiedCompGolden"}
""",
            )
            findings = MOD.check_ast_inplace_mutation(bad_view)
            self.assertEqual(len(findings), 3, findings)

    def test_int_only_and_2d_hooks_pass_while_bfloat16_type_error_still_fails(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                int_only = _write(
                    Path(tmp) / "int_only.py",
                    """
class IntBitwiseGolden:
    @staticmethod
    def pre_compare(actual, golden):
        if actual.dtype.is_floating_point:
            raise RuntimeError("bitwise_and_cpu not implemented for float")
        return actual.detach().cpu().clone(), golden.detach().cpu().clone()

__spec__ = {"BitOp": "IntBitwiseGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(int_only), [])

                # Integer-only spec filters out float/bfloat16 probes completely.
                int_spec = _write(
                    Path(tmp) / "int_spec.yaml",
                    """
op:
  name: bit_and
outputs:
  - name: y
    dtype_rule: y.dtype = np.int32
dtype_policy:
  supported_combinations:
    - {inputs: {x: int32}, outputs: {y: int32}}
""",
                )
                int_specs = MOD.parse_spec_outputs(int_spec)
                self.assertEqual(int_specs[0].allowed_dtypes, frozenset({"int32"}))
                strict_int = _write(
                    Path(tmp) / "strict_int.py",
                    """
class StrictIntGolden:
    @staticmethod
    def pre_compare(actual, golden):
        if actual.dtype.is_floating_point:
            raise TypeError("float unsupported")
        return actual.detach().cpu().clone(), golden.detach().cpu().clone()

__spec__ = {"BitOp": "StrictIntGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(strict_int, output_specs=int_specs), [])
                # Without --spec, torch.bfloat16 TypeError MUST still hard-fail.
                bf16_fail = MOD.check_golden_readonly(strict_int)
                self.assertTrue(any(f["check"] == "runtime_torch_probe_error" for f in bf16_fail), bf16_fail)

                # 2D hook recovers via 2D probe fallback; 2D mutation is still caught.
                two_d = _write(
                    Path(tmp) / "two_d.py",
                    """
class TwoDimGolden:
    @staticmethod
    def pre_compare(actual, golden):
        _ = actual.shape[1]
        return actual.detach().cpu().clone(), golden.detach().cpu().clone()

__spec__ = {"MatOp": "TwoDimGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(two_d), [])

                two_d_mut = _write(
                    Path(tmp) / "two_d_mut.py",
                    """
def _clobber_2d(t):
    t.data[0][0] = 99.0

class TwoDimMutGolden:
    @staticmethod
    def pre_compare(actual, golden):
        _ = actual.shape[1]
        _clobber_2d(actual)
        return actual, golden

__spec__ = {"MatOp": "TwoDimMutGolden"}
""",
                )
                mut_findings = MOD.check_golden_readonly(two_d_mut)
                self.assertTrue(
                    any(f["check"] == "runtime_torch_readonly_probe" for f in mut_findings),
                    mut_findings,
                )
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_numpy_int_bitwise_and_2d_hooks_when_numpy_present(self):
        if MOD.np is None:
            self.skipTest("numpy not installed in this Python environment")
        orig_torch = MOD.torch
        try:
            MOD.torch = None
            with tempfile.TemporaryDirectory() as tmp:
                np_int = _write(
                    Path(tmp) / "np_int.py",
                    """
class NpBitwiseGolden:
    @staticmethod
    def pre_compare(actual, golden):
        a = actual.copy()
        g = golden.copy()
        _ = a & 1
        return a, g

__spec__ = {"NpBit": "NpBitwiseGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(np_int), [])

                np_2d = _write(
                    Path(tmp) / "np_2d.py",
                    """
class NpTwoDimGolden:
    @staticmethod
    def pre_compare(actual, golden):
        _ = actual[:, 1]
        return actual.copy(), golden.copy()

__spec__ = {"Np2D": "NpTwoDimGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(np_2d), [])
        finally:
            MOD.torch = orig_torch

    def test_torch_int_bitwise_and_2d_hooks_when_torch_present(self):
        if MOD.torch is None:
            self.skipTest("torch is required for live torch int/2D probe test")
        with tempfile.TemporaryDirectory() as tmp:
            th_int = _write(
                Path(tmp) / "th_int.py",
                """
class TorchBitwiseGolden:
    @staticmethod
    def pre_compare(actual, golden):
        a = actual.detach().cpu().clone() if hasattr(actual, "detach") else actual.copy()
        g = golden.detach().cpu().clone() if hasattr(golden, "detach") else golden.copy()
        _ = a & 1
        return a, g

__spec__ = {"ThBit": "TorchBitwiseGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(th_int), [])

            th_2d = _write(
                Path(tmp) / "th_2d.py",
                """
class TorchTwoDimGolden:
    @staticmethod
    def pre_compare(actual, golden):
        _ = actual[:, 1]
        a = actual.detach().cpu().clone() if hasattr(actual, "detach") else actual.copy()
        g = golden.detach().cpu().clone() if hasattr(golden, "detach") else golden.copy()
        return a, g

__spec__ = {"Th2D": "TorchTwoDimGolden"}
""",
            )
            self.assertEqual(MOD.check_golden_readonly(th_2d), [])

            # Real Torch 0-D scalar int output must snapshot bytes cleanly via reshape(-1).
            scalar_spec = _write(
                Path(tmp) / "scalar_spec.yaml",
                """
op:
  name: data_and_count
outputs:
  - name: y
    dtype_rule: x.dtype
    shape_rule: x.shape
  - name: count
    dtype_rule: int32
    shape_rule: ()
dtype_policy:
  supported_combinations:
    - {inputs: {x: float32}, outputs: {y: float32, count: int32}}
    - {inputs: {x: bfloat16}, outputs: {y: bfloat16, count: int32}}
""",
            )
            scalar_golden = _write(
                Path(tmp) / "scalar_golden.py",
                """
class RealTorchScalarCountGolden:
    @staticmethod
    def pre_compare(y, cnt, ref_y, ref_cnt):
        _ = cnt.item()
        _ = ref_cnt.item()
        if hasattr(y, "detach"):
            return (
                y.detach().cpu().clone(),
                cnt.detach().cpu().clone(),
                ref_y.detach().cpu().clone(),
                ref_cnt.detach().cpu().clone(),
            )
        return y.copy(), cnt.copy(), ref_y.copy(), ref_cnt.copy()

__spec__ = {"DataAndCount": "RealTorchScalarCountGolden"}
""",
            )
            out_specs = MOD.parse_spec_outputs(scalar_spec)
            self.assertEqual(MOD.check_golden_readonly(scalar_golden, output_specs=out_specs), [])

    def test_container_augassign_fill_shallow_copy_and_copy_none_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = _write(
                Path(tmp) / "bad_edge.py",
                """
import numpy as np

class BadCompAug:
    @staticmethod
    def pre_compare(*args):
        views = [a.reshape(-1) for a in args]
        views[0] += 1
        return views

class BadCompFill:
    @staticmethod
    def pre_compare(*args):
        views = [a.reshape(-1) for a in args]
        views[0].fill(1)
        return views

class BadShallowCopy:
    @staticmethod
    def pre_compare(*args):
        shallow = list(args).copy()
        shallow[0][0] = 0
        return shallow

class BadCopyNone:
    @staticmethod
    def pre_compare(a, g):
        x = np.array(a, copy=None).reshape(-1)
        x[0] = 0
        return x, g

__spec__ = {
    "A": "BadCompAug",
    "B": "BadCompFill",
    "C": "BadShallowCopy",
    "D": "BadCopyNone",
}
""",
            )
            findings = MOD.check_ast_inplace_mutation(bad)
            self.assertEqual(len(findings), 4, findings)

    def test_hetero_combo_preserved_and_chained_compare_alias_caught(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                hetero_spec = _write(
                    Path(tmp) / "hetero.yaml",
                    """
op:
  name: topk_demo
outputs:
  - name: values
    dtype_rule: x.dtype
  - name: indices
    dtype_rule: int32
dtype_policy:
  supported_combinations:
    - {inputs: {x: float32}, outputs: {values: float32, indices: int32}}
""",
                )
                hetero_golden = _write(
                    Path(tmp) / "hetero_golden.py",
                    """
class HeteroStrictGolden:
    @staticmethod
    def pre_compare(v, idx, rv, ridx):
        if not v.dtype.is_floating_point:
            raise TypeError("values must be floating point")
        return (
            v.detach().cpu().clone(),
            idx.detach().cpu().clone(),
            rv.detach().cpu().clone(),
            ridx.detach().cpu().clone(),
        )

__spec__ = {"TopKDemo": "HeteroStrictGolden"}
""",
                )
                h_specs = MOD.parse_spec_outputs(hetero_spec)
                self.assertEqual(MOD.check_golden_readonly(hetero_golden, output_specs=h_specs), [])

                alias_cmp = _write(
                    Path(tmp) / "alias_cmp.py",
                    """
def _clobber(t):
    t.data[0] = 99.0

class AliasCompareGolden:
    @staticmethod
    def pre_compare(a, g):
        return a, g

    @staticmethod
    def compare(a, g):
        _clobber(a)
        return {"pass": True, "precision": "PASS", "error_info": ""}

__spec__ = {"AliasCmp": "AliasCompareGolden"}
""",
                )
                alias_findings = MOD.check_golden_readonly(alias_cmp)
                self.assertTrue(
                    any(f["check"] == "runtime_torch_readonly_probe" for f in alias_findings),
                    alias_findings,
                )
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_fixed_output_rank_enforced_and_rank5_counts_block_combo_supported(self):
        orig_torch, orig_np = MOD.torch, MOD.np
        try:
            MOD.torch = _FakeTorch
            MOD.np = None
            with tempfile.TemporaryDirectory() as tmp:
                rank2_spec = _write(
                    Path(tmp) / "rank2.yaml",
                    """
op:
  name: rank2_op
outputs:
  - name: y
    dtype_rule: float32
    shape_bounds:
      output_rank: 2
""",
                )
                rank3_hook = _write(
                    Path(tmp) / "rank3_hook.py",
                    """
class BadRank3Hook:
    @staticmethod
    def pre_compare(a, g):
        _ = a.shape[2]
        return a.detach().cpu().clone(), g.detach().cpu().clone()

__spec__ = {"Rank2Op": "BadRank3Hook"}
""",
                )
                r2_specs = MOD.parse_spec_outputs(rank2_spec)
                r2_findings = MOD.check_golden_readonly(rank3_hook, output_specs=r2_specs)
                self.assertTrue(
                    any(f["check"] == "runtime_torch_probe_error" for f in r2_findings),
                    r2_findings,
                )

                rank5_spec = _write(
                    Path(tmp) / "rank5.yaml",
                    """
op:
  name: rank5_counts
outputs:
  - name: y
    dtype_rule: float32
    shape_bounds:
      output_rank: 5
  - name: counts
    dtype_rule: int32
    shape_rule: (batch,)
    shape_bounds:
      output_rank: 1
dtype_policy:
  supported_combinations:
    - inputs:
        x: float32
      outputs:
        y: float32
        counts: int32
# commented fake combo: outputs: {y: int32, counts: int32}
""",
                )
                r5_specs = MOD.parse_spec_outputs(rank5_spec)
                self.assertEqual(r5_specs[0].probe_rank, 5)
                self.assertFalse(r5_specs[1].is_scalar_int)
                self.assertEqual(r5_specs[0].combo_dtypes, ("float32",))
                rank5_hook = _write(
                    Path(tmp) / "rank5_hook.py",
                    """
class Rank5AndCountsGolden:
    @staticmethod
    def pre_compare(y, cnts, ry, rcnts):
        _ = y.shape[4]
        _ = cnts.data[0]
        if not y.dtype.is_floating_point:
            raise TypeError("y must stay float32")
        return (
            y.detach().cpu().clone(),
            cnts.detach().cpu().clone(),
            ry.detach().cpu().clone(),
            rcnts.detach().cpu().clone(),
        )

__spec__ = {"Rank5Counts": "Rank5AndCountsGolden"}
""",
                )
                self.assertEqual(MOD.check_golden_readonly(rank5_hook, output_specs=r5_specs), [])
        finally:
            MOD.torch, MOD.np = orig_torch, orig_np

    def test_named_shallow_copy_caught_and_shallow_slot_replace_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_named = _write(
                Path(tmp) / "bad_named.py",
                """
class BadNamedShallow:
    @staticmethod
    def pre_compare(*args):
        views = list(args)
        shallow = views.copy()
        shallow[0][0] = 17
        return shallow

__spec__ = {"BadNamed": "BadNamedShallow"}
""",
            )
            self.assertEqual(len(MOD.check_ast_inplace_mutation(bad_named)), 1)

            good_replace = _write(
                Path(tmp) / "good_replace.py",
                """
class GoodShallowSlotReplace:
    @staticmethod
    def pre_compare(*args):
        shallow = list(args).copy()
        shallow[0] = args[0].copy()
        shallow[0][0] = 17
        return shallow

__spec__ = {"GoodReplace": "GoodShallowSlotReplace"}
""",
            )
            self.assertEqual(MOD.check_ast_inplace_mutation(good_replace), [])

    def test_numpy_equal_shape_hetero_where_and_uint8_safe_when_numpy_present(self):
        if MOD.np is None:
            self.skipTest("numpy not installed in this Python environment")
        orig_torch = MOD.torch
        try:
            MOD.torch = None
            with tempfile.TemporaryDirectory() as tmp:
                spec = _write(
                    Path(tmp) / "hetero_eq.yaml",
                    """
op:
  name: hetero_eq
outputs:
  - name: values
    dtype_rule: x.dtype
    shape_rule: x.shape
  - name: indices
    dtype_rule: uint8
    shape_rule: x.shape
dtype_policy:
  supported_combinations:
    - {inputs: {x: float32}, outputs: {values: float32, indices: uint8}}
""",
                )
                golden = _write(
                    Path(tmp) / "hetero_eq.py",
                    """
import numpy as np

class HeteroEqGolden:
    @staticmethod
    def pre_compare(v, idx, rv, ridx):
        _ = np.where(idx >= 0, v, 0.0)
        return v.copy(), idx.copy(), rv.copy(), ridx.copy()

__spec__ = {"HeteroEq": "HeteroEqGolden"}
""",
                )
                specs = MOD.parse_spec_outputs(spec)
                self.assertEqual(MOD.check_golden_readonly(golden, output_specs=specs), [])
        finally:
            MOD.torch = orig_torch

    def test_no_pre_compare_passes_and_cli_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            golden = _write(
                Path(tmp) / "golden.py",
                'class PlainGolden:\n    pass\n\n__spec__ = {"DemoOp": "PlainGolden"}\n',
            )
            proc = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--golden", str(golden), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "PASS")
            self.assertEqual(payload["deferred_hooks"], [])


if __name__ == "__main__":
    unittest.main()
