#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Evaluate the requested speedup policy without dropping required cases."""
import argparse
import json
import logging
import math
import sys
from pathlib import Path


def _is_positive_finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and value > 0


def _case_speedup(row):
    value = row.get("speedup_vs_torch")
    if row.get("status") != "pass" or not _is_positive_finite(value):
        raise ValueError("required case has invalid speedup")
    timings = [row.get(kind) for kind in ("framework", "implementation")]
    latencies = [timing.get("avg_latency_ms") if isinstance(timing, dict) else None for timing in timings]
    if any(not _is_positive_finite(value) for value in latencies):
        raise ValueError("required case has invalid measured latency")
    # The report's displayed speedup is rounded; it cannot decide exact parity.
    return latencies[0] / latencies[1]


def _valid_total(total):
    return type(total) is int and total > 0


def _count_matches(count, expected):
    return type(count) is int and count == expected


def _required_case_speedups(data, verified_total=None):
    if not isinstance(data, dict):
        raise ValueError("expected a performance report object")
    # fused_bench can record passing timings but reject the launch count or fusion floor.
    if data.get("contract_conflict", False) is not False:
        raise ValueError("performance report indicates a contract conflict")
    rows = data.get("per_shape_results", [])
    total = data.get("total_cases")
    if not _valid_total(total) or not isinstance(rows, list) or len(rows) != total:
        raise ValueError("all required cases must have performance rows")
    expected_ids = range(1, total + 1)
    if verified_total is not None and total != verified_total:
        raise ValueError(f"expected {verified_total} verified cases, performance reports {total}")
    passed, failed = data.get("passed_cases"), data.get("failed_cases", 0)
    if not _count_matches(passed, total) or not _count_matches(failed, 0):
        raise ValueError("performance contains failed required cases")
    values = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("expected a performance record for each required case")
        case_idx = row.get("case_idx")
        if type(case_idx) is not int or case_idx not in expected_ids or case_idx in seen:
            raise ValueError(f"expected each required case_idx once, got {case_idx!r}")
        seen.add(case_idx)
        values.append(_case_speedup(row))
    return total, values


def evaluate(data, target_speedup, target_policy="geometric_mean", *, verified_total=None):
    if target_policy not in {"geometric_mean", "each_required_case"}:
        raise ValueError("unknown target_policy")
    if not math.isfinite(target_speedup) or target_speedup <= 0:
        raise ValueError("target_speedup must be finite and positive")
    total, values = _required_case_speedups(data, verified_total)
    geometric = math.exp(sum(math.log(v) for v in values) / len(values))
    minimum = min(values)
    decision = minimum if target_policy == "each_required_case" else geometric
    return {
        "target_policy": target_policy,
        "target_speedup": target_speedup,
        "required_cases": total,
        "geometric_mean_speedup": geometric,
        "minimum_case_speedup": minimum,
        "decision_metric": decision,
        "target_reached": decision >= target_speedup,
        "per_case_target_reached": [v >= target_speedup for v in values],
    }


def _optional_digest(report, key, label):
    if key not in report:
        return None
    digest = report[key]
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError(f"invalid {label} digest")
    return digest


def _check_anchor(anchor, report, digest, inputs):
    with anchor.open(encoding="utf-8") as stream:
        frozen = json.load(stream)
    key = "launch_contract_sha256"
    if not isinstance(frozen, dict):
        raise ValueError("report does not match the frozen task")
    if key in frozen and (not digest or frozen[key] != digest):
        raise ValueError("report does not match the frozen task")
    if "op_name" in report and "op_name" in frozen and report["op_name"] != frozen["op_name"]:
        raise ValueError("operator does not match the frozen task")
    if "input_sha256" in frozen or inputs is not None:
        if not inputs or inputs != frozen.get("input_sha256", frozen.get("torch_sha256")):
            raise ValueError("report does not match frozen inputs")
    if "input_sha256" not in frozen and (anchor.parent.parent / f"{frozen.get('op_name')}.json").is_file():
        raise ValueError("legacy case JSON was not frozen; verify original inputs in a new task")


