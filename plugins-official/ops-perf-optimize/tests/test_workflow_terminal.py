# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# the CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You should not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise terminal writes, recovery and re-verification via the installed CLI."""

import json

import pytest

from test_case_ledger import LedgerRun, _objective, _one_round, complete_phases
from test_round_performance_report import Run


def close(run, status="success", reason="completed", message="done", **opts):
    return run.command(
        "finish",
        "--status",
        status,
        "--reason-code",
        reason,
        "--message",
        message,
        **opts,
    )


def completed(tmp_path):
    run = LedgerRun(tmp_path, objective=_objective("aggregate"))
    _one_round(run, "trial", [40, 100, 100], "winner")
    complete_phases(tmp_path / "run-manifest.json", run.command, [40, 100, 100])
    close(run)
    return run


@pytest.mark.parametrize("first", ["verify", "finish"])
def test_withdraw_stale_delivery_until_reaccepted(tmp_path, first):
    run = completed(tmp_path)
    before = json.loads(run.state.read_bytes())["terminal"]
    assert before["performance_accepted"]
    gate = tmp_path / "integration-candidate.csv"
    original = gate.read_bytes()
    gate.unlink()
    if first == "finish":
        close(run, expected=2)
    else:
        run.command("verify", expected=2)
    state = json.loads(run.state.read_bytes())
    assert not state.get("terminal")
    assert state["safe_restore_point"] == "phase.implementation"
    assert state["operator"]["safe_restore_point"] == state["safe_restore_point"]
    assert any(e.get("previous_terminal") == before for e in state["events"])
    assert "待复核" in run.report.read_text()
    assert run.command("verify", expected=2)["status"] == "invalid"
    gate.write_bytes(original)
    # Repairing the file alone does not re-accept the checkpoint.
    assert run.command("verify", expected=2)["status"] == "invalid"
    run.command(
        "mark",
        "--stage",
        "phase.integration",
        "--status",
        "complete",
        "--artifact",
        tmp_path / "VERIFY_REPORT.md",
        "--artifact",
        tmp_path / "postprocess-performance-Ascend950.json",
    )
    assert run.command("verify")["status"] == "valid"
    close(run)
    assert run.command("inspect")["terminal"]["performance_accepted"]


def test_terminal_writes_are_guarded_and_replays_idempotent(tmp_path):
    run = completed(tmp_path)
    before = run.state.read_bytes()
    close(run)
    run.command("case-ledger")
    for cmd in [
        ("progress", "--message", "late"),
        ("mark", "--stage", "phase.integration", "--status", "invalid"),
        ("case-converge", "--case-id", "b", "--status", "waived", "--reason", "old"),
        ("structural-direction", "--id", "x", "--status", "not_attempted"),
        ("sync-manifest",),
        ("decision", "--decision", "unspecified"),
        ("decision", "--awaiting", "--question", "restart?"),
    ]:
        assert "success" in run.command(*cmd, expected=2)["error"]
    close(run, status="failed", reason="workflow_error", expected=2)
    assert run.state.read_bytes() == before
    run.command("decision", "--decision", "user extended scope", "--reopen")
    run.command("progress", "--message", "back to work")
    assert "terminal" not in json.loads(run.state.read_bytes())


@pytest.mark.parametrize("status", ["blocked", "awaiting_operator", "failed"])
def test_paused_run_only_resumes_on_explicit_decision(tmp_path, status):
    run = Run(tmp_path)
    close(run, status, "external_blocker")
    run.command("progress", "--message", "new work", expected=2)
    run.command("decision", "--decision", "  ", expected=2)
    assert run.command("verify")["status"] == "valid"
    assert run.command("inspect", "--brief")["terminal"]["status"] == status
    if status == "failed":
        run.command("decision", "--decision", "not an explicit reopen", expected=2)
    run.command(
        "decision",
        "--decision",
        "resolved",
        *(["--reopen"] if status == "failed" else []),
    )
    run.command("progress", "--message", "resumed")
    assert not run.command("inspect", "--brief")["terminal"]


def test_invalid_baseline_suspends_comparisons(tmp_path):
    run = completed(tmp_path)
    assert run.command("inspect")["best_performance"]["candidate"] == "winner"
    run.targets.unlink()
    run.command("verify", expected=2)
    view = run.command("inspect", "--brief")
    assert not view["best_performance"]
    assert not view["terminal"]
    assert view["case_convergence"]["targets_error"]


