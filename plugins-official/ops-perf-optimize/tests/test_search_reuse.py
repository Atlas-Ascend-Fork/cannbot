# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Regressions for search policy reuse."""

import sys
from pathlib import Path

import pytest

SCRIPTS = (
    Path(__file__).resolve().parents[1] / "skills/ops-perf-optimize-workflow/scripts"
)
sys.path.insert(0, str(SCRIPTS))
# ruff: noqa: E402
import search_policy
from search import policy
from test_search_frontier import frontier


def test_both_policy_imports_share_git_and_csv_contracts(tmp_path):
    assert search_policy is policy
    parent = {"commit": "a" * 40, "tree": "b" * 40}
    f = frontier(tmp_path)
    f["parent"] = parent
    search_policy.validate_parent({"parent": parent}, None)
    policy.validate_frontier(f)
    cases = tmp_path / "cases.csv"
    cases.write_text("shape,dtype\n128,float32\n")
    assert policy.case_ids(cases) == ["row-2"]
    with pytest.raises(ValueError, match="invalid git parent"):
        policy.validate_parent({"parent": {"commit": "bad", "tree": "b" * 40}}, None)


def test_failed_attempts_do_not_increase_stagnation():
    event = {
        "kind": "search_result",
        "result": {"scheme_id": "s1", "outcome": "precision_failed"},
        "classification": "precision_failed",
        "context": "c",
    }
    replay = policy.replay({"events": [event]})
    assert replay["stagnation"] == 0
    assert replay["results"]["s1"] == event


def test_supplied_measurement_statistics_must_still_be_valid(tmp_path):
    from test_search_policy import Run, write

    run = Run(tmp_path)
    contract = run.plan(1)
    args, _, _ = run.outcome(1, contract, values=(90, 90), selected=True)
    path = tmp_path / "round1/selection.json"
    selection = search_policy.load(path)
    selection["search"]["score_distribution"] = {"samples": []}
    write(path, selection)
    before = run.state.read_bytes()
    assert "score_distribution" in run.cli("mark", *args, ok=False)["error"]
    assert run.state.read_bytes() == before


def test_f2_observation_payload_has_explicit_mechanism_keys():
    event = {
        "classification": "measured",
        "result": {
            "mechanism": {"id": "m", "status": "verified"},
            "retry_condition": "none",
        },
    }
    decisions = {"s1": (None, {"search": {"mechanism": "axis-x"}})}
    row = search_policy.observation_payload("s1", event, decisions)
    assert row["scheme_id"] == "s1"
    assert row["mechanism_id"] == "axis-x"
    assert row["mechanism_status"] == "verified"
    assert row["classification"] == "measured"
    assert row["mechanism"]["id"] == "m"
