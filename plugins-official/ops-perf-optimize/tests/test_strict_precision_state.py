# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0

"""Offline state transitions using real capture arrays and Git commits."""

import json
import sys
from pathlib import Path

import numpy as np
import pytest

from test_strict_precision_captures import make_captures

SCRIPTS = (
    Path(__file__).resolve().parents[1] / "skills/ops-perf-optimize-workflow/scripts"
)
sys.path.insert(0, str(SCRIPTS))
import workflow_state as state_tool  # noqa: E402
from git_tree import run_git as git


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def revisions(root):
    repo = root / "original"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "Offline Test")
    git(repo, "config", "user.email", "test@example.invalid")
    git(repo, "commit", "--allow-empty", "-m", "original")
    original = git(repo, "rev-parse", "HEAD").strip()
    worktree = root / "worktree"
    git(repo, "worktree", "add", "--detach", str(worktree))
    git(worktree, "commit", "--allow-empty", "-m", "candidate")
    accepted = git(worktree, "rev-parse", "HEAD").strip()
    git(repo, "merge", "--ff-only", accepted)
    return repo, original, accepted


def stub_performance(root, monkeypatch):
    summary = root / "summary.json"
    write_json(
        summary,
        {
            "baseline_path": "original",
            "candidate_path": "optimized",
            "cases": [{"case_id": "shared"}, {"case_id": "expected-error"}],
        },
    )
    # The performance summary protocol has its own tests. Isolate precision
    # transitions from measurements while retaining the real command state writes.
    monkeypatch.setattr(
        state_tool, "_phase_artifact_check", lambda args, *a, **kw: args.artifact or []
    )

    def record_selection(args, state, record, manifest):
        if args.stage == "round1.complete":
            state["events"].append(
                dict(
                    kind="search_result",
                    round="round1",
                    anchor={"commit": None},
                    result={"scheme_id": args.selected_candidate},
                )
            )

    monkeypatch.setattr(state_tool, "_complete_search_checkpoint", record_selection)
    monkeypatch.setattr(state_tool, "_recompute_case_ledger", lambda *args: None)
    monkeypatch.setattr(
        state_tool, "_validate_checkpoint_summaries", lambda *args: None
    )
    monkeypatch.setattr(
        state_tool,
        "prepare_performance",
        lambda args: (
            {
                "round_summary": str(summary),
                "cumulative_summary": str(summary),
                "scope": "full",
                "selected_candidate": args.selected_candidate,
            },
            [str(summary)],
        ),
    )
    monkeypatch.setattr(
        state_tool, "commit", lambda path, record: write_json(path, record)
    )


@pytest.fixture
def run(tmp_path, monkeypatch):
    manifest_path, baseline_path, candidate_path = make_captures(tmp_path)
    root = manifest_path.parent
    repo, original, accepted = revisions(root)
    manifest = state_tool.read_json(manifest_path)
    candidate_path = candidate_path.rename(
        candidate_path.with_name("strict-candidate.json")
    )
    manifest["configuration"]["precision_diagnosis_policy"] = "persistent"
    manifest["configuration"]["experience_policy"] = {"id": "disabled", "version": 1}
    manifest["configuration"]["target_socs"].append("Ascend950Sibling")
    manifest["inputs"]["code"] = {"path": str(repo), "git": {"head_commit": original}}
    workspace = root / "baseline/baseline.json"
    tag = "perf-opt/custom-run-id/final"
    git(repo, "tag", tag, accepted)
    write_json(
        workspace,
        {
            "path": str(root / "worktree"),
            "repo": str(repo),
            "final_tag": tag,
            "baseline_commit": original,
            "baseline_tree_sha": git(repo, "rev-parse", original + "^{tree}").strip(),
        },
    )
    manifest["inputs"]["workspace"] = state_tool.artifact_identity(workspace)
    write_json(manifest_path, manifest)
    for path, commit in (
        (baseline_path, original),
        (candidate_path, accepted),
    ):
        doc = state_tool.read_json(path)
        doc["implementation"] = commit
        for row in doc["cases"]:
            receipt = path.parent / row["runtime"]
            value = json.loads(receipt.read_text())
            value["implementation"] = commit
            write_json(receipt, value)
        doc["cases"] += [{**row, "soc": "Ascend950Sibling"} for row in doc["cases"]]
        write_json(path, doc)
    state_path = root / "workflow-state.json"
    stub_performance(root, monkeypatch)
    args = state_tool.parser().parse_args(
        ["start", "--state", str(state_path), "--manifest", str(manifest_path)]
    )
    assert state_tool.command_start(args) == 0

    return (
        (manifest_path, state_path),
        (baseline_path, candidate_path),
        (original, accepted),
        stage_marker(state_path),
    )


def stage_marker(state_path):
    def mark(stage, *artifacts, selected=None, status="complete"):
        args = [
            "mark",
            "--state",
            str(state_path),
            "--stage",
            stage,
            "--status",
            status,
        ]
        for path in artifacts:
            args += ["--artifact", str(path)]
        if selected:
            args += ["--selected-candidate", selected]
        assert state_tool.command_mark(state_tool.parser().parse_args(args)) == 0
        return state_tool.read_json(state_path)["stages"][stage]

    return mark