def test_invalid_manifest_revokes_success_even_if_unreadable(tmp_path):
    run = completed(tmp_path)
    cfg = tmp_path / "run-manifest.json"
    original = cfg.read_bytes()
    cfg.write_text("{malformed")
    for _ in range(2):
        assert run.command("verify", expected=2)["invalid"][0]["kind"] == "manifest"
    assert not json.loads(run.state.read_bytes()).get("terminal")
    assert "待复核" in run.report.read_text()
    cfg.write_bytes(original)
    assert run.command("verify")["status"] == "valid"
    close(run)


def test_discarded_diagnostic_only_warns_unless_formally_referenced(tmp_path):
    from test_search_policy import Run as SearchRun

    run = SearchRun(tmp_path)
    contract = run.plan(1)
    note = tmp_path / "discarded.log"
    note.write_text("failed compile details")
    run.cli(
        "mark",
        "--stage",
        "round1.diagnosis.s1",
        "--status",
        "complete",
        "--artifact",
        note,
    )
    args, _, _ = run.outcome(1, contract, kind="implementation_failed")
    run.cli("mark", *args)
    note.unlink()
    for _ in range(2):
        result = run.cli("verify")
        assert result["warnings"][0]["path"] == str(note)
    run.evidence.unlink()
    assert run.cli("verify", ok=False)["status"] == "invalid"


@pytest.mark.parametrize("status", ["in_progress", "skipped"])
def test_restarting_or_skipping_does_not_clear_damage(tmp_path, status):
    run = completed(tmp_path)
    (tmp_path / "trial.csv").unlink()
    run.command("verify", expected=2)
    run.command("mark", "--stage", "round1.complete", "--status", status)
    run.command("verify", expected=2)
    close(run, expected=2)
    run.targets.unlink()
    run.command("verify", expected=2)
    run.command("mark", "--stage", "phase.baseline", "--status", "in_progress")
    assert run.command("verify", expected=2)["status"] == "invalid"
    view = run.command("inspect", "--brief")
    assert not view["best_performance"]
    assert view["safe_restore_point"] == "inputs_frozen"


def test_verdict_loss_requires_a_new_decision(tmp_path):
    run = LedgerRun(tmp_path, objective=_objective("per_case"))
    _one_round(run, "trial", [40, 100, 40], "winner")
    verdict = run.verdict("b", "winner")
    args = ("case-converge", "--case-id", "b", "--status")
    run.command(*args, "converged", "--verdict", verdict)
    complete_phases(tmp_path / "run-manifest.json", run.command, [40, 100, 40])
    close(run, reason="ceiling_bound")
    verdict.unlink()
    for _ in range(2):
        assert run.command("verify", expected=2)["invalid"][0]["kind"] == "case_verdict"
    run.command(*args, "waived", "--reason", "approved exception")
    assert run.command("verify")["status"] == "valid"


def test_can_report_a_broken_manifest_after_success(tmp_path):
    run = completed(tmp_path)
    (tmp_path / "run-manifest.json").write_text(
        '{"configuration":null,"inputs":{},"collections":{}}'
    )
    assert run.command("verify", expected=2)["invalid"][0]["kind"] == "manifest"
    close(run, "blocked", "input_invalid", "rebuild required")
    assert json.loads(run.state.read_bytes())["terminal"]["status"] == "blocked"
    assert "blocked" in run.report.read_text()


def test_recover_previous_full_candidate_after_damaged_final(tmp_path):
    run = LedgerRun(tmp_path, objective=_objective("aggregate"))
    _one_round(run, "trial", [40, 100, 100], "winner")
    final = run.performance("target", [30, 100, 100])
    summary = run.effects("other", tmp_path / "original.csv", final)
    run.complete("final.performance", (summary, summary), "other", scope="full")
    assert run.command("inspect")["best_performance"]["candidate"] == "other"
    final.unlink()
    run.command("verify", expected=2)
    assert run.command("inspect")["best_performance"]["candidate"] == "winner"


def test_lost_exploration_verdict_does_not_override_a_fresh_delivery(tmp_path):
    run = LedgerRun(tmp_path, objective=_objective("per_case"))
    _one_round(run, "trial", [40, 100, 40], "winner")
    verdict = run.verdict("b", "winner")
    run.command(
        "case-converge", "--case-id", "b", "--status", "converged", "--verdict", verdict
    )
    complete_phases(tmp_path / "run-manifest.json", run.command, [40, 90, 40])
    verdict.unlink()
    assert close(run)["status"] == "success"
    result = run.command("verify")
    assert result["status"] == "valid"
    assert result["warnings"] == [{"kind": "case_verdict", "case_id": "b"}]
    assert run.command("inspect")["terminal"]["target_met"] is False
