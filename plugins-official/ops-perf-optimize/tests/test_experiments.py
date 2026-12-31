# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise concurrent screening receipts in synthetic local workspaces."""

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys

import pytest

from test_git_validator_clis import commit_fixture, git, write
from test_git_workspace import load, run_cli
from test_round_performance_report import Run, SCRIPTS
from test_case_ledger import LedgerRun, _objective, _one_round
from baseline_fixture import complete_phases
import experiments
from prepare_case_sets import _baseline_inputs
from workflow_state import artifact_identity, parser


def experiment(run, action, name, *args, error=None):
    options = [
        "experiment",
        action,
        "--state",
        str(run.state),
        "--id",
        name,
        *map(str, args),
    ]
    if error:
        # Keep concurrent writers in separate processes. Invalid requests need no fork.
        parsed = parser().parse_args(options)
        with pytest.raises(ValueError, match=error):
            parsed.func(parsed)
        return None
    result = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "workflow_state.py"), *options],
        capture_output=True,
        text=True,
        cwd=run.root,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def start(run, name, *args, change="tile=128", **kwargs):
    return experiment(
        run,
        "start",
        name,
        "--change",
        change,
        "--conditions",
        "subset=a; repeat=3",
        *args,
        **kwargs,
    )


def finish(run, name, *args, observation="pass, 20 us", **kwargs):
    evidence = run.root / f"{name}.txt"
    if not evidence.exists():
        evidence.write_text("synthetic measurement")
    return experiment(
        run,
        "finish",
        name,
        "--observation",
        observation,
        "--evidence",
        evidence,
        *args,
        **kwargs,
    )


def test_late_result_after_input_refresh_stays_diagnostic(tmp_path):
    run = Run(tmp_path)
    start(run, "tail")
    path = tmp_path / "run-manifest.json"
    manifest = load(path)
    manifest["inputs"]["reference_perf"] = {"path": "/new/inputs.csv"}
    path.write_text(json.dumps(manifest))
    run.command("sync-manifest")
    result = finish(run, "tail")
    assert result["status"] == "diagnostic"
    assert result["diagnostic_reason"] == "stale_inputs"


@pytest.fixture
def workspace(tmp_path):
    source = tmp_path / "original"
    write(source, "op/kernel.py", "def entry(x):\n    return x\n")
    write(source, "op/host.cpp", "int host;\n")
    write(source, "unrelated.cpp", "int untouched;\n")
    write(source, ".gitignore", "ignored.py\n")
    commit_fixture(source)
    root = tmp_path / "run"
    prepared = run_cli("prepare", "--code-dir", str(source), "--run-dir", str(root))
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    run = Run(root)
    manifest = root / "run-manifest.json"
    manifest.write_text(
        json.dumps({**load(manifest), "inputs": _baseline_inputs(source, root)})
    )
    run.command("sync-manifest")
    return run, source, root / "worktree"


def test_concurrent_read_only_experiments_are_separate_from_formal_state(tmp_path):
    run = Run(tmp_path)
    before = load(run.state)
    before["current_stage"] = "round1.analysis"
    before["stages"] = {"round1.analysis": {"status": "in_progress"}}
    before["case_convergence"] = {
        "reference_candidate": "verified",
        "cases": {"a": {"status": "pending"}},
    }
    run.state.write_text(json.dumps(before))
    formal = run.command("inspect", "--brief")
    with ThreadPoolExecutor(max_workers=4) as pool:
        trials = list(pool.map(lambda key: start(run, key), "abcde"))
        brief = run.command("inspect", "--brief")["experiments"]
        assert brief["counts"]["running"] == 5 and len(brief["running"]) == 3
        assert "records" not in brief
        assert trials[0]["parent"] == {"sha256": before["manifest"]["sha256"]}
        list(pool.map(lambda key: finish(run, key), "edcba"))
    after = load(run.state)
    events = after["events"][len(before["events"]):]
    assert [e["kind"] for e in events] == ["experiment_start"] * 5 + [
        "experiment_finish"
    ] * 5
    result = run.command("inspect")
    assert result["experiments"]["counts"] == dict(
        running=0, finished=5, cancelled=0, diagnostic=0
    )
    for key in (
        "stages",
        "current_stage",
        "case_convergence",
        "terminal",
        "safe_restore_point",
    ):
        assert before.get(key) == after.get(key)
    current = run.command("inspect", "--brief")
    for key in ("best_performance", "search", "case_convergence"):
        assert formal[key] == current[key]


