# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
from __future__ import annotations

import csv
import importlib.util
import math
from pathlib import Path
import sys
import json
import unittest
import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "ops-perf-optimize-workflow" / "scripts"))
SCRIPT = (
    ROOT
    / "skills"
    / "ops-perf-optimize-workflow"
    / "scripts"
    / "summarize_performance_effects.py"
)
SPEC = importlib.util.spec_from_file_location("performance_effects", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def write_performance(path: Path, rows: list[tuple[str, float]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["case_id", "total_us"])
        writer.writerows(rows)


@pytest.mark.parametrize("values", [(4.9, 20.5, 100, 200), (5, 20, 100, 200)])
def test_medians_include_small_changes_and_ties_even_with_high_spread(tmp_path, values):
    baseline, candidate = tmp_path / "base.csv", tmp_path / "candidate.csv"
    write_performance(baseline, list(zip("abcd", (5, 20, 100, 200))))
    candidate.write_text(
        "case_id,total_us,spread_over_median\n"
        + "".join(f"{c},{v},0.8\n" for c, v in zip("abcd", values))
    )
    result = MODULE.summarize(baseline, candidate)
    assert result["total_case_count"] == 4
    assert result["aggregate_speedup"] == pytest.approx(
        math.prod(b / c for b, c in zip((5, 20, 100, 200), values)) ** 0.25
    )
    assert result["decision"] == ("confirmation_required" if values[1] > 20 else "pass")
    assert not result["improved"]


@pytest.mark.parametrize(
    "base,percent", [(14.999, 20), (15, 10), (49.999, 10), (50, 5)]
)
def test_inclusive_tolerance(base, percent):
    from decimal import Decimal

    edge = float(Decimal(str(base)) * (100 + percent) / 100)

    def check(value):
        return MODULE.classify_case("A", base, value, standard={"mode": "tolerant"})

    assert check(edge)["classification"] == "within_tolerance"
    assert check(edge)["threshold_percent"] == percent
    assert check(edge + 0.000001)["classification"] == "pending"


@pytest.mark.parametrize(
    "review,decision",
    [("noise", "pass"), ("confirmed", "fail"), ("pending", "confirmation_required")],
)
def test_review_keeps_measured_ratios(tmp_path, review, decision):
    a, b, note = tmp_path / "a", tmp_path / "b", tmp_path / "review"
    write_performance(a, [("A", 100), ("B", 100)])
    write_performance(b, [("A", 102), ("B", 50)])
    note.write_text(json.dumps({"cases": {"A": {"status": review, "reason": "A/A"}}}))
    result = MODULE.summarize(a, b, review_path=note)
    assert result["decision"] == decision
    assert result["aggregate_speedup"] == pytest.approx(math.sqrt(200 / 102))
    assert result["improved"] is (decision == "pass")
    assert MODULE.recompute_summary(result) == result


def test_custom_review_expires_and_preset_clears_exceptions(tmp_path):
    a, b, note = tmp_path / "a", tmp_path / "b", tmp_path / "review"
    write_performance(a, [("A", 100)])
    write_performance(b, [("A", 106)])
    note.write_text(json.dumps({"custom": {"status": "pass", "reason": "reviewed"}}))
    custom = dict(
        mode="tolerant", tolerance="custom", case_limits={"A": 7}, requirements="old"
    )
    result = MODULE.summarize(a, b, standard=custom, review_path=note)
    assert result["decision"] == "pass"
    updated = MODULE.evaluate(result, dict(result["standard"], requirements="new"))
    assert updated["decision"] == "confirmation_required"
    preset = MODULE.merge_settings(result["standard"], {"tolerance": "preset"})
    assert not set(preset).intersection(MODULE.CUSTOM)
    assert MODULE.evaluate(result, preset)["decision"] == "confirmation_required"
    assert (
        MODULE.classify_case(
            "B",
            100,
            101,
            standard=dict(mode="tolerant", tolerance="custom", case_limits={"A": 7}),
        )["classification"]
        == "pending"
    )


def test_manifest_state_identity(tmp_path):
    manifest = tmp_path / "run-manifest.json"
    manifest.write_text('{"configuration":{}}')
    state = {
        "manifest": MODULE.receipt(manifest),
        "operator": {"performance_overrides": {"aggregation": "minimum"}},
    }
    assert MODULE.standard_for_manifest(manifest, state)["aggregation"] == "minimum"
    (tmp_path / "workflow-state.json").write_text(json.dumps(state))
    manifest.write_text('{"configuration":{"backend":"ascendc"}}')
    with pytest.raises(ValueError, match="SHA mismatch"):
        MODULE.standard_for_manifest(manifest)


def test_case_set_mismatch(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_performance(a, [("A", 20)])
    write_performance(b, [("B", 40)])
    with pytest.raises(ValueError, match="case set mismatch"):
        MODULE.summarize(a, b)


class PredictionTest(unittest.TestCase):
    def test_prediction_and_target_are_not_candidate_rejection_thresholds(self) -> None:
        analysis = (
            ROOT / "skills/ops-perf-analysis/references/analysis-execution.md"
        ).read_text(encoding="utf-8")
        self.assertNotIn("则弃", analysis)
        self.assertNotIn('"abandon_if"', analysis)
        self.assertIn("不得新增 `abandon_if`", analysis)
        self.assertIn("不参与候选选择", analysis)


def test_live_medians_align_by_case_id_not_candidate_position(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_performance(a, [("A", 20), ("B", 80)])
    write_performance(b, [("B", 40), ("A", 5)])
    result = MODULE.summarize(a, b)
    assert [row["speedup"] for row in result["cases"]] == [4, 2]
    assert MODULE.recompute_summary(result) == result