def _task_identity(path, report):
    """Bind managed reports to the frozen task, even when copied between iterations."""
    digest = _optional_digest(report, "launch_contract_sha256", "task")
    inputs = _optional_digest(report, "input_sha256", "input")
    path = Path(path).resolve()
    for parent in path.parents:
        if parent.name != "output":
            continue
        anchor = parent / ".baseline_anchor.json"
        if anchor.is_file():
            _check_anchor(anchor, report, digest, inputs)
            return digest or parent, inputs
        if (parent.parent / ".launch_contract.json").exists():
            raise ValueError("missing baseline anchor")
    # Standalone layout: perf_result.json alongside verify/verify_result.json.
    folder = path.parent
    return digest or (folder.parent if folder.name == "verify" else folder), inputs


def _read_verification(path):
    with open(path, encoding="utf-8") as stream:
        verification = json.load(stream)
    if not isinstance(verification, dict):
        raise ValueError("expected a verification report object")
    verified_total = verification.get("total_cases")
    passed = verification.get("passed_cases")
    if (not _valid_total(verified_total) or not _count_matches(passed, verified_total)
            or verification.get("failures") != []):
        raise ValueError("expected a complete passing verification report")
    return verification


def _implementation(report):
    """Older single-file reports may only record the entry digest."""
    digest = report.get("implementation_sha256")
    if digest is None and "launch_contract_sha256" not in report and "local_source_sha256" not in report:
        return None  # legacy unbound reports
    if not isinstance(digest, str) or len(digest) != 64:
        raise ValueError("missing or invalid implementation digest")
    sources = report.get("local_source_sha256", {})
    if not isinstance(sources, dict) or (sources and digest not in sources.values()):
        raise ValueError("invalid local source manifest")
    return digest, sources if len(sources) > 1 else {}


def _check_pair(verify_path, verification, perf_path, performance):
    task = _task_identity(verify_path, verification)
    if _task_identity(perf_path, performance) != task:
        raise ValueError("verification and performance must belong to the same task")
    current = verification
    # Phase 3 defines coverage. Phase 4 can change the implementation, including helpers.
    if (perf_path.name == "optimized_perf_result.json" or
            (perf_path.parent.name.startswith("opt_iter_") and perf_path.name != "baseline_perf_result.json")):
        candidate = perf_path.parent / "verify" / "verify_result_optimized.json"
        current = _read_verification(candidate)
        if _task_identity(candidate, current) != task or current["total_cases"] != verification["total_cases"]:
            raise ValueError("optimized verification does not match the full task")
    names = {r["op_name"] for r in (verification, current, performance) if "op_name" in r}
    if len(names) > 1:
        raise ValueError("verification and performance must belong to the same operator")
    if _implementation(current) != _implementation(performance):
        raise ValueError("performance does not match the verified implementation or local sources")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--perf-result", required=True)
    parser.add_argument("--verify-result", required=True,
                        help="Full verification report for the frozen task, excluding diagnostic expansions")
    parser.add_argument("--target-speedup", type=float, required=True)
    parser.add_argument(
        "--target-policy",
        choices=("geometric_mean", "each_required_case"),
        default="geometric_mean",
    )
    args = parser.parse_args()
    try:
        verification = _read_verification(args.verify_result)
        with open(args.perf_result, encoding="utf-8") as stream:
            performance = json.load(stream)
        if not isinstance(performance, dict):
            raise ValueError("expected a performance report object")
        _check_pair(args.verify_result, verification, Path(args.perf_result), performance)
        verified_total = verification["total_cases"]
        result = evaluate(performance, args.target_speedup, args.target_policy, verified_total=verified_total)
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    # Keep the CLI result as pure JSON on stdout for downstream consumers.
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    logging.info("%s", json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
