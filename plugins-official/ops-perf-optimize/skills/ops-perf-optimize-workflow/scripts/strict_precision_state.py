#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Strict precision state transitions and immutable capture registration."""

import re
from pathlib import Path

import search_policy

ROUND_TRIAL = rf"{search_policy.ROUND}\.impl\.([^.]+)"
ROUND_COMPLETE = rf"{search_policy.ROUND}\.complete"


def _strict_settings(manifest):
    from prepare_case_sets import _strict_precision_settings

    return _strict_precision_settings(manifest["configuration"])


def _check_strict_settings(state, manifest):
    saved = state.get("strict_precision", {"strict_precision_mode": False})
    current = _strict_settings(manifest)
    if saved != current:
        raise ValueError("strict precision settings changed; start a new run")
    return current["strict_precision_mode"]


def _checked_strict_artifacts(identities):
    from workflow_state import artifact_identity

    for item in identities:
        if artifact_identity(item["path"]) != item:
            raise ValueError(f"strict precision artifact changed: {item['path']}")


def checked_strict_baseline(state: dict, manifest_path: Path) -> Path:
    """Return the immutable baseline capture after checking its saved closure."""
    path = manifest_path.parent / "baseline" / "strict-baseline.json"
    frozen = state.get("strict_baseline")
    if (
        state.get("stages", {}).get("phase.baseline", {}).get("status") != "complete"
        or not frozen
        or frozen["capture"] != str(path)
    ):
        raise ValueError(
            "strict precision requires a completed original baseline capture"
        )
    _checked_strict_artifacts(frozen["artifacts"])
    return path


def _strict_git_commit(repo, revision):
    from git_tree import GitError, rev_resolve

    try:
        return rev_resolve(repo, revision)
    except GitError as error:
        raise ValueError(
            f"strict precision cannot resolve {revision} in {repo}"
        ) from error


def _strict_stage_identity(stage, paths, manifest, manifest_path):
    from git_tree import GitError, is_git_repo, rev_resolve, run_git
    from workflow_state import file_sha, read_json

    run = manifest_path.parent
    original = Path(manifest["inputs"]["code"]["path"])
    worktree = run / "worktree"
    if stage.startswith(("phase.integration", "integration.performance.")):
        return _strict_git_commit(original, "HEAD"), str(original)
    scheme = re.fullmatch(ROUND_TRIAL, stage)
    if scheme:
        for raw in paths:
            path = Path(raw)
            if path.suffix != ".json" or not path.is_file():
                continue
            gate = read_json(path)
            if not isinstance(gate, dict) or "conformance_failures" not in gate:
                continue
            if gate.get("scheme_id") != scheme[1] or gate.get("decision") != "pass":
                raise ValueError(
                    "strict precision conformance differs from implementation stage"
                )
            from validate_implementation_conformance import verify_gate

            identity = verify_gate(path)["evidence_identity"]
            if identity["manifest"] != {
                "path": str(manifest_path),
                "sha256": file_sha(manifest_path),
            }:
                raise ValueError("strict precision conformance belongs to another run")
            commit = identity["candidate"].get("commit")
            if commit:
                repo = worktree if is_git_repo(worktree) else original
                root = identity.get("git", {}).get("candidate_root")
                return _strict_git_commit(repo, commit), root
        return _strict_git_commit(worktree, "HEAD"), str(worktree)
    tag = f"perf-opt/{run.name}/final"
    if is_git_repo(worktree):
        branch = run_git(worktree, "branch", "--show-current").strip()
        if branch.startswith("perf-opt/") and branch.endswith("/work"):
            tag = branch.removesuffix("/work") + "/final"
    try:
        return rev_resolve(original, f"refs/tags/{tag}"), str(worktree)
    except GitError:
        return _strict_git_commit(worktree, "HEAD"), str(worktree)


def _strict_reused_gate(state, stage, commit, scope, soc, candidates):
    saved = state.get("stages", {}).get(stage, {})
    result = saved.get("strict_precision")
    if saved.get("status") != "complete" or not result:
        return None
    if (result["implementation"], result["scope"]) != (commit, scope):
        return None
    checked = next((item for item in result["checks"] if item["soc"] == soc), None)
    if checked is None or (candidates and Path(checked["capture"]) not in candidates):
        return None
    _checked_strict_artifacts(checked["artifacts"])
    return checked


