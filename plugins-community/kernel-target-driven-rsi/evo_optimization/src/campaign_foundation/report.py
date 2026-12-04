# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Validate complete case evidence and compute the score for a campaign report."""

import json
import math
from pathlib import Path
from .config import CampaignConfig, StandaloneConfig


class ReportError(ValueError):
    pass


def _number(value, name, *, positive=False):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise ReportError(f"{name} must be finite numeric")
    if positive and value <= 0:
        raise ReportError(f"{name} must be positive")
    return float(value)


def _equal(actual, expected, name):
    if type(actual) is not int or actual != expected:
        raise ReportError(f"{name}: expected {expected}, got {actual!r}")


def _score(actual, expected, name):
    if not math.isclose(_number(actual, name), expected, rel_tol=1e-6, abs_tol=1e-5):
        raise ReportError(f"{name}: expected {expected}, got {actual!r}")


def _standalone_score(report, cfg):
    from cost_model.scoring import official_score
    from cost_model.standalone import score_anchors_ns

    if report.get("operator") != cfg.operator:
        raise ReportError("standalone report operator mismatch")
    cases = report.get("cases")
    if not isinstance(cases, list) or len(cases) != len(cfg.cases):
        raise ReportError("standalone report must cover every case")
    timings = {}
    anchors = score_anchors_ns(cfg.cases)
    for case in cases:
        if not isinstance(case, dict) or case.get("passed") is not True:
            raise ReportError("standalone case failed correctness")
        name = case.get("case_id")
        if not isinstance(name, str) or name not in anchors or name in timings:
            raise ReportError(f"unexpected or duplicate case ID: {name!r}")
        timings[name] = (
            _number(case.get("elapsed_us"), f"{name}.elapsed_us", positive=True) * 1000
        )
    score = official_score(timings, anchors)
    if score is None or not math.isfinite(score):
        raise ReportError("invalid standalone score for the configured timing anchors")
    return score


def _case_passed(case):
    if (
        case.get("status") != "success"
        or not isinstance(case.get("accuracy"), dict)
        or case["accuracy"].get("passed") is not True
    ):
        return False
    return not (
        case.get("error_msg")
        or case.get("performance_error_msg")
        or case.get("perf_collection_failed") is not False
    )


def _verified_operator(report, cfg):
    operators = report.get("operators")
    if not isinstance(operators, list) or len(operators) != 1:
        raise ReportError("expected exactly one operator")
    op = operators[0]
    if (
        not isinstance(op, dict)
        or op.get("operator") != cfg.operator
        or op.get("rel_path") != cfg.rel_path
    ):
        raise ReportError("operator identity mismatch")
    return op


def _verify_case_counts(cfg, report, op):
    n = len(cfg.case_ids)
    for obj, prefix in (
        (report, "report"),
        (report.get("summary"), "summary"),
        (op, "operator"),
    ):
        if not isinstance(obj, dict):
            raise ReportError(f"{prefix} missing")
        _equal(obj.get("total_cases"), n, f"{prefix}.total_cases")
        _equal(obj.get("passed_cases"), n, f"{prefix}.passed_cases")
        _equal(obj.get("failed_cases"), 0, f"{prefix}.failed_cases")
    _equal(report.get("total_operators"), 1, "report.total_operators")
    _equal(report["summary"].get("total_operators"), 1, "summary.total_operators")
    if op.get("score_error_code") or op.get("score_error"):
        raise ReportError("operator scoring error")
    return n


def _sum_verified_performance(cases, cfg):
    seen = set()
    perf_sum = 0.0
    for case in cases:
        if not isinstance(case, dict):
            raise ReportError("case must be an object")
        cid = case.get("case_id")
        if cid not in cfg.case_ids or cid in seen:
            raise ReportError(f"unexpected or duplicate case ID: {cid!r}")
        seen.add(cid)
        if case.get("operator") != cfg.operator or case.get("rel_path") != cfg.rel_path:
            raise ReportError(f"case identity mismatch: {cid}")
        if not _case_passed(case):
            raise ReportError(f"case did not pass correctness/performance: {cid}")
        elapsed = _number(case.get("elapsed_us"), f"{cid}.elapsed_us", positive=True)
        hw = _number(case.get("t_hw_us"), f"{cid}.t_hw_us", positive=True)
        baseline = _number(case.get("baseline_perf_us"), f"{cid}.baseline_perf_us")
        if baseline <= 0:
            baseline = max(hw * 10, 10)  # CANN Bench's documented fallback
        denominator = elapsed + baseline - 2 * hw
        if denominator <= 0:
            raise ReportError(f"invalid score denominator: {cid}")
        perf = (baseline - hw) / denominator
        _score(case.get("perf_score"), perf, f"{cid}.perf_score")
        perf_sum += perf
    return perf_sum


def validate_success_report(
    path: Path, cfg: CampaignConfig | StandaloneConfig
) -> float:
    """Return verified operator score, or reject any incomplete/failed evaluation.

    This gate intentionally supports one fully passing operator; later stages may
    add partial-score diagnostics without weakening the success decision.
    """
    try:
        report = json.loads(
            Path(path).read_text(encoding="utf-8"),
            parse_constant=lambda x: (_ for _ in ()).throw(ReportError(f"invalid {x}")),
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise ReportError(str(exc)) from exc
    if not isinstance(report, dict):
        raise ReportError("report must be an object")
    if isinstance(cfg, StandaloneConfig):
        return _standalone_score(report, cfg)
    if "result_stage" in report or "contains_performance" in report:
        if (
            report.get("result_stage") != "final"
            or report.get("contains_performance") is not True
        ):
            raise ReportError(
                "expected the final CANN Bench report with performance results"
            )
    if not isinstance(report.get("eval_code"), str) or not report["eval_code"]:
        raise ReportError("missing eval_code")
    op = _verified_operator(report, cfg)
    n = _verify_case_counts(cfg, report, op)
    cases = op.get("cases")
    if not isinstance(cases, list) or len(cases) != n:
        raise ReportError("case count mismatch")
    perf_sum = _sum_verified_performance(cases, cfg)
    expected = (
        50.0 + 50.0 * perf_sum / n
    )  # Eq. 4: 20 compile + 30 function + 50 performance
    _score(op.get("compilation_score"), 20.0, "operator.compilation_score")
    _score(op.get("function_score"), 30.0, "operator.function_score")
    _score(
        op.get("performance_score"), 50.0 * perf_sum / n, "operator.performance_score"
    )
    for obj, name in (
        (op, "operator.score"),
        (report, "report.overall_score"),
        (report["summary"], "summary.overall_score"),
    ):
        _score(obj.get(name.split(".")[-1]), expected, name)
    return float(op["score"])
