#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Check OpKit ACLNN evidence against frozen case IDs and expected Host guards."""

import ast
import re
import runpy
from pathlib import Path

from dsl_common import emit, read_cases


def read_results(path):
    """Use the shared parser to reject conflicting result status columns."""
    rows = read_cases(path, result=True)
    shared = Path(__file__).absolute().parents[2] / "blackbox-tester/parse_result.py"
    parser = runpy.run_path(str(shared))
    for name, row in rows.items():
        statuses = {
            parser["classify"]({key: value})
            for key, value in row.items()
            if key.lower() in parser["STATUS_KEYS"] and value.strip()
        }
        if len(statuses) > 1:
            raise ValueError(f"{path}: conflicting result status for {name}")
    return rows


def host_reason(error, operator):
    """Extract the last substantive Host guard, ignoring source locations."""
    if not error.startswith("ACLNN_EXECUTE_FAILED:"):
        return None
    messages = re.findall(r"errno\[(\d+)\](.*?)(?=\s+\|\s+|\n|$)", error)
    for code, detail in reversed(messages):
        if code == "561102" and "ReleaseTo" in detail:
            continue
        match = re.fullmatch(
            rf"\s*{re.escape(operator)}\s*host validation failed:\s*(.*)", detail
        )
        if code != "161002" or not match:
            return None
        reason = re.sub(r"^.+?:\d+\s+\([^)]+\):\s*", "", match[1])
        return re.sub(r"\s*\[runtime [^]]+\]\s*$", "", reason).strip() or None
    return None


def read_rejections(cases):
    """Keep guard expectations separate from the native TTK input schema."""
    path = Path(cases).with_suffix(".rejections.csv")
    rows = read_cases(path)
    if rows.keys() != read_cases(cases).keys():
        raise ValueError(f"{path}: rejection IDs differ from negative cases")
    for name, row in rows.items():
        for key in ("invalid_factor", "control_id", "expected_reason"):
            if not (row.get(key) or "").strip():
                raise ValueError(f"{path}: {name}: missing {key}")
    return rows


NO_PLOG = (
    "ACLNN_EXECUTE_FAILED: No plog file found for current process, "
    "please check ascend log manually for details"
)


def check_result(
    path, *, cases, opkit, negative=False, first_pass=False, null_probe=None
):
    source = read_cases(cases)
    rows = read_results(path)
    if source.keys() != rows.keys():
        raise ValueError(f"case difference: {source.keys() ^ rows.keys()}")
    expected = read_rejections(cases) if negative else {}
    for name, row in rows.items():
        if (
            source[name].get("api_name") != row.get("api_name")
            or row.get("api_name") != "aclnn" + opkit
        ):
            raise ValueError(f"{name}: wrong ACLNN API")
        if not negative:
            if row.get("precision_status") != "PASS" and not (
                first_pass and row.get("precision_status") == "FAIL"
            ):
                raise ValueError(f"{name}: expected precision_status PASS")
            continue
        guard = expected[name]["expected_reason"].strip()
        error = (row.get("precision") or "").strip()
        observed = host_reason(error, opkit)
        if row.get("precision_status") != "FAIL":
            raise ValueError(f"{name}: no rejection evidence")
        # The generated ACLNN wrapper may reject a required nullptr before
        # creating an executor or logging a Host guard. TTK alone cannot prove it.
        if error == NO_PLOG and null_probe is not None:
            observed = null_probe(name, source[name], row, expected[name])
        if observed != guard:
            raise ValueError(
                f"{name}: expected {guard!r} for {expected[name]['invalid_factor']}, observed {observed!r}"
            )
    return rows