def _strict_candidates(paths):
    return list(
        dict.fromkeys(
            Path(path).resolve()
            for path in paths
            if Path(path).name == "strict-candidate.json"
        )
    )


def _slot_summary(row):
    fields = (
        "soc",
        "inventory",
        "case_id",
        "slot",
        "dtype",
        "standard",
        "applicable",
        "passed",
    )
    return {key: row[key] for key in fields if key in row}


def _strict_candidate_check(manifest_path, baseline, candidates, scope, soc, commit):
    from strict_precision_gate import evaluate
    from workflow_state import artifact_identity

    if not candidates:
        raise ValueError("strict precision requires a registered strict-candidate.json")
    failures = []
    for candidate in candidates:
        try:
            report, paths = evaluate(manifest_path, baseline, candidate, scope, soc)
        except (OSError, KeyError, TypeError, ValueError) as error:
            failures.append(str(error))
            continue
        if report["implementation"] != commit:
            failures.append("capture belongs to a different candidate commit")
            continue
        if report.get("passed") is not True:
            failures.extend(
                f"{row.get('soc')}/{row.get('case_id')} slot {row.get('slot')}: "
                f"{row.get('reason', 'cross_check failed')}"
                for row in report["results"]
                if row.get("passed") is False
            )
            continue
        return {
            "soc": soc,
            "capture": str(candidate),
            "results": [_slot_summary(row) for row in report["results"]],
            "artifacts": [artifact_identity(path) for path in paths],
        }
    raise ValueError("strict precision failed: " + "; ".join(failures[:8]))


def _strict_mark_gate(args, state, manifest, manifest_path, user_artifacts):
    from workflow_state import artifact_identity

    if not _check_strict_settings(state, manifest):
        return None
    if artifact_identity(manifest_path) != state["manifest"]:
        raise ValueError(
            "strict precision manifest changed; synchronize inputs before continuing"
        )
    stage = args.stage
    is_round = re.fullmatch(ROUND_TRIAL, stage)
    integration = stage.startswith("integration.performance.")
    gated = (
        is_round
        or integration
        or stage
        in {
            "phase.baseline",
            "final.performance",
            "phase.implementation",
            "phase.integration",
        }
    )
    if not gated:
        if args.status == "skipped" and re.fullmatch(ROUND_COMPLETE, stage):
            raise ValueError("strict precision round selection cannot be skipped")
        return None
    if args.status == "skipped" and not is_round:
        raise ValueError("strict precision acceptance cannot be skipped")
    if args.status != "complete":
        return None
    if stage == "phase.baseline":
        _register_baseline(args, state, manifest_path, user_artifacts)
        return None

    scope = "round" if is_round else "final"
    return _check_candidate_stage(
        args, state, manifest, manifest_path, user_artifacts, scope
    )


def _register_baseline(args, state, manifest_path, user_artifacts):
    from workflow_state import artifact_identity

    from strict_precision_gate import baseline_dependencies

    capture = manifest_path.parent / "baseline" / "strict-baseline.json"
    if capture not in [Path(path).resolve() for path in user_artifacts]:
        raise ValueError(f"strict precision requires registering {capture}")
    paths = baseline_dependencies(manifest_path, capture)
    snapshot = {
        "capture": str(capture),
        "artifacts": [artifact_identity(path) for path in sorted(set(paths))],
    }
    if state.get("strict_baseline", snapshot) != snapshot:
        raise ValueError(
            "strict precision cannot replace the original baseline capture"
        )
    state["strict_baseline"] = snapshot
    args.artifact = list(dict.fromkeys([*(args.artifact or []), *paths]))


