# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""One msKPP scenario per process. Used only by the profile initializer."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from cost_model.mskpp_schema import SYNC_PIPES
from cost_model.operations import (
    PAYLOAD_TRANSFERS,
    REDUCTION_APIS,
    SCALAR_OPS,
    TRANSFERS,
    VECTOR_APIS,
)
from cost_model.profile import Primitive

MSKPP_DTYPES = {
    "float16": "FP16",
    "float32": "FP32",
    "bfloat16": "BF16",
    "int8": "INT8",
    "uint8": "UINT8",
    "int16": "INT16",
    "int32": "INT32",
    "int64": "INT64",
    "bool": "BOOL",
    "uint16": "UINT16",
    "uint32": "UINT32",
}


def _sync(mskpp, key):
    src, dst = (f"PIPE-{SYNC_PIPES[pipe][0]}" for pipe in key.path.split("->"))
    mskpp.set_flag(src, dst, 0)
    mskpp.wait_flag(src, dst, 0)


def _rendezvous_leader(key, mskpp):
    for peer in range(1, key.elements):
        mskpp.wait_flag(f"aiv{peer}_PIPE-MTE3", "aiv0_PIPE-MTE2", 0)
    for peer in range(1, key.elements):
        mskpp.set_flag("aiv0_PIPE-MTE2", f"aiv{peer}_PIPE-MTE2", 1)


def _rendezvous(mskpp, key):
    for core in range(key.elements):
        with mskpp.Core(f"aiv{core}"):
            if core == 0:
                _rendezvous_leader(key, mskpp)
            else:
                mskpp.set_flag(f"aiv{core}_PIPE-MTE3", "aiv0_PIPE-MTE2", 0)
                mskpp.wait_flag("aiv0_PIPE-MTE2", f"aiv{core}_PIPE-MTE2", 1)


