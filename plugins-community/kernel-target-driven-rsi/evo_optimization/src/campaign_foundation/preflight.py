# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Small-shape ACLNN accuracy gate for the configured operator.

This is a diagnostic gate, not a CANN Bench score. It runs every pinned open
case with the same dtype, attributes and value range but a bounded, unique
shape. The full original-shape benchmark still decides promotion.
"""

import argparse
import hashlib
import importlib.util
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

try:
    from campaign_foundation.cli_output import write_json_line
    from campaign_foundation.operator_identity import pinned_operator_symbol
except ImportError:  # direct script launch by the campaign worker
    from cli_output import write_json_line
    from operator_identity import pinned_operator_symbol


def _small_shape(original, cap, seen):
    if (
        not isinstance(original, list)
        or not original
        or any(type(n) is not int or n <= 0 for n in original)
    ):
        raise ValueError("preflight requires a positive tensor shape")
    shape = list(original)
    while math.prod(shape) > cap:
        axis = max(range(len(shape)), key=lambda i: shape[i])
        if shape[axis] <= 1:
            raise ValueError("cannot reduce preflight shape to element cap")
        smaller = max(1, shape[axis] // 2)
        if smaller > 1 and smaller % 2 != original[axis] % 2:
            smaller -= 1
        shape[axis] = smaller
    while tuple(shape) in seen:
        axes = [i for i, n in enumerate(shape) if n > 2]
        if not axes:
            raise ValueError("cannot assign unique small shapes to all cases")
        axis = max(axes, key=lambda i: shape[i])
        shape[axis] -= 2
    seen.add(tuple(shape))
    return shape


def _json_values(value):
    if isinstance(value, float) and not math.isfinite(value):
        return "nan" if math.isnan(value) else ("inf" if value > 0 else "-inf")
    if isinstance(value, list):
        return [_json_values(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_values(v) for k, v in value.items()}
    return value


def _features(case):
    shape = case["original_shape"]
    count = math.prod(shape)
    attrs = case["attrs"]
    values = case["value_range"] or []
    flat = str(values).lower()
    if "nan" in flat:
        value_kind = "nan"
    elif "inf" in flat:
        value_kind = "inf"
    elif len(values) == 2 and values[0] == values[1] == 0:
        value_kind = "zero"
    else:
        value_kind = "finite"
    features = {
        f"dtype:{case['dtype']}",
        f"rank:{min(len(shape), 4)}",
        f"alignment:{'aligned' if count % 128 == 0 else 'tail'}",
        f"size:{'large' if count > 10_000_000 else 'medium' if count > 2_000_000 else 'small'}",
        f"value:{value_kind}",
    }
    features.update(f"attr:{key}={value!r}" for key, value in sorted(attrs.items()))
    return features


def _select_representatives(cases, count):
    weights = {"dtype": 5, "rank": 3, "alignment": 3, "size": 2, "value": 4, "attr": 1}

    def feature_weight(feature):
        category = feature.partition(":")[0]
        try:
            return weights[category]
        except KeyError as exc:
            raise ValueError(f"unknown preflight feature {category!r}") from exc

    remaining = list(cases)
    selected, covered = [], set()
    while remaining and len(selected) < count:
        best = max(
            remaining,
            key=lambda c: (
                sum(feature_weight(f) for f in _features(c) - covered),
                -cases.index(c),
            ),
        )
        remaining.remove(best)
        selected.append(best)
        covered.update(_features(best))
    return selected, sorted(covered)


def _supports_preflight_case(inputs, dtypes):
    if not isinstance(inputs, list) or len(inputs) != 1:
        return False
    if (
        not isinstance(inputs[0], list)
        or not inputs[0]
        or any((type(n) is not int or n <= 0 for n in inputs[0]))
    ):
        return False
    return (
        isinstance(dtypes, list)
        and len(dtypes) == 1
        and (dtypes[0] in ("float16", "float32", "bfloat16"))
    )


def _classify_open_cases(yaml, raw, config):
    cases = yaml.safe_load(raw)["cases"]
    catalog = []
    unsupported = []
    for item in cases:
        if item.get("operator") != config.operator:
            continue
        case_id = f"{config.rel_path}_{item['case_id']}"
        inputs = item.get("input_shape")
        dtypes = item.get("dtype")
        if not _supports_preflight_case(inputs, dtypes):
            unsupported.append(case_id)
        catalog.append(
            {
                "case_id": case_id,
                "original_shape": inputs[0]
                if isinstance(inputs, list) and inputs
                else None,
                "dtype": dtypes[0] if isinstance(dtypes, list) and dtypes else None,
                "attrs": item.get("attrs") or {},
                "value_range": _json_values(item.get("value_range")),
            }
        )
    if set(c["case_id"] for c in catalog) != set(config.case_ids) or len(
        catalog
    ) != len(config.case_ids):
        raise ValueError("preflight catalog does not match pinned open cases")
    return catalog, unsupported


def _read_pinned_catalog(config, yaml):
    path = Path(config.bench_checkout) / "tasks" / config.rel_path / "cases.yaml"
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != config.task_hashes["cases.yaml"]:
        raise ValueError("preflight case catalog differs from campaign pin")
    golden_path = path.with_name("golden.py")
    if (
        hashlib.sha256(golden_path.read_bytes()).hexdigest()
        != config.task_hashes["golden.py"]
    ):
        raise ValueError("preflight golden differs from campaign pin")
    catalog, unsupported = _classify_open_cases(yaml, raw, config)
    return path, catalog, unsupported


def _preflight_metadata(
    config, symbol, source_sha256, max_elements, max_cases, yaml, path
):
    common = {
        "schema_version": 1,
        "operator": config.operator,
        "symbol": symbol,
        "rel_path": config.rel_path,
        "source_sha256": source_sha256,
        "cases_yaml_sha256": config.task_hashes["cases.yaml"],
        "golden_sha256": config.task_hashes["golden.py"],
        "max_elements": max_elements,
        "max_cases": max_cases,
    }
    if "proto.yaml" in config.task_hashes:
        definition = yaml.safe_load(path.with_name("proto.yaml").read_bytes())[
            "operator"
        ]
        common["precision_thresholds"] = definition.get("precision_thresholds") or {}
        common["proto_sha256"] = config.task_hashes["proto.yaml"]
    return common


def make_plan(config, source_sha256, max_elements, max_cases=6):
    symbol = pinned_operator_symbol(config)
    if type(max_elements) is not int or max_elements < 16:
        raise ValueError("preflight max_elements must be at least 16")
    if type(max_cases) is not int or max_cases not in (5, 6):
        raise ValueError("preflight max_cases must be 5 or 6")
    import yaml

    path, catalog, unsupported = _read_pinned_catalog(config, yaml)
    common = _preflight_metadata(
        config, symbol, source_sha256, max_elements, max_cases, yaml, path
    )
    if unsupported:
        return {
            **common,
            "status": "skipped",
            "reason": "direct preflight cannot preserve the input structure for these cases",
            "unsupported_case_ids": unsupported,
            "cases": [],
        }
    selected, coverage = _select_representatives(catalog, max_cases)
    seen = set()
    try:
        for case in selected:
            case["shape"] = _small_shape(case["original_shape"], max_elements, seen)
    except ValueError as exc:
        return {
            **common,
            "status": "skipped",
            "reason": str(exc),
            "unsupported_case_ids": [c["case_id"] for c in selected],
            "cases": [],
        }
    return {
        **common,
        "status": "ready",
        "covered_features": coverage,
        "omitted_case_ids": [c["case_id"] for c in catalog if c not in selected],
        "cases": selected,
    }


def _load_preflight_operators(bench_root, plan, cann_bench):
    golden_path = Path(bench_root) / "tasks" / plan["rel_path"] / "golden.py"
    if hashlib.sha256(golden_path.read_bytes()).hexdigest() != plan["golden_sha256"]:
        raise ValueError("pinned preflight golden changed before execution")
    spec = importlib.util.spec_from_file_location("preflight_golden", golden_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if plan.get("status") != "ready":
        raise ValueError("skipped preflight plan cannot run")
    symbol = plan["symbol"]
    if not isinstance(symbol, str) or not symbol.isidentifier():
        raise ValueError("preflight operator symbol differs from plan")
    if plan.get("proto_sha256"):
        pinned = pinned_operator_symbol(
            SimpleNamespace(
                operator=plan["operator"],
                rel_path=plan["rel_path"],
                bench_checkout=bench_root,
                task_hashes={
                    "proto.yaml": plan["proto_sha256"],
                    "golden.py": plan["golden_sha256"],
                },
            )
        )
        if symbol != pinned:
            raise ValueError("preflight operator symbol differs from pinned proto")
    golden = getattr(module, symbol)
    op = getattr(cann_bench, symbol)
    return golden, op


def _check_runtime_cases(plan, torch, generator, op, device, golden, checker, results):
    for case in plan["cases"]:
        seed = int.from_bytes(
            hashlib.sha256(case["case_id"].encode()).digest()[:8], "big"
        ) % (2**31)
        local = torch.Generator().manual_seed(seed)
        x = generator.generate_input_tensor(
            case["shape"], case["dtype"], case["value_range"], generator=local
        )
        attrs = case["attrs"]
        try:
            actual = op(x.to(device), **attrs)
            torch.npu.synchronize()
            actual = _to_cpu(actual)
            reference = golden(x.to(torch.float64), **attrs)
            native = golden(x, **attrs)
            first = actual[0] if isinstance(actual, (list, tuple)) else actual
            output_dtype = str(first.dtype).replace("torch.", "")
            verdict = checker.evaluate(
                actual,
                reference,
                output_dtype,
                native_output=native,
                custom_thresholds=plan.get("precision_thresholds") or None,
            )
            result = {
                "case_id": case["case_id"],
                "shape": case["shape"],
                "passed": bool(verdict.passed),
                "error": verdict.error_msg,
            }
        except Exception as exc:
            result = {
                "case_id": case["case_id"],
                "shape": case["shape"],
                "passed": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        results.append(result)


def run(plan, bench_root, device_id):
    """Run direct installed ACLNN calls against the pinned golden and checker."""
    import cann_bench
    import cann_bench._C as kernel_extension
    import torch
    import torch_npu  # noqa: F401

    extension = Path(kernel_extension.__file__).resolve()
    if hashlib.sha256(extension.read_bytes()).hexdigest() != plan["extension_sha256"]:
        raise ValueError("loaded ACLNN extension differs from the candidate wheel")
    sys.path.insert(0, str(Path(bench_root) / "src"))
    from kernel_eval.data.data_generator import DataGenerator
    from kernel_eval.eval.accuracy_eval import AccuracyEvaluator

    golden, op = _load_preflight_operators(bench_root, plan, cann_bench)
    device = f"npu:{device_id}"
    torch.npu.set_device(int(device_id))
    checker = AccuracyEvaluator()
    generator = DataGenerator()
    results = []
    _check_runtime_cases(plan, torch, generator, op, device, golden, checker, results)
    return {
        "schema_version": 1,
        "source_sha256": plan["source_sha256"],
        "operator": plan["operator"],
        "package_path": str(Path(cann_bench.__file__).resolve()),
        "extension_path": str(extension),
        "extension_sha256": plan["extension_sha256"],
        "cases": results,
        "passed": all(r["passed"] for r in results),
    }


def _to_cpu(value):
    if isinstance(value, tuple):
        return tuple(_to_cpu(item) for item in value)
    if isinstance(value, list):
        return [_to_cpu(item) for item in value]
    return value.cpu()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--bench-root", type=Path, required=True)
    parser.add_argument("--device-id", required=True)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    result = run(plan, args.bench_root, args.device_id)
    args.result.write_text(json.dumps(result, indent=2, allow_nan=False))
    write_json_line(
        {
            "passed": result["passed"],
            "cases": len(result["cases"]),
            "failed": [r["case_id"] for r in result["cases"] if not r["passed"]],
        },
        sys.stdout,
    )
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