def _check_candidate_stage(args, state, manifest, manifest_path, user_artifacts, scope):
    stage = args.stage
    baseline = checked_strict_baseline(state, manifest_path)
    commit, root = _strict_stage_identity(
        stage, args.artifact or [], manifest, manifest_path
    )
    selected = getattr(args, "selected_candidate", None)
    if (
        selected
        and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", selected)
        and selected != commit
    ):
        raise ValueError("strict precision evidence differs from the selected commit")
    targets = manifest["configuration"]["target_socs"]
    if stage.startswith("integration.performance."):
        soc = stage.removeprefix("integration.performance.")
        if soc not in targets:
            raise ValueError(f"strict precision unknown target SoC: {soc}")
        socs = [soc]
    else:
        socs = targets if stage == "phase.integration" else [None]
    candidates = _strict_candidates(user_artifacts)
    checks = []
    for soc in socs:
        reuse = {
            "phase.implementation": "final.performance",
            "phase.integration": f"integration.performance.{soc}",
        }.get(stage)
        checked = None
        if reuse:
            checked = _strict_reused_gate(state, reuse, commit, scope, soc, candidates)
        if checked is None:
            checked = _strict_candidate_check(
                manifest_path, baseline, candidates, scope, soc, commit
            )
        checks.append(checked)
    paths = [item["path"] for check in checks for item in check["artifacts"]]
    args.artifact = list(dict.fromkeys([*(args.artifact or []), *paths]))
    return {
        "implementation": commit,
        "candidate_root": root,
        "scope": scope,
        "checks": checks,
    }


def _promoted_choice(state, round_name, record):
    from workflow_state import read_json

    selected = record["performance"]["selected_candidate"]
    expected_commit = None
    if "search_policy" in state:
        event = next(
            item
            for item in reversed(state["events"])
            if item["kind"] == "search_result" and item["round"] == round_name
        )
        if event["promoted"] is None:
            return None
        expected_commit = event["promoted"].get("commit")
        selected = event["result"]["scheme_id"]
        if not expected_commit:
            raise ValueError("strict precision promotion requires a git commit")
    else:
        # Legacy requests have no search ledger. Retention must use an
        # unchanged comparison, and all other selections need an accepted gate.
        summary = read_json(Path(record["performance"]["round_summary"]))
        if (
            selected == "baseline"
            and summary["baseline_path"] == summary["candidate_path"]
        ):
            return None

    return selected, expected_commit


def _strict_round_selection(state, stage, record, manifest_path):
    if not re.fullmatch(ROUND_COMPLETE, stage):
        return
    checked_strict_baseline(state, manifest_path)
    round_name = stage.removesuffix(".complete")
    choice = _promoted_choice(state, round_name, record)
    if choice is None:
        return
    selected, expected_commit = choice
    for name, trial in state["stages"].items():
        if not name.startswith(round_name + ".impl.") or trial["status"] != "complete":
            continue
        result = trial.get("strict_precision")
        if not result or result["scope"] != "round":
            continue
        scheme = name.rsplit(".", 1)[1]
        commit = result["implementation"]
        if expected_commit is not None and commit != expected_commit:
            continue
        aliases = {scheme, commit}
        root = result.get("candidate_root")
        if root:
            aliases.add(str(Path(root).resolve()))
        if selected.startswith("/"):
            selected = str(Path(selected).resolve())
        if selected not in aliases:
            continue
        if expected_commit is None:
            worktree = manifest_path.parent / "worktree"
            if _strict_git_commit(worktree, "HEAD") != commit:
                continue
        _checked_strict_artifacts(trial["artifacts"])
        registered = {item["path"]: item for item in record["artifacts"]}
        for check in result["checks"]:
            registered.update((item["path"], item) for item in check["artifacts"])
        record["artifacts"] = list(registered.values())
        record["strict_precision"] = result
        return
    raise ValueError(
        "strict precision selection requires the accepted candidate's evidence"
    )


def _check_strict_finish(state, manifest, manifest_path):
    if _check_strict_settings(state, manifest):
        checked_strict_baseline(state, manifest_path)
        for stage in ("phase.implementation", "phase.integration"):
            saved = state.get("stages", {}).get(stage, {})
            result = saved.get("strict_precision")
            if saved.get("status") != "complete" or not result:
                raise ValueError(f"strict precision evidence is missing for {stage}")
            for check in result["checks"]:
                _checked_strict_artifacts(check["artifacts"])
        current, _ = _strict_stage_identity(
            "phase.integration", [], manifest, manifest_path
        )
        if (
            state["stages"]["phase.integration"]["strict_precision"]["implementation"]
            != current
        ):
            raise ValueError("strict precision integration commit changed")