def _check_mixed_metrics(name, index, actual, rule):
    ratio = actual.get("matched_ratio")
    if type(ratio) not in (float, int) or not 0 <= ratio <= 1:
        raise ValueError(f"{name}: not eligible for comparison, missing mixed metrics")
    if any(actual.get(key) != value for key, value in rule["limits"].items()):
        raise ValueError(f"{name}: mixed limits differ from preflight")
    # TTK serializes unbounded error as None. Even a near-perfect
    # matched ratio cannot override the mixed hard limit.
    error = actual.get("max_abs_error")
    limit = actual.get("max_abs_error_limit")
    low_ratio = ratio < rule["limits"].get("required_matched_ratio", 0)
    invalid_bound = (
        type(error) not in (float, int)
        or type(limit) not in (float, int)
        or not 0 <= error <= limit
    )
    if actual["pass"] and (low_ratio or invalid_bound):
        raise ValueError(f"{name} output {index}: PASS contradicts mixed metrics")


def _check_cross_eligibility(name, index, mode, rule, actual, standard, reason):
    if mode == "cross_check":
        raise ValueError(
            f"{name} output {index}: cross_check failed ({reason or standard})"
        )
    is_mixed_cross = mode == "mixed" and rule["cross_check"] == "cross_check"
    has_mix_metric = standard == "mix_tolerance" and "matched_ratio" in actual
    if not (is_mixed_cross and has_mix_metric):
        raise ValueError(f"{name}: not eligible for cross_check")


def _output_mismatch(name, index, mode, rule, actual):
    standard = rule[mode]
    if (
        not isinstance(actual, dict)
        or actual.get("standard") != standard
        or not isinstance(actual.get("pass"), bool)
    ):
        raise ValueError(f"{name} output {index}: expected {standard}, got {actual}")
    reason = str(actual.get("reason", ""))
    if actual["pass"] and "NaN/Inf mismatch" in reason:
        raise ValueError(f"{name} output {index}: PASS contradicts NaN/Inf mismatch")
    is_cross = standard == "cross_check" and (
        not rule.get("empty") or "level" in actual
    )
    if is_cross and actual["pass"] and actual.get("level") != rule["level"]:
        raise ValueError(f"{name}: wrong cross_check level")
    if standard == "mix_tolerance" and (
        not rule.get("empty") or "matched_ratio" in actual
    ):
        _check_mixed_metrics(name, index, actual, rule)
    if not actual["pass"]:
        _check_cross_eligibility(name, index, mode, rule, actual, standard, reason)
        return True
    return False


def comparison_failures(rows, settings, mode="mixed"):
    """Only real numeric mismatches can be adjudicated by an independent reference."""
    failed = []
    for name, row in rows.items():
        metrics = ast.literal_eval(row["precision_metrics"])
        rules = settings[name]
        if (
            not isinstance(metrics, dict)
            or not rules
            or set(metrics) != set(range(len(rules)))
        ):
            raise ValueError(f"{name}: missing output metrics")
        mismatch = False
        for index, rule in enumerate(rules):
            if _output_mismatch(name, index, mode, rule, metrics[index]):
                mismatch = True
        if row["precision_status"] != ("FAIL" if mismatch else "PASS"):
            raise ValueError(f"{name}: status contradicts output metrics")
        if mismatch:
            if "," in name or name.strip() != name or len(name.splitlines()) != 1:
                raise ValueError(f"{name}: cannot select with -t")
            failed.append(name)
    return failed


def positive_results(directory, operator, settings, pending=False):
    rows = check_result(
        directory / "result.csv",
        cases=directory / "input.csv",
        opkit=operator,
        first_pass=True,
    )
    failed = comparison_failures(rows, settings)
    if pending:
        return failed
    cross = directory / "cross"
    if bool(failed) != cross.exists():
        raise ValueError("missing or unexpected cross_check attempt")
    if failed:
        rerun = read_results(cross / "result.csv")
        expected_api = "aclnn" + operator
        wrong_api = any(row.get("api_name") != expected_api for row in rerun.values())
        if rerun.keys() != set(failed) or wrong_api:
            raise ValueError(
                "cross_check must cover only the failed IDs on the same API"
            )
        comparison_failures(rerun, settings, "cross_check")
    return failed


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("attempt", type=Path)
    parser.add_argument("operator")
    parser.add_argument("settings", type=Path)
    parser.add_argument("--pending", action="store_true")
    args = parser.parse_args()
    ids = positive_results(
        args.attempt, args.operator, json.loads(args.settings.read_text()), args.pending
    )
    emit(",".join(ids))
