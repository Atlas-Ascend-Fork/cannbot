# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read-only, bounded workflow_state.py inspect --brief through the real CLI."""

import json

from test_round_performance_report import Run
from test_search_policy import Run as SearchRun, write


def _active_brief(tmp_path):
    run = Run(tmp_path, objective={"mode": "fixed_rounds", "rounds": 2})
    run.command(
        "decision",
        "--decision",
        "extend",
        "--performance-standard",
        '{"objective": {"rounds": 5}}',
    )
    run.command(
        "mark",
        "--stage",
        "round2.analysis",
        "--status",
        "in_progress",
        "--context",
        "private notes",
        "--next-action",
        "review evidence",
    )
    run.command(
        "decision",
        "--awaiting",
        "--question",
        "continue?",
        "--safe-restore-point",
        "round1.complete",
    )
    before = run.state.read_bytes(), run.report.read_bytes()
    brief = run.command("inspect", "--brief")
    full = run.command("inspect")
    return run, before, brief, full


def test_brief_preserves_active_settings_wait_and_manifest_check(tmp_path):
    run, before, brief, full = _active_brief(tmp_path)
    assert "performance_standard" not in brief
    assert brief["performance_overview"]["mode"] == full["performance_standard"]["mode"]
    assert brief["manifest"] == full["manifest"]
    assert brief["verification"] == full["verification"]
    assert brief["state"] == str(run.state) and "--stage" in brief["details"]
    assert brief["configuration"] == {
        "backend": "ascendc",
        "tuning_mode": "standard",
        "target_socs": ["Ascend950"],
        "optimization_objective": {"mode": "fixed_rounds", "rounds": 5},
    }
    assert brief["current_stage"] == "round2.analysis"
    assert brief["stages"] == {"round2.analysis": {"status": "in_progress"}}
    assert brief["next_action"] == "review evidence"
    assert brief["operator"] == {"awaiting": True, "question": "continue?"}
    assert brief["safe_restore_point"] == "round1.complete"
    assert brief["search"] is None
    assert full["stages"]["round2.analysis"]["context"] == ["private notes"]
    assert full["recent_events"] and "recent_events" not in brief
    assert (run.state.read_bytes(), run.report.read_bytes()) == before
    manifest = tmp_path / "run-manifest.json"
    manifest.write_text(manifest.read_text() + "\n")
    assert "stale_inputs" in run.command("inspect", "--brief", expected=2)["error"]


def test_brief_bounds_history_and_keeps_unresolved_and_invalid_counts(tmp_path):
    run = Run(tmp_path, mode="generalization")
    state = json.loads(run.state.read_bytes())
    state["events"] = [{"stage": "old", "message": "verbose log"}] * 1000
    state["stages"] = {f"stage{i}": {"status": "invalid"} for i in range(1000)}
    state["stages"]["old"] = {"status": "complete", "artifacts": ["verbose log"] * 1000}
    state["case_convergence"] = {
        "cases": {str(i): {"status": "pending"} for i in range(1000)},
        "targets_error": "missing targets",
        "evidence_errors": {str(i): "changed source" for i in range(1000)},
    }
    state["terminal"] = {"status": "blocked", "reason_code": "external_blocker"}
    write(run.state, state)
    stages = ("--stage", "old", "--stage", "missing", "--recent", 1000)
    brief = run.command("inspect", "--brief", *stages)
    full = run.command("inspect", *stages)
    assert brief["terminal"] == state["terminal"]
    assert brief["stages"] == {"old": {"status": "complete"}, "missing": None}
    assert brief["invalid_stage_count"] == 1000
    assert len(brief["invalid_stages"]) == 3
    ledger = brief["case_convergence"]
    assert ledger["unresolved_count"] == ledger["counts"]["pending"] == 1000
    assert ledger["evidence_errors_count"] == 1000
    assert ledger["targets_error"] == "missing targets"
    assert len(ledger["unresolved"]) == len(ledger["evidence_errors"]) == 3
    assert (
        len(full["recent_events"])
        == len(full["case_convergence"]["unresolved"])
        == 1000
    )
    assert "verbose log" not in json.dumps(brief)
    assert len(json.dumps(brief)) < len(json.dumps(full)) // 10


def test_brief_distinguishes_search_anchor_from_measured_best(tmp_path):
    run = SearchRun(tmp_path)
    run.finish_round(1, values=(90, 90), selected=True)
    run.finish_round(2, values=(120, 120), selected=True)
    brief = run.cli("inspect", "--brief")
    full = run.cli("inspect")
    assert brief["best_performance"] == full["best_performance"]
    assert brief["best_performance"]["candidate"] == "s1"
    assert brief["search"]["anchor"] == full["search"]["anchor"]
    assert brief["search"]["anchor_decision"] == "s2"
    assert brief["search"]["anchor_status"] == "exploration"
    assert "observations" not in brief["search"]
    (tmp_path / "perf-1.csv").write_text("changed")
    stale = run.cli("inspect", "--brief")
    assert "changed" in stale["performance_unavailable"]["round1.complete"]


def test_brief_preserves_ranking_and_search_errors_without_dumping_notes(tmp_path):
    run = SearchRun(tmp_path)
    plan = run.plan(1, register=False)
    notes = write(
        plan.parent / "candidate-frontier-s1.json",
        {
            "prefilter": {"l0": {}},
            "nodes": [
                {
                    "scheme_id": f"idea{i}",
                    "status": "candidate",
                    "reason": "long note" * 100,
                }
                for i in range(100)
            ],
        },
    )
    run.cli(
        "mark",
        "--stage",
        "round1.analysis",
        "--status",
        "complete",
        "--artifact",
        plan,
        "--artifact",
        notes,
    )
    view = run.cli("inspect", "--brief")["search"]
    assert view["next_action"] == "implement"
    assert view["frontier"]["ranking_error"]
    assert view["pending_count"] == len(run.view()["pending_candidates"]) == 100
    assert len(view["pending_candidates"]) == 3
    assert "long note" not in json.dumps(view)
    notes.write_text("changed")
    invalid = run.cli("inspect", "--brief")["search"]
    assert invalid["next_action"] == "repair_evidence"
    assert invalid["error_count"] and invalid["errors"][0]["reason"]
    assert "pending_count" not in invalid