def test_parallel_writers_are_isolated_and_dirty_workspace_can_be_reused(workspace):
    run, source, root = workspace
    other = run.root / "other"
    git(root, "worktree", "add", "--detach", str(other), "HEAD")
    parent = git(source, "rev-parse", "HEAD").strip()
    start(run, "a", "--allow", "op/kernel.py", "--parent", parent)
    start(run, "b", "--allow", "op/host.cpp", error="in use")
    start(run, "b", "--allow", "op/", "--workspace", other)
    write(root, "op/kernel.py", "def entry(x):\n    return x + 0\n")
    write(other, "op/tile.cpp", "int tile = 128;\n")
    write(other, "build/generated.cpp", "int generated;\n")
    write(other, "op/__pycache__/kernel.pyc", "generated")
    assert finish(run, "b", "--elapsed-s", "1.5")["elapsed_s"] == 1.5
    assert finish(run, "a")["elapsed_s"] >= 0
    start(run, "c", "--allow", "op/kernel.py")
    records = run.command("inspect")["experiments"]["records"]
    trial = records["a"]
    assert trial["parent"]["commit"] == parent
    assert trial["conditions"] == "subset=a; repeat=3" and trial["change"] == "tile=128"
    assert trial["observation"] == "pass, 20 us"
    assert trial["evidence"] == [artifact_identity(run.root / "a.txt")]
    assert (
        records["c"]["before"]
        == trial["after"]
        == {"op/kernel.py": artifact_identity(root / "op/kernel.py")["sha256"]}
    )
    assert set(records["b"]["after"]) == {"op/tile.cpp"}
    assert not git(source, "status", "--porcelain")
    assert git(root, "rev-parse", "HEAD").strip() == parent


def test_duplicate_replies_are_idempotent_and_conflicts_do_not_write(tmp_path):
    run = Run(tmp_path)
    finish(run, "a", error="unknown")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda key: start(run, key), "aa"))
    start(run, "a", change="another", error="conflicting")
    finish(run, "a", "--elapsed-s", "nan", error="finite")
    finish(run, "a", "--evidence", tmp_path / "missing", error="existing file")
    original = finish(run, "a")
    before = run.state.read_bytes()
    assert finish(run, "a") == original
    finish(run, "a", observation="other", error="conflicting")
    experiment(run, "cancel", "a", "--reason", "late", error="finished")
    (tmp_path / "a.txt").write_text("new contents")
    finish(run, "a", error="conflicting")
    assert run.state.read_bytes() == before
    assert len(load(run.state)["events"]) == 3


def test_late_returns_cannot_claim_a_new_parent_or_reused_checkout(workspace):
    run, _, root = workspace
    start(run, "a", "--allow", "op/host.cpp")
    for _ in range(2):
        experiment(run, "cancel", "a", "--reason", "redirect")
    experiment(run, "cancel", "a", "--reason", "other", error="conflicting")
    start(run, "b", "--allow", "op/kernel.py")
    write(root, "op/kernel.py", "def entry(x):\n    return x + 0\n")
    assert finish(run, "a")["diagnostic_reason"] == "cancelled"
    state = load(run.state)
    state["events"].append(
        {"kind": "search_plan", "sources": [{"commit": "new", "tree": "other"}]}
    )
    run.state.write_text(json.dumps(state))
    stale = finish(run, "b")
    assert (
        stale["status"] == "diagnostic" and stale["diagnostic_reason"] == "stale_parent"
    )
    records = run.command("inspect")["experiments"]["records"]
    assert records["a"]["cancel_reason"] == "redirect"
    assert all("after" not in item for item in records.values())
    assert all(item["evidence"] for item in records.values())


def test_protect_original_source_and_boundaries_at_start_and_finish(workspace):
    run, source, root = workspace
    start(run, "a", "--allow", "op", "--workspace", source, error="isolated checkout")
    start(run, "a", "--allow", "op", "--parent", "other", error="parent differs")
    for name in (
        "../escape.py",
        "/tmp/file.py",
        "op_api/iface.h",
        "op/golden.py",
        "tests/run.py",
    ):
        start(run, "a", "--allow", name, error="protected")
    for link in ("symlink_to", "hardlink_to"):
        alias = root / "op/alias.py"
        getattr(alias, link)(source / "op/kernel.py")
        start(run, "a", "--allow", "op/alias.py", error="isolated file")
        alias.unlink()
    start(run, "a", "--allow", "op", "--allow", "helper.py")
    before = run.state.read_bytes()
    (root / "helper.py").mkdir()
    finish(run, "a", error="scope changed")
    (root / "helper.py").rmdir()
    for name, error in (
        ("unrelated.cpp", "outside"),
        ("ignored.py", "outside"),
        ("op/op_proto/iface.h", "protected"),
        ("op/thresholds.py", "protected"),
        ("op/checker.py", "protected"),
        ("op/comparator.py", "protected"),
        ("op/conftest.py", "protected"),
        ("op/cases.csv", "protected"),
        ("op/golden.py", "protected"),
    ):
        previous = (root / name).read_bytes() if (root / name).is_file() else None
        write(root, name, "modified")
        finish(run, "a", error=error)
        if previous is None:
            (root / name).unlink()
        else:
            (root / name).write_bytes(previous)
    git(root, "mv", "op/host.cpp", "op/renamed.cpp")
    finish(run, "a", error="deleted")
    git(root, "mv", "op/renamed.cpp", "op/host.cpp")
    write(root, "op/kernel.py", "def entry(x, y): return x\n")
    finish(run, "a", error="signature")
    assert run.state.read_bytes() == before
    assert not git(source, "status", "--porcelain")