def test_strict_candidate_rejection_promotion_and_final_per_soc(run, monkeypatch):
    _, (baseline, candidate), (_, commit), mark = run
    mark("phase.baseline", baseline)
    with pytest.raises(ValueError, match="slot 0"):
        mark("round1.impl.scheme", candidate)
    np.save(
        candidate.parent / "functional-0-actual.npy", np.array([1.00010], np.float32)
    )
    with pytest.raises(ValueError, match="accepted candidate"):
        mark("round1.complete", selected="scheme")
    trial = mark("round1.impl.scheme", candidate)
    assert trial["strict_precision"]["implementation"] == commit
    with pytest.raises(ValueError, match="accepted candidate"):
        mark("round1.complete", selected="unrelated")
    mark("round1.complete", selected="scheme")
    final = mark("final.performance", candidate, selected=commit)
    assert len(final["strict_precision"]["checks"][0]["results"]) == 8
    for soc in ("Ascend950", "Ascend950Sibling"):
        mark(f"integration.performance.{soc}", candidate, selected=commit)
    import strict_precision_gate

    def unexpected_evaluation(*args):
        raise AssertionError("unchanged accepted evidence was recomputed")

    monkeypatch.setattr(strict_precision_gate, "evaluate", unexpected_evaluation)
    mark("phase.implementation")
    integrated = mark("phase.integration")
    assert [check["soc"] for check in integrated["strict_precision"]["checks"]] == [
        "Ascend950",
        "Ascend950Sibling",
    ]


def test_strict_stale_baseline_and_wrong_commit(run):
    _, (baseline, candidate), (original, _), mark = run
    mark("phase.baseline", baseline)
    doc = state_tool.read_json(candidate)
    doc["implementation"] = original
    write_json(candidate, doc)
    np.save(
        candidate.parent / "functional-0-actual.npy", np.array([1.00010], np.float32)
    )
    with pytest.raises(ValueError, match="different candidate commit"):
        mark("round1.impl.scheme", candidate)
    with pytest.raises(ValueError, match="cannot be skipped"):
        mark("final.performance", status="skipped")
    np.save(baseline.parent / "functional-0-golden.npy", np.array([2.0], np.float32))
    with pytest.raises(ValueError, match="artifact changed"):
        mark("round1.impl.scheme", candidate)
    with pytest.raises(ValueError, match="cannot replace"):
        mark("phase.baseline", baseline)


def test_resume_custom_policy_requires_same_three_limits(run):
    (manifest_path, state_path), *_ = run
    manifest = state_tool.read_json(manifest_path)
    state = state_tool.read_json(state_path)
    config = manifest["configuration"]
    config.update(
        strict_precision_level="CUSTOM",
        strict_precision_limits={"mare_ratio": 2, "mere_ratio": 1.2, "rmse_ratio": 1.1},
    )
    state["strict_precision"] = {
        key: config[key] for key in ("strict_precision_mode", "strict_precision_level")
    }
    state["strict_precision"]["strict_precision_limits"] = config[
        "strict_precision_limits"
    ].copy()
    state_tool.validate_frozen_settings(state, manifest)
    config["strict_precision_limits"]["rmse_ratio"] = 1.2
    with pytest.raises(ValueError, match="settings changed"):
        state_tool.validate_frozen_settings(state, manifest)


def test_disabled_precision_and_manifest_sync(run):
    (manifest_path, state_path), _, _, mark = run
    manifest = state_tool.read_json(manifest_path)
    config = manifest["configuration"]
    config.pop("strict_precision_mode")
    config.pop("strict_precision_level")
    write_json(manifest_path, manifest)
    args = state_tool.parser().parse_args(["sync-manifest", "--state", str(state_path)])
    with pytest.raises(ValueError, match="settings changed"):
        state_tool.command_sync_manifest(args)
    state = state_tool.read_json(state_path)
    state.pop("strict_precision")
    write_json(state_path, state)
    state_tool.command_sync_manifest(args)
    assert "strict_precision" not in mark("round1.impl.scheme")


def test_search_promotion_binds_conformance_commit(run):
    (manifest_path, state_path), (baseline, candidate), (original, accepted), mark = run
    mark("phase.baseline", baseline)
    np.save(
        candidate.parent / "functional-0-actual.npy", np.array([1.00010], np.float32)
    )
    mark("round1.impl.scheme", candidate)
    state = state_tool.read_json(state_path)
    trial = state["stages"]["round1.impl.scheme"]
    state["search_policy"] = {}
    event = {
        "kind": "search_result",
        "round": "round1",
        "anchor": {"commit": original},
        "result": {"scheme_id": "scheme"},
    }
    state["events"].append(event)
    record = {"artifacts": [], "performance": {"selected_candidate": "scheme"}}
    from strict_precision_state import _strict_round_selection

    with pytest.raises(ValueError, match="accepted candidate"):
        _strict_round_selection(state, "round1.complete", record, manifest_path)
    event["anchor"]["commit"] = accepted
    _strict_round_selection(state, "round1.complete", record, manifest_path)
    assert record.get("strict_precision") == trial["strict_precision"]
    assert record["artifacts"]


def test_final_tag_binds_delivery_even_if_worktree_moves(run):
    (manifest_path, _), (baseline, candidate), (_, accepted), mark = run
    mark("phase.baseline", baseline)
    np.save(
        candidate.parent / "functional-0-actual.npy", np.array([1.00010], np.float32)
    )
    root = manifest_path.parent
    git(root / "worktree", "switch", "-c", "perf-opt/custom-run-id/work")
    git(root / "worktree", "commit", "--allow-empty", "-m", "later unrelated checkout")
    checkpoint = mark("final.performance", candidate, selected=accepted)
    assert checkpoint["strict_precision"]["implementation"] == accepted
