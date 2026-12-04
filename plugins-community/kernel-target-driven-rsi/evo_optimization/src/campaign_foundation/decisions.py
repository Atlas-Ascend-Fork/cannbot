# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Score arithmetic and evidence summaries for full, validated CANN Bench reports."""

import hashlib
import json
import math
from pathlib import Path

from .report import validate_success_report


def case_priorities(report_path, config):
    """Rank score gain at modeled H using CANN Bench's equal case weights."""
    validate_success_report(Path(report_path), config)
    cases = json.loads(Path(report_path).read_text())["operators"][0]["cases"]
    result = []
    for case in cases:
        baseline = case["baseline_perf_us"]
        hw = case["t_hw_us"]
        if baseline <= 0:
            baseline = max(10 * hw, 10)
        perf = case["perf_score"]
        result.append(
            {
                "case_id": case["case_id"],
                "elapsed_us": case["elapsed_us"],
                "baseline_perf_us": baseline,
                "t_hw_us": hw,
                "perf_score": perf,
                "score_headroom": 50 / len(cases) * (1 - perf),
                "gain_at_baseline_us": 50 / len(cases) * (0.5 - perf),
            }
        )
    return sorted(result, key=lambda x: (-x["score_headroom"], x["case_id"]))


def _load_case_specs(config):
    task_path = Path(config.bench_checkout) / "tasks" / config.rel_path / "cases.yaml"
    raw = task_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != config.task_hashes["cases.yaml"]:
        raise ValueError("case catalog changed after campaign pin")
    import yaml

    specs = {
        f"{config.rel_path}_{item['case_id']}": item
        for item in yaml.safe_load(raw)["cases"]
        if item.get("operator") == config.operator
    }
    if set(specs) != set(config.case_ids):
        raise ValueError("case catalog differs from open campaign cases")
    return specs


def _collect_case_priorities(priorities, specs):
    dtype_bytes = {"float16": 2, "bfloat16": 2, "float32": 4}
    cases = []
    for item in priorities:
        spec = specs[item["case_id"]]
        shapes, dtypes = spec.get("input_shape"), spec.get("dtype")
        shape = shapes[0] if isinstance(shapes, list) and len(shapes) == 1 else None
        dtype = dtypes[0] if isinstance(dtypes, list) and len(dtypes) == 1 else None
        traffic = (
            2 * math.prod(shape) * dtype_bytes[dtype]
            if isinstance(shape, list)
            and shape
            and all(type(n) is int and n > 0 for n in shape)
            and dtype in dtype_bytes
            else None
        )
        cases.append(
            {
                **item,
                "shape": shape,
                "dtype": dtype,
                "attrs": spec.get("attrs") or {},
                "minimum_input_output_bytes": traffic,
                "effective_input_output_GBps": round(
                    traffic / item["elapsed_us"] / 1000, 3
                )
                if traffic
                else None,
            }
        )
    return cases


def _score_anchor_path(device_name, config):
    anchor_aliases = {
        "Ascend910B2": "910b2",
        "Ascend910_9362": "910b2",
        "Ascend910_9362B": "910b2",
        "Ascend910B1": "910b1",
        "Ascend910_9361": "910b1",
    }
    anchor_key = anchor_aliases.get(device_name, device_name)
    anchor_path = (
        (Path(config.bench_checkout) / "tasks" / "metadata" / f"{anchor_key}.json")
        if device_name
        else None
    )
    return anchor_key, anchor_path


def official_evidence(report_path, config, *, device_name=None):
    """Build the complete, controller-owned evidence given to design roles."""
    report_path = Path(report_path)
    validate_success_report(report_path, config)
    report = json.loads(report_path.read_text())
    priorities = case_priorities(report_path, config)
    specs = _load_case_specs(config)
    cases = _collect_case_priorities(priorities, specs)
    gap = max(0.0, config.target_score - report["overall_score"])
    anchor_key, anchor_path = _score_anchor_path(device_name, config)
    return {
        "report": str(report_path.resolve()),
        "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
        "official_score": report["overall_score"],
        "target_score": config.target_score,
        "target_gap_points": gap,
        "passed_cases": report["passed_cases"],
        "total_cases": report["total_cases"],
        "performance_points": report["operators"][0]["performance_score"],
        "top_two_gain_to_hw_points": sum(x["score_headroom"] for x in cases[:2]),
        "all_cases": cases,
        "score_anchor": {
            "device_name": device_name,
            "metadata_key": anchor_key,
            "exact_device_metadata_present": anchor_path.is_file()
            if anchor_path
            else None,
            "note": (
                (
                    "Exact-device score metadata is absent; inspect "
                    "benchmark fallback before treating the absolute "
                    "target as device-calibrated."
                )
                if anchor_path and not anchor_path.is_file()
                else ""
            ),
        },
    }


def affected_opportunity(evidence, case_ids):
    """Report numeric anchor-based opportunity without presenting it as a ceiling."""
    selected = set(case_ids)
    cases = [case for case in evidence["all_cases"] if case["case_id"] in selected]
    if len(cases) != len(selected):
        raise ValueError("affected cases are not in the official report")
    anchor_gain = sum(case["score_headroom"] for case in cases)
    gap = evidence["target_gap_points"]
    return {
        "case_ids": [case["case_id"] for case in cases],
        "gain_to_modeled_hw_anchor_points": anchor_gain,
        "remaining_gap_after_anchor_points": max(0.0, gap - anchor_gain),
        "beyond_anchor_or_other_cases_required": anchor_gain < gap,
        "anchor_is_a_hard_ceiling": False,
    }


def classify_close(parent_scores, candidate_scores, threshold=0.5):
    """Use disjoint measured score ranges before calling a close gain confirmed."""
    if not parent_scores or not candidate_scores:
        raise ValueError("both candidates require a full passing measurement")
    delta = candidate_scores[0] - parent_scores[0]
    if abs(delta) > threshold:
        return "outside_near_tie_band"
    if len(parent_scores) < 3 or len(candidate_scores) < 3:
        return "unconfirmed_near_tie"
    if min(candidate_scores) > max(parent_scores):
        return "confirmed_gain"
    if max(candidate_scores) < min(parent_scores):
        return "confirmed_regression"
    return "unresolved_variation"