def test_manifest_and_workspace_registration_must_match(workspace):
    run, _, _ = workspace
    registration = run.root / "baseline/baseline.json"
    registration.write_text(registration.read_text() + "\n")
    start(run, "a", "--allow", "op", error="registration changed")
    manifest = run.root / "run-manifest.json"
    manifest.write_text(manifest.read_text() + "\n")
    start(run, "a", error="stale_inputs")


def _cli(run, command):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            str(SCRIPTS / "workflow_state.py"),
            *command,
            "--state",
            str(run.state),
        ],
        cwd=run.root,
        capture_output=True,
        text=True,
    )


def _race(run, first, second):
    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(lambda args: _cli(run, args), [first, second]))


def _run_lock_race(tmp_path):
    run = LedgerRun(tmp_path, objective=_objective("aggregate"))
    _one_round(run, "cand", [40, 100, 100], "cand-1")
    complete_phases(tmp_path / "run-manifest.json", run.command, [40, 100, 100])
    close = [
        "finish",
        "--status",
        "success",
        "--reason-code",
        "completed",
        "--message",
        "all done",
    ]
    start(run, "abandoned")
    finish(run, "abandoned")
    (tmp_path / "abandoned.txt").unlink()
    start(run, "active")
    before = run.state.read_bytes()
    refused = _cli(run, close)
    assert refused.returncode == 2 and "active" in refused.stdout
    assert run.state.read_bytes() == before
    experiment(run, "cancel", "active", "--reason", "cleanup")
    launch = [
        "experiment",
        "start",
        "--id",
        "race",
        "--change",
        "tail",
        "--conditions",
        "subset",
    ]
    opened, closed = _race(run, launch, close)
    assert sorted([opened.returncode, closed.returncode]) == [0, 2]
    state = load(run.state)
    if opened.returncode == 0:
        assert "terminal" not in state and "race" in closed.stdout
        finish(run, "race")
        run.command(*close)
    else:
        assert state["terminal"]["status"] == "success"
    return run, close, load(run.state)


def _check_screening_repair(run, close, before, tmp_path):
    start(run, "new", error="success")
    assert not experiments.view(before)["running"]
    assert experiments.view(before)["invalid_evidence"] == ["abandoned"]
    # A retry can repair or withdraw screening observations, never the final decision.
    dropped = tmp_path / "abandoned.txt"
    dropped.write_text("synthetic measurement")
    assert not run.command(*close).get("warnings")
    assert "experiment_warnings" not in load(run.state)
    dropped.unlink()
    assert run.command(*close)["warnings"][0]["id"] == "abandoned"
    assert (
        run.command("inspect", "--brief")["experiments"]["invalid_evidence_count"] == 1
    )
    assert "证据失效" in run.report.read_text()
    identical = run.state.read_bytes()
    run.command(*close)
    assert run.state.read_bytes() == identical
    assert finish(run, "active")["status"] == "diagnostic"
    after = load(run.state)
    for key in ("terminal", "stages", "case_convergence", "safe_restore_point"):
        assert after[key] == before[key]


def test_finish_and_dispatch_share_one_lock(tmp_path):
    run, close, before = _run_lock_race(tmp_path)
    _check_screening_repair(run, close, before, tmp_path)


def test_cancel_racing_with_finish_never_promotes_cancelled_results(tmp_path):
    run = Run(tmp_path)
    start(run, "a")
    evidence = tmp_path / "a.txt"
    evidence.write_text("measurement")
    cancel = ["experiment", "cancel", "--id", "a", "--reason", "redirect"]
    reply = [
        "experiment",
        "finish",
        "--id",
        "a",
        "--observation",
        "ok",
        "--evidence",
        str(evidence),
    ]
    cancelled, finished = _race(run, cancel, reply)
    assert finished.returncode == 0
    record = run.command("inspect")["experiments"]["records"]["a"]
    if cancelled.returncode == 0:
        assert record["status"] == "diagnostic"
        assert record["diagnostic_reason"] == "cancelled"
    else:
        assert cancelled.returncode == 2 and "finished" in cancelled.stdout
        assert record["status"] == "finished"