def _vector(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    api_name, arity = VECTOR_APIS[key.op]
    api = getattr(mskpp, api_name)
    shape = [16, 16] if key.op == "Transpose16" else [key.elements]
    x = tensor("UB", dtype, shape, "ND", is_inited=True)
    out = tensor("UB", out_dtype, shape.copy(), "ND")
    if key.op == "Cast":
        api(x, out, out_dtype)()
    elif key.op in SCALAR_OPS:
        api(x, 1, out)()
    elif arity == 1:
        api(x, out)()
    else:
        y = tensor("UB", dtype, shape.copy(), "ND", is_inited=True)
        api(x, y, out)()


def _reduction(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    rows, width = key.dimensions
    x = tensor("UB", dtype, [rows, width], "ND", is_inited=True)
    out = tensor("UB", out_dtype, [rows], "ND")
    getattr(mskpp, REDUCTION_APIS[key.op])(x, out, width)()


def _broadcast(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    rows, width = key.dimensions
    x = tensor("UB", dtype, [rows, 1], "ND", is_inited=True)
    out = tensor("UB", out_dtype, [rows, width], "ND")
    mskpp.vbrcb(x, out, width)()


def _bit_sort(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    scores = tensor("UB", dtype, [32], "ND", is_inited=True)
    indices = tensor("UB", "UINT32", [32], "ND", is_inited=True)
    # The simulator models 64 FP16 lanes. The CostModel plan accounts for
    # the documented 32 eight-byte score/index records in real UB.
    metric_output = tensor("UB", dtype, [64], "ND")
    mskpp.vbitsort(scores, indices, metric_output)()


def _dequantize(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    x = tensor("UB", dtype, [key.elements], "ND", is_inited=True)
    out = tensor("UB", out_dtype, [key.elements], "ND")
    mskpp.vconv_deq(x, out, out_dtype)()


def _merge_sort(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    lanes = key.elements * (4 if dtype == "FP16" else 2)
    proposals = tensor("UB", dtype, [lanes], "ND", is_inited=True)
    descriptor = tensor("UB", "UINT64", [1], "ND", is_inited=True)
    out = tensor("UB", dtype, [lanes], "ND")
    mskpp.vmrgsort(proposals, descriptor, out)()


def _reduce(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    (count,) = key.dimensions
    x = tensor("UB", dtype, [key.elements], "ND", is_inited=True)
    mask = tensor("UB", dtype, [1], "ND", is_inited=True)
    out = tensor("UB", out_dtype, [count], "ND")
    mskpp.vreduce(x, mask, out, count)()


def _vector_copy(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    out = tensor("UB", out_dtype, [key.elements], "ND")
    if key.op == "VECTORDUP":
        scalar = tensor("UB", dtype, [1], "ND", is_inited=True)
        mskpp.vector_dup(scalar, out, [key.elements])()
    else:
        x = tensor("UB", dtype, [key.elements], "ND", is_inited=True)
        mskpp.vcopy(x, out)()


def _gather(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    # The simulator abstracts the offset table. The plan still accounts for it.
    x = tensor("UB", dtype, [key.elements], "ND", is_inited=True)
    out = tensor("UB", out_dtype, [key.dimensions[1]], "ND")
    getattr(mskpp, key.op.lower())(x, out)()


def _matmul(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    m, k, n = key.dimensions
    x = tensor("L0A", dtype, [m, k], "NZ", is_inited=True)
    y = tensor("L0B", dtype, [k, n], "NZ", is_inited=True)
    accumulator = tensor("L0C", out_dtype, [m, n], "NZ")
    # An initialized simulator input lets the isolated instruction start.
    mskpp.mmad(x, y, accumulator, True)()


def _transfer(mskpp, key):
    tensor = mskpp.Tensor
    dtype = MSKPP_DTYPES[key.dtype]
    out_dtype = MSKPP_DTYPES[key.out_dtype]
    src, dst = key.path.split("/", 1)[0].split("->")
    fmt = "NZ" if key.dimensions else "ND"
    shape = list(key.dimensions) if key.dimensions else [key.elements]
    x = tensor(src, dtype, shape, "ND" if key.nd_to_nz else fmt, is_inited=True)
    out = tensor(dst, out_dtype, shape.copy(), "ND" if key.nz_to_nd else fmt)
    out.load(x)


_OP_HANDLERS = {
    "Sync": _sync,
    "Rendezvous": _rendezvous,
    **dict.fromkeys(VECTOR_APIS, _vector),
    **dict.fromkeys(REDUCTION_APIS, _reduction),
    "VBRCB": _broadcast,
    "VBITSORT": _bit_sort,
    "VCONVDEQ": _dequantize,
    "VMRGSORT": _merge_sort,
    "VREDUCE": _reduce,
    "VECTORDUP": _vector_copy,
    "VCOPY": _vector_copy,
    "VGATHER": _gather,
    "VGATHERB": _gather,
    "MMAD": _matmul,
    **dict.fromkeys(TRANSFERS | PAYLOAD_TRANSFERS, _transfer),
}


def _check_chip_api(chip):
    # Only require the shared API here. Missing operations should
    # affect their own scenarios, not the rest of the profile.
    for name in ("enable_metrics", "enable_trace"):
        if not callable(getattr(chip, name, None)):
            raise ValueError(f"msKPP Chip.{name} is unavailable")


def main():
    mode, soc, expected_import, *params = sys.argv[1:]
    result = Path("worker.json")
    try:
        import mskpp

        if Path(mskpp.__file__).resolve() != Path(expected_import).resolve():
            raise ValueError(
                "imported msKPP does not match the discovered distribution"
            )
        chip = mskpp.Chip(soc)
        effective = chip.chip_name
        if mode == "probe":
            _check_chip_api(chip)
            result.write_text(
                json.dumps({"effective_soc": effective}), encoding="utf-8"
            )
            return
        expected_soc, scenario = params
        if effective.casefold() != expected_soc.casefold():
            raise ValueError(
                f"msKPP selected {effective}, probe selected {expected_soc}"
            )
        key = Primitive(**json.loads(scenario))
        with chip:
            from mskpp._C import arch

            if arch.get().casefold() != expected_soc.casefold():
                raise ValueError(
                    f"msKPP runtime selected {arch.get()}, probe selected {expected_soc}"
                )
            chip.enable_metrics()
            chip.enable_trace()
            handler = _OP_HANDLERS.get(key.op)
            if handler is None:
                raise ValueError(f"no verified msKPP adapter for {key.op}")
            handler(mskpp, key)
        response = {"output": Path(chip.output_dir).name}
        if key.op in {"Sync", "Rendezvous"}:
            response["cycle_us"] = arch.cal_duration(1)
        result.write_text(json.dumps(response), encoding="utf-8")
    except Exception as exc:
        result.write_text(
            json.dumps({"reason": f"{type(exc).__name__}: {exc}"}), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
