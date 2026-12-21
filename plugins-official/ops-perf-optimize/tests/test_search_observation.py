# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Ranking uses existing summaries and preserves their policy decisions."""

import pytest

from test_search_evidence import make_index, write
from search import evidence, observe
import search_selection


def setup(tmp_path, values=None, holdout_values=None, standard=None):
    values = values or {"fast": [90, 90], "slow": [110, 120]}
    index = make_index(tmp_path / "tuning", values, standard=standard)
    frontier = {
        "nodes": [{"scheme_id": scheme, "cost": 1, "risk": 0.1} for scheme in values]
    }
    frontier_path = write(tmp_path / "frontier.json", frontier)
    measurements = write(
        tmp_path / "measurements.json", evidence.build(index, frontier)
    )
    holdout = None
    if holdout_values:
        h_index = make_index(
            tmp_path / "holdout",
            holdout_values,
            cases=("h1", "h2"),
            standard=standard,
            manifest=tmp_path / "tuning/manifest.json",
        )
        holdout = write(tmp_path / "holdout.json", evidence.build(h_index, frontier))
    return measurements, frontier_path, holdout


def test_ranks_summary_medians_without_creating_confidence_intervals(tmp_path):
    paths = setup(tmp_path)
    result = observe.build(*paths)
    assert result["recommended"] == "fast"
    assert result["confirmation_required"] is True
    assert result["confirmation_blocker"] is None and result["ready_for_confirmation"]
    fast = result["observations"][0]
    assert fast["score_distribution"]["unit"] == "case_ratio"
    assert fast["pareto_rank"] == 1
    assert "confidence_interval" not in fast
    assert "race" not in fast


def test_reused_median_evidence_needs_no_paired_recollection(tmp_path):
    paths = setup(tmp_path, holdout_values={"fast": [90, 100]})
    result = observe.build(*paths)
    assert result["ready_for_confirmation"] is True
    assert (
        result["confirmation_required"] is True
    )  # Formal workflow still owns acceptance.
    assert result["confirmation_blocker"] is None
    observation = write(tmp_path / "observation.json", result)
    selection = write(
        tmp_path / "selection.json", {"performance": {"selected_candidate": "baseline"}}
    )
    gate = write(tmp_path / "gate.json", {"decision": "pass"})
    merged = search_selection.build(
        selection,
        observation,
        None,
        gate,
        tmp_path / "tuning/fast-effect.json",
        [],
        "unknown",
        [],
        "",
    )
    assert merged["performance"]["selected_candidate"] == "baseline"
    assert "confidence_interval" not in merged["search"]


@pytest.mark.parametrize("value,passes", [(105, True), (106, False)])
def test_holdout_uses_the_same_inclusive_tolerance_as_delivery(tmp_path, value, passes):
    paths = setup(
        tmp_path, holdout_values={"fast": [80, value]}, standard={"mode": "tolerant"}
    )
    result = observe.build(*paths)
    assert (result["holdout"]["decision"] == "pass") is passes
    assert result["ready_for_confirmation"] is passes


def test_observation_cannot_be_attached_to_another_candidates_effect(tmp_path):
    observation = write(tmp_path / "observation.json", observe.build(*setup(tmp_path)))
    selection = write(tmp_path / "selection.json", {"selected_candidate": "baseline"})
    gate = write(tmp_path / "gate.json", {"decision": "pass"})
    with pytest.raises(ValueError, match="observation summary differs"):
        search_selection.build(
            selection,
            observation,
            "fast",
            gate,
            tmp_path / "tuning/slow-effect.json",
            [],
            "unknown",
            [],
            "",
        )


def test_holdout_regression_stays_unselected(tmp_path):
    result = observe.build(*setup(tmp_path, holdout_values={"fast": [120, 120]}))
    assert result["ready_for_confirmation"] is False
    assert result["confirmation_blocker"] == "evidence_pending"
    assert (
        result["no_go"] == []
    )  # Failure scope/retry evidence belongs to the existing workflow.


def test_unconfirmed_holdout_requires_review(tmp_path):
    result = observe.build(*setup(tmp_path, holdout_values={"fast": [102, 90]}))
    assert result["ready_for_confirmation"] is False
    assert result["confirmation_blocker"] == "evidence_pending"
    assert result["holdout"]["cases"][0]["classification"] == "pending"


def test_tuning_cases_cannot_be_used_as_holdout(tmp_path):
    measurements, frontier, _ = setup(tmp_path)
    with pytest.raises(ValueError, match="overlap"):
        observe.build(measurements, frontier, measurements)


def test_control_diagnostic_does_not_change_scores_or_verdicts(tmp_path):
    paths = setup(tmp_path, values={"fast": [90, 90], "control": [105, 105]})
    result = observe.build(*paths, neutral_control="control")
    fast = result["observations"][0]
    assert fast["score_distribution"]["samples"] == [0.9, 0.9]
    assert fast["differential"][0]["adjusted_ratio"] == pytest.approx(0.9 / 1.05)
    assert "adjusted_ci" not in fast["differential"][0]


def test_live_override_reuses_existing_values_and_allows_exploration(tmp_path):
    manifest = write(
        tmp_path / "manifest.json",
        {
            "configuration": {
                "performance_standard": {},
            }
        },
    )
    index = make_index(tmp_path / "measured", {"try": [80, 105]}, manifest=manifest)
    frontier = {"nodes": [{"scheme_id": "try"}]}
    saved = write(tmp_path / "evidence.json", evidence.build(index, frontier))
    fp = write(tmp_path / "frontier.json", frontier)
    result = observe.build(saved, fp)
    assert result["exploration_eligible"] and not result["eligible_for_confirmation"]
    write(
        tmp_path / "workflow-state.json",
        {
            "manifest": evidence.receipt(manifest),
            "operator": {
                "performance_overrides": {
                    "mode": "tolerant",
                    "tolerance": "custom",
                    "max_regression_percent": 5,
                }
            },
        },
    )
    result = observe.build(saved, fp)
    assert result["ready_for_confirmation"]


@pytest.mark.parametrize("statistic", ["mean", "min", "median"])
def test_case_ratio_statistic_and_repeat_boundary(tmp_path, statistic):
    from search.policy import validate_observation

    paths = setup(tmp_path, standard={"statistic": statistic})
    observation = observe.build(*paths)["observations"][0]
    assert observation["score_distribution"]["statistic"] == statistic
    validate_observation(observation)
    observation["confidence_interval"] = {"low": 0.8, "high": 1}
    with pytest.raises(ValueError, match="not repeated samples"):
        validate_observation(observation)