@pytest.mark.parametrize(
    "status", ["success", "failed", "blocked", "awaiting_operator", None]
)
def test_terminal_or_waiting_run_can_only_drain_existing_work(tmp_path, status):
    run = Run(tmp_path)
    for name in ("finished", "active", "pending"):
        start(run, name)
    original = finish(run, "finished")
    # Older state files can contain a successful close with outstanding work.
    state = load(run.state)
    if status:
        state["terminal"] = {"status": status, "message": "paused or closed"}
    else:
        state["operator"]["awaiting"] = True
    run.state.write_text(json.dumps(state))
    before = run.state.read_bytes()
    start(run, "new", error=status or "awaiting_operator")
    start(run, "finished")
    assert finish(run, "finished") == original
    start(run, "active", change="different", error="conflicting")
    assert run.state.read_bytes() == before
    experiment(run, "cancel", "pending", "--reason", "cleanup")
    late = finish(run, "active")
    assert late["status"] == "diagnostic"
    assert finish(run, "active") == late
    after = load(run.state)
    assert after.get("terminal") == state.get("terminal")
    assert after["operator"] == state["operator"]
    assert not experiments.view(after)["running"]


def test_damaged_observations_are_warnings_and_can_be_restored(tmp_path):
    run = Run(tmp_path)
    start(run, "probe")
    first = tmp_path / "probe.txt"
    second = tmp_path / "second.txt"
    second.write_text("second")
    finish(run, "probe", "--evidence", second, observation="keep this idea")
    receipts = load(run.state)["events"]
    first.unlink()
    second.write_text("modified")
    for _ in range(2):
        check = run.command("verify")
        assert check["status"] == "valid" and not check["invalid"]
        assert {(w["id"], w["path"]) for w in check["warnings"]} == {
            ("probe", str(first)),
            ("probe", str(second)),
        }
        brief = run.command("inspect", "--brief")["experiments"]
        assert brief["counts"]["finished"] == 0
        assert brief["invalid_evidence_count"] == 1
        assert brief["invalid_evidence"] == ["probe"]
        record = run.command("inspect")["experiments"]["records"]["probe"]
        assert record["status"] == "diagnostic"
        assert record["diagnostic_reason"] == "invalid_evidence"
        assert len(record["evidence_errors"]) == 2
        assert "证据失效" in run.report.read_text()
        assert "keep this idea" not in run.report.read_text()
    assert all(event in load(run.state)["events"] for event in receipts)
    first.write_text("synthetic measurement")
    second.write_text("second")
    assert not run.command("verify").get("warnings")
    assert run.command("inspect")["experiments"]["counts"]["finished"] == 1


def test_same_file_compared_with_each_historical_digest(tmp_path, monkeypatch):
    run = Run(tmp_path)
    shared = tmp_path / "shared"
    shared.write_text("v1")
    for name in ("a", "b", "c"):
        start(run, name)
        if name == "c":
            shared.write_text("v2")
        experiment(run, "finish", name, "--observation", "ok", "--evidence", shared)
    state = load(run.state)
    import workflow_state

    calls = []
    original = workflow_state.file_sha

    def count(path):
        calls.append(path)
        return original(path)

    monkeypatch.setattr(workflow_state, "file_sha", count)
    assert {w["id"] for w in experiments.verify(state)} == {"a", "b"}
    assert calls == [shared]
    assert experiments.view(state)["counts"]["finished"] == 1
    shared.rename(tmp_path / "moved")
    shared.symlink_to(tmp_path / "moved")
    assert len(experiments.verify(state)) == 3
    shared.unlink()
    shared.mkdir()
    assert len(experiments.verify(state)) == 3
    assert calls == [shared]


def test_experiment_warning_never_masks_an_invalid_formal_dependency(tmp_path):
    run = Run(tmp_path)
    base = run.performance("base", [100] * 3)
    candidate = run.performance("candidate", [50] * 3)
    summary = run.effects("effect", base, candidate)
    run.complete("final.performance", (summary, summary), scope="full")
    start(run, "diagnosis")
    finish(run, "diagnosis", "--evidence", candidate)
    candidate.unlink()
    result = run.command("verify", expected=2)
    assert result["status"] == "invalid" and result["invalid"]
    assert any(item["id"] == "diagnosis" for item in result["warnings"])
    assert load(run.state)["stages"]["final.performance"]["status"] == "invalid"
