# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
import pytest

from campaign_foundation.initial_plan import (
    build_initial_operator_plan,
    plan_initial_operator,
    validate_initial_operator_plan,
)
from test_foundation import source_fixture, make_campaign


def test_build_initial_operator_plan_schema_and_determinism(tmp_path):
    cfg = source_fixture(tmp_path)
    plan = build_initial_operator_plan(cfg)

    # Validate schema version and identity
    assert plan["schema_version"] == 1
    assert plan["model_version"] == "initial-cost-v1"
    assert plan["model_coverage"] == "full"
    assert plan["identity"]["soc"] == cfg.soc
    assert plan["identity"]["cann_version"] == cfg.cann_version

    # Validate chosen plan details
    chosen = plan["chosen_plan"]
    assert chosen["host_tiling"]["tile_size"] in (1024, 2048, 4096, 8192)
    assert chosen["kernel_dataflow"]["buffering"] in ("single", "ping_pong")
    assert chosen["kernel_dataflow"]["in_queue_depth"] >= 1
    assert chosen["kernel_dataflow"]["out_queue_depth"] >= 1
    assert len(chosen["buffers"]) >= 3
    assert chosen["tail_strategy"] == "data_copy_pad_aligned"

    # Validate predictions cover all open cases
    preds = plan["predictions"]
    assert len(preds) == len(cfg.case_ids)
    pred_case_ids = [p["case_id"] for p in preds]
    assert sorted(pred_case_ids) == sorted(cfg.case_ids)
    for p in preds:
        assert 0 < p["time_us_low"] <= p["time_us_high"]
        assert p["score_status"] in ("estimated", "unavailable")
        assert isinstance(p["dominant_terms"], list) and p["dominant_terms"]

    # Validate determinism: exact same plan on second run
    plan2 = build_initial_operator_plan(cfg)
    assert json.dumps(plan, sort_keys=True) == json.dumps(plan2, sort_keys=True)


def test_plan_initial_operator_file_and_hash(tmp_path):
    camp, _, cfg = make_campaign(tmp_path)
    workspace = tmp_path / "work"
    workspace.mkdir()

    plan, plan_hash = plan_initial_operator(camp, workspace)
    saved_file = workspace / "initial_operator_plan.json"
    assert saved_file.is_file()
    assert len(plan_hash) == 64
    loaded = json.loads(saved_file.read_text(encoding="utf-8"))
    assert loaded["chosen_plan"] == plan["chosen_plan"]
    assert len(loaded["predictions"]) == len(cfg.case_ids)


def test_validate_initial_operator_plan_rejects_missing_cases(tmp_path):
    cfg = source_fixture(tmp_path)
    plan = build_initial_operator_plan(cfg)

    # Corrupt case count
    corrupt = {**plan, "predictions": plan["predictions"][:1]}
    with pytest.raises(ValueError, match="predictions count does not match"):
        validate_initial_operator_plan(corrupt, cfg)

    # Corrupt case ID
    bad_pred = {**plan["predictions"][0], "case_id": "unknown/case"}
    corrupt_id = {**plan, "predictions": [bad_pred, *plan["predictions"][1:]]}
    with pytest.raises(ValueError, match="unexpected or duplicate predicted case ID"):
        validate_initial_operator_plan(corrupt_id, cfg)

    # Corrupt negative time
    bad_time = {**plan["predictions"][0], "time_us_low": -10.0}
    corrupt_time = {**plan, "predictions": [bad_time, *plan["predictions"][1:]]}
    with pytest.raises(ValueError, match="invalid time bounds"):
        validate_initial_operator_plan(corrupt_time, cfg)
