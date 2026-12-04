# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from argparse import Namespace
from dataclasses import asdict, replace
import json

import pytest

from cost_model import (
    Buffer,
    CasePlan,
    CostModel,
    OperatorPlan,
    Phase,
    Primitive,
    Profile,
    Record,
    Slice,
    Step,
    WorkGroup,
)
from cost_model.cli import evaluation_document
from cost_model.feedback import (
    Observation,
    fit,
    measured_pairs,
    paired,
    read_rows,
    validate,
)
from cost_model.residual import Example, Features, ResidualModel
from examples.fake_exp import FAKE_DEVICE


QUERY = Features(FAKE_DEVICE.soc, "profile-id", "Vector", 1, 1, 100, 20)


def observed(op, variant="A", body=100, time=220):
    return Observation(
        "shape", variant, Example(op, replace(QUERY, body_ns=body), time), {"1": time}
    )


def test_grouped_validation_and_profile_admission():
    rows = [r for op in "ABCDE" for r in (observed(op), observed(op, "B", 150, 320))]
    result = validate(rows)
    assert result["covered_variants"] == 10
    assert result["calibrated"]["mae_ns"] < result["analytic"]["mae_ns"]
    assert result["calibrated"]["mean_regret_ns"] == 0
    # Three training operators can support a lookup but cannot pass the nested holdout.
    assert validate(rows[:8])["covered_variants"] == 0
    assert not fit(rows[:6]).regimes
    assert not fit([r for r in rows if r.variant == "A"]).regimes


def test_regime_scope_bounds_and_operator_balance():
    examples = [observed(op).example for op in "ABC"]
    model = ResidualModel(examples + [observed("D", time=30).example] * 50)
    assert model.estimate(QUERY) == pytest.approx(20 + 100 * 2**0.5)
    assert model.estimate(replace(QUERY, floor_ns=160)) == 180
    for changed in (
        dict(profile="other"),
        dict(core_type="Cube"),
        dict(body_ns=200),
        dict(blocks=2),
    ):
        assert model.estimate(replace(QUERY, **changed)) is None


def test_fixed_series_sign_test_keeps_ties_and_controls_multiplicity():
    def pair(deltas, comparisons=1, margin=0):
        return paired(
            {str(i): 100 for i in range(len(deltas))},
            {str(i): 100 + d for i, d in enumerate(deltas)},
            comparisons,
            margin,
        )

    assert pair([1] * 3)["adjusted_p"] == 0.25
    assert pair([1] * 3)["median_difference_ci_ns"] == (None, None)
    assert pair([2] * 6)["decision"] == "first_faster"
    assert pair([2] * 6, 3)["decision"] == "unresolved"
    assert pair([-2] * 9)["decision"] == "second_faster"
    assert pair([-2] * 9)["median_difference_ci_ns"] == (-2, -2)
    assert pair([2] * 9, margin=2)["decision"] == "unresolved"
    assert pair([1] * 5 + [0] * 4)["decision"] == "unresolved"
    assert paired({"one": 100}, {"other": 99}, 1, 0)["decision"] == "unmatched_series"


def test_pairs_without_model_and_planned_interim_analyses(tmp_path):
    path = tmp_path / "pairs.json"
    rows = [
        dict(
            operator="new",
            case="s",
            soc="test",
            profile="run",
            variant=v,
            series_ns={str(i): t for i in range(6)},
        )
        for v, t in [("slow", 101), ("fast", 100)]
    ]
    path.write_text(json.dumps({"feedback_rows": rows}))
    assert measured_pairs([path], 0)["pairs"][0]["decision"] == "first_faster"
    assert measured_pairs([path], 0, looks=2)["pairs"][0]["decision"] == "unresolved"
    with pytest.raises(ValueError, match="positive"):
        measured_pairs([path], 0, looks=0)


def test_feedback_round_trip_through_plan_ranking_and_reference_scale(tmp_path):
    key = Primitive.tile("GM->UB", "float16", "float16", 32, 32)
    start = Primitive("TaskStart", path="Vector", elements=1)
    profile = Profile(
        FAKE_DEVICE,
        [Record(key, 100, "test"), Record(start, 20, "test")],
        QUERY.profile,
    )
    group = WorkGroup(
        (Buffer("x", "float16", 32),), (Step("read", key, writes=(Slice("x", 0, 32),)),)
    )
    plans = [OperatorPlan("v", (CasePlan("c", (Phase((group,)),)),))]
    model = ResidualModel([observed(op).example for op in "ABC"])
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model.document()))
    result = CostModel(profile, residual_model=ResidualModel.load(path)).evaluate_plans(
        plans, case_scales={"c": 2}
    )
    variant = result.variants[0]
    c = variant.cases[0]
    assert c.analytic_time_ns == 120 and c.execution_ns == 100 and c.startup_ns == 20
    assert variant.score_ns == pytest.approx(2 * model.estimate(QUERY))
    assert c.raw_time_ns * 2 == variant.score_ns == c.device_time_ns
    assert c.overlap_range_ns == pytest.approx((variant.score_ns, variant.score_ns))
    args = Namespace(feedback_operator="op", measurement_budget=None, measured=[])
    doc = evaluation_document(result, args)
    (row,) = doc["feedback_rows"]
    assert row["features"] == asdict(QUERY)
    row["series_ns"] = {"a": 210, "b": 230}
    path.write_text(json.dumps(doc))
    assert read_rows([path])[0].example.observed_ns == 220
    with pytest.raises(ValueError, match="duplicate"):
        read_rows([path, path])


def test_reject_correction_that_improves_error_but_worsens_choice():
    # The common regime for B receives an upward correction. A has no neighbours.
    rows = []
    for i, op in enumerate("ABCDE"):
        a = observed(op, body=110, time=240)
        a = replace(
            a,
            example=replace(
                a.example, features=replace(a.example.features, blocks=i + 2)
            ),
        )
        rows.extend((a, observed(op, "B", body=100, time=220)))
    assert not fit(rows).regimes
