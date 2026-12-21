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

"""Eventized workflow state and live-report renderer for ops-perf-optimize."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from cli_output import emit, run_cli
from git_tree import pin_workspace_refs
import workflow_report
from workflow_state_cli import (
    PHASES,
    build_parser,
    prepare_performance,
    progress_payload,
    validate_mark_args,
)
from summarize_performance_effects import (
    compatible_measurement,
    effective_standard,
    evaluate,
    measurement_settings,
    merge_settings,
    uses_original_baseline,
    score,
    summary_dependency_paths,
)
from validate_execution_identity import dependency_paths, validate_execution_identity
import search_policy
import case_ledger
from strict_precision_state import (
    _check_strict_finish,
    _check_strict_settings,
    _strict_mark_gate,
    _strict_round_selection,
    _strict_settings,
)


SCHEMA_VERSION = 5
TUNING_MODES = ("standard", "generalization")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


_SHA_CACHE: dict[tuple[str, int, int], str] = {}


def file_sha(path: Path) -> str:
    """SHA256 with a stat-keyed per-process memo.

    Stage commands re-verify large dependency closures (schedule reports,
    DSL compile evidence, phase artifacts) and hash the same files many
    times in one invocation; the stat signature keeps the cache coherent
    within the command while removing repeated full reads.
    """
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    cached = _SHA_CACHE.get(key)
    if cached is not None:
        return cached
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    value = digest.hexdigest()
    _SHA_CACHE[key] = value
    return value


def tree_sha(path: Path) -> str:
    digest = hashlib.sha256()
    for item in sorted(
        candidate for candidate in path.rglob("*") if candidate.is_file()
    ):
        digest.update(item.relative_to(path).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_sha(item).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def artifact_identity(raw_path: str | Path) -> dict[str, Any]:
    path = Path(raw_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"artifact does not exist: {path}")
    return {
        "path": str(path),
        "kind": "directory" if path.is_dir() else "file",
        "sha256": tree_sha(path) if path.is_dir() else file_sha(path),
    }


def atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_text(
        path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    )


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def read_manifest(path: Path) -> dict[str, Any]:
    payload = read_json(path)
    if (
        "configuration" not in payload
        or "collections" not in payload
        or "inputs" not in payload
    ):
        raise ValueError(f"invalid run manifest: {path}")
    from workflow_backend import validate_backend

    validate_backend(payload["configuration"], validate_live=False)
    from prepare_case_sets import validate_experience_policy

    validate_experience_policy(payload["configuration"])
    precision_policy = payload["configuration"].get("precision_diagnosis_policy")
    if precision_policy != "persistent":
        raise ValueError(f"invalid precision diagnosis policy: {precision_policy}")
    _strict_settings(payload)
    effective_standard(payload["configuration"])
    from validate_schedule_contract import policy_enabled

    policy_enabled(payload)
    search_policy.enabled(payload)
    tuning_mode = payload["configuration"].get("tuning_mode", "standard")
    if tuning_mode not in TUNING_MODES:
        raise ValueError(f"invalid tuning mode: {tuning_mode}")
    target_socs = payload["configuration"].get("target_socs")
    if not isinstance(target_socs, list) or not target_socs:
        raise ValueError("run manifest requires non-empty target_socs")
    if tuning_mode == "generalization":
        if payload["configuration"].get("functional_mode") != "reuse_performance":
            raise ValueError(
                "generalization mode fixes functional mode to reuse_performance"
            )
        generalization = payload["configuration"].get("generalization")
        if not isinstance(generalization, dict):
            raise ValueError("generalization configuration is missing")
        competitor = generalization.get("competitor", {})
        if competitor.get("source") != "file":
            raise ValueError("invalid generalization competitor source")
    return payload


@contextmanager
def state_lock(state_path: Path) -> Iterator[None]:
    lock_path = state_path.with_suffix(state_path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def append_event(state: dict[str, Any], kind: str, **payload: Any) -> None:
    state.setdefault("events", []).append({"at": utc_now(), "kind": kind, **payload})


def stage_first_event_time(state: dict[str, Any], stage: str) -> str | None:
    for event in state.get("events", []):
        if (
            event.get("kind") == "stage"
            and event.get("stage") == stage
            and event.get("at")
        ):
            return event["at"]
    return None


def resolve_stage_started_at(
    state: dict[str, Any], stage: str, record: dict[str, Any]
) -> str | None:
    return record.get("started_at") or stage_first_event_time(state, stage)


def performance_checkpoint(stage: str) -> bool:
    return (
        stage == "final.performance"
        or stage.startswith("integration.performance.")
        or bool(
            re.fullmatch(
                r"(?:gen\.)?round[1-9]\d*\.complete|gen\.outer[1-9]\d*\.exit", stage
            )
        )
    )


def recorded_performance(
    record: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Only display evidence that still matches the completed checkpoint."""
    artifacts = {item["path"]: item for item in record.get("artifacts", [])}
    summaries = []
    for key in ("round_summary", "cumulative_summary"):
        path = record["performance"][key]
        if summaries and path == record["performance"]["round_summary"]:
            return summaries[0], summaries[0]
        if artifact_identity(path) != artifacts.get(path):
            raise ValueError(f"performance artifact changed or not registered: {path}")
        summary = read_json(Path(path))
        for source in [
            summary["baseline_path"],
            summary["candidate_path"],
        ] + summary_dependency_paths(summary):
            if artifact_identity(source) != artifacts.get(source):
                raise ValueError(
                    f"performance source changed or not registered: {source}"
                )
        summaries.append(summary)
    return summaries[0], summaries[1]


def _completed_in_order(state: dict[str, Any]) -> list[tuple[str, dict]]:
    records = [
        (name, record)
        for name, record in state.get("stages", {}).items()
        if record.get("completed_at")
    ]
    completion_order = {
        event.get("stage"): index
        for index, event in enumerate(state.get("events", []))
        if event.get("kind") == "stage" and event.get("status") == "complete"
    }
    records.sort(
        key=lambda item: (
            item[1].get("completed_at", item[1].get("updated_at", "")),
            completion_order.get(item[0], -1),
        )
    )
    return records


def _completed_checkpoints(state: dict[str, Any]) -> list[tuple[str, dict]]:
    return [
        (name, record)
        for name, record in _completed_in_order(state)
        if performance_checkpoint(name) or record.get("performance")
    ]


def _expected_target_keys(
    manifest: dict[str, Any], target_socs: list[str]
) -> set[tuple[str, str]] | None:
    collection = manifest.get("collections", {}).get(
        "performance_full"
    ) or manifest.get("collections", {}).get("generalization_full")
    if not collection:
        return None
    from prepare_case_sets import case_ids_from_collection

    return {
        (case_id, soc)
        for case_id in case_ids_from_collection(collection)
        for soc in target_socs
    }


def _ledger_inputs(state: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    inputs: dict[str, Any] = {
        "single_soc": len(manifest["configuration"].get("target_socs", [])) == 1,
        "checkpoints": [],
    }
    baseline = state.get("stages", {}).get("phase.baseline", {})
    artifacts = (
        [
            item
            for item in baseline.get("artifacts", [])
            if Path(item["path"]).name == "performance-targets.json"
        ]
        if baseline.get("status") == "complete"
        else []
    )
    if len(artifacts) != 1:
        inputs["targets_error"] = (
            "exactly one performance-targets.json must be registered by the "
            "completed phase.baseline stage"
        )
        return inputs
    artifact = artifacts[0]
    try:
        if artifact_identity(artifact["path"])["sha256"] != artifact["sha256"]:
            raise ValueError(
                "registered performance-targets.json changed; verify before relying on the ledger"
            )
        payload = read_json(Path(artifact["path"]))
        if not isinstance(payload, dict):
            raise ValueError("performance-targets.json must be an object")
        declared_socs = payload.get("target_socs")
        target_socs = manifest["configuration"].get("target_socs", [])
        if declared_socs is not None and declared_socs != target_socs:
            raise ValueError("performance target SoCs differ from the frozen manifest")
        expected_keys = _expected_target_keys(manifest, target_socs)
        if expected_keys is not None:
            inputs["expected_target_keys"] = expected_keys
        case_ledger.targets_map(payload, expected_keys)
    except (OSError, KeyError, TypeError, ValueError) as error:
        inputs["targets_error"] = str(error)
        return inputs
    code = manifest.get("inputs", {}).get("code") or {}
    inputs["baseline_identity"] = (code.get("git") or {}).get(
        "head_commit"
    ) or code.get("sha256")
    inputs["targets"] = payload
    inputs["targets_identity"] = artifact
    return inputs


def _ledger_checkpoints(
    state: dict[str, Any], standard=None
) -> tuple[list[dict], dict[str, str]]:
    result: list[dict] = []
    errors: dict[str, str] = {}
    for name, record in _completed_checkpoints(state):
        perf = record.get("performance")
        if record.get("status") != "complete" or not perf:
            continue
        if perf.get("retained_previous") or perf.get("screened"):
            continue
        try:
            _, cumulative = recorded_performance(record)
            if standard and not compatible_measurement(cumulative, standard):
                continue
        except (OSError, KeyError, ValueError) as error:
            errors[name] = str(error)
            continue
        result.append(
            {
                "name": name,
                "soc": case_ledger.soc_from_stage(name),
                "selected_candidate": (
                    (record["performance"].get("candidate_source") or {}).get("commit")
                    or record["performance"]["selected_candidate"]
                ),
                "cumulative": {
                    case["case_id"]: case["candidate_total_us"]
                    for case in cumulative["cases"]
                },
            }
        )
    return result, errors


def _stale_verdict_reference(reference: dict[str, Any]) -> bool:
    try:
        return artifact_identity(reference["path"])["sha256"] != reference["sha256"]
    except (OSError, KeyError, TypeError, ValueError):
        return True


def _stale_converged_verdicts(state: dict[str, Any]) -> list[str]:
    """Converged claims whose verdict/evidence files changed after registration."""
    stale: list[str] = []
    for case_id, entry in (
        (state.get("case_convergence") or {}).get("cases", {}).items()
    ):
        verdict = entry.get("verdict") or {}
        if entry.get("status") != "converged" or not verdict.get("path"):
            continue
        references = [verdict] + list(verdict.get("evidence") or [])
        for reference in references:
            if _stale_verdict_reference(reference):
                stale.append(case_id)
                break
    return stale


def _recompute_case_ledger(
    state: dict[str, Any], manifest: dict[str, Any]
) -> dict[str, Any]:
    inputs = _ledger_inputs(state, manifest)
    checkpoints, errors = _ledger_checkpoints(
        state, effective_standard(manifest["configuration"], state)
    )
    inputs["checkpoints"] = checkpoints
    inputs["invalid_verdicts"] = _stale_converged_verdicts(state)
    ledger = case_ledger.recompute(state.get("case_convergence"), inputs, utc_now())
    if errors:
        ledger["evidence_errors"] = errors
    state["case_convergence"] = ledger
    return ledger


def command_case_ledger(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        manifest = read_manifest(Path(state["manifest"]["path"]))
        ledger = _recompute_case_ledger(state, manifest)
        commit(state_path, state)
    emit(
        json.dumps(
            {"status": "recomputed", **case_ledger.inspect_view(ledger)},
            ensure_ascii=False,
        )
    )
    return 0


def _verdict_issues(
    payload: dict[str, Any], ledger: dict[str, Any], case_id: str
) -> list[str]:
    """Pure schema checks plus on-disk evidence SHA verification."""
    issues = case_ledger.verdict_issues(
        payload, case_id, ledger.get("reference_candidate")
    )
    if ledger.get("evidence_errors"):
        issues.append(
            "performance evidence is invalid: "
            + json.dumps(ledger["evidence_errors"], ensure_ascii=False)
        )
    for item in payload.get("evidence") or []:
        if not isinstance(item, dict):
            continue  # shape problems are already reported by verdict_issues
        try:
            identity = artifact_identity(item["path"])
        except (OSError, KeyError, TypeError, ValueError) as error:
            issues.append(f"verdict evidence unreadable: {error}")
            continue
        if identity["sha256"] != item["sha256"]:
            issues.append(f"verdict evidence SHA mismatch: {item['path']}")
    return issues


def _record_waived_case(entry: dict[str, Any], args: argparse.Namespace) -> str:
    if not args.reason:
        raise ValueError("--status waived requires --reason")
    entry["status"] = "waived"
    entry["waiver"] = {"reason": args.reason, "at": utc_now()}
    entry.pop("verdict", None)
    return args.reason


def _record_converged_case(
    entry: dict[str, Any], args: argparse.Namespace, ledger: dict[str, Any]
) -> str:
    if not args.verdict:
        raise ValueError("--status converged requires --verdict")
    try:
        payload = read_json(Path(args.verdict))
    except (OSError, ValueError) as error:
        raise ValueError(f"unreadable verdict: {error}") from error
    issues = _verdict_issues(payload, ledger, args.case_id)
    if issues:
        raise ValueError("case-verdict rejected: " + "; ".join(issues))
    entry["status"] = "converged"
    entry["verdict"] = {
        "path": str(Path(args.verdict).resolve()),
        "sha256": artifact_identity(args.verdict)["sha256"],
        "verdict": payload["verdict"],
        "reference_identity": payload["reference_identity"],
        "evidence": payload["evidence"],
    }
    return f"{payload['verdict']} @ {payload['reference_identity']}"


def command_case_converge(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        manifest = read_manifest(Path(state["manifest"]["path"]))
        ledger = _recompute_case_ledger(state, manifest)
        entry = ledger["cases"].get(args.case_id)
        if entry is None:
            raise ValueError(
                f"unknown case {args.case_id!r}: not part of the frozen target set"
            )
        if entry["status"] == "optimized":
            raise ValueError(
                f"case {args.case_id} already meets its frozen target; "
                "no convergence claim is needed"
            )
        if args.status == "waived":
            message = _record_waived_case(entry, args)
        else:
            message = _record_converged_case(entry, args, ledger)
        entry.pop("stale_verdict", None)
        entry["updated_at"] = utc_now()
        append_event(
            state,
            "case_converged",
            case_id=args.case_id,
            status=args.status,
            message=message,
        )
        commit(state_path, state)
    emit(
        json.dumps(
            {"status": "recorded", "case_id": args.case_id, "case_status": args.status},
            ensure_ascii=False,
        )
    )
    return 0


def command_remaining_work(args: argparse.Namespace) -> int:
    """Read-only focused follow-up proposal (the "fresh window" made official)."""
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        manifest = read_manifest(Path(state["manifest"]["path"]))
        if artifact_identity(Path(state["manifest"]["path"])) != state["manifest"]:
            raise ValueError("run manifest changed; cannot generate remaining-work")
        if "search_policy" in state:
            search_errors = search_policy.verify(state)
            if search_errors:
                raise ValueError(
                    "cannot generate remaining-work with invalid search evidence: "
                    + json.dumps(search_errors, ensure_ascii=False)
                )
        state_identity = artifact_identity(state_path)
        ledger = _recompute_case_ledger(state, manifest)
        envelope = case_ledger.remaining_work_envelope(
            state,
            ledger,
            utc_now(),
            state_identity=state_identity,
            manifest=manifest,
        )
        if args.out:
            atomic_json(args.out.resolve(), envelope)
    payload = dict(envelope)
    if args.out:
        payload["out"] = str(args.out.resolve())
    emit(json.dumps(payload, ensure_ascii=False))
    return 0


def _recorded_value(record: dict) -> tuple[object, str | None]:
    if record.get("status") != "complete":
        return None, f"保存点状态为 {record.get('status')}"
    if not record.get("performance"):
        return None, record.get("outcome") or "尚未登记性能摘要；需用已有采集补齐"
    try:
        return recorded_performance(record), None
    except (OSError, KeyError, ValueError) as error:
        return None, str(error)


def _performance_availability(completed: list[tuple[str, dict]]) -> tuple[dict, dict]:
    available, errors = {}, {}
    for name, record in completed:
        value, error = _recorded_value(record)
        if error:
            errors[name] = error
        else:
            available[name] = value
    return available, errors


def performance_view(state, manifest):
    standard = effective_standard(manifest["configuration"], state)
    completed = _completed_checkpoints(state)
    available, errors = _performance_availability(completed)
    for name, (current, cumulative) in list(available.items()):
        if not compatible_measurement(cumulative, standard):
            errors[name] = "采样协议已变更，需提供符合新标准的测量"
            del available[name]
            continue
        trial = evaluate(current, standard)
        available[name] = (
            trial,
            trial if current is cumulative else evaluate(cumulative, standard),
        )
    return completed, available, errors


def performance_report(state, manifest=None):
    if manifest is None:
        manifest = (
            read_manifest(Path(state["manifest"]["path"]))
            if "manifest" in state
            else {"configuration": {}}
        )
    return workflow_report.performance_lines(
        *performance_view(state, manifest),
        standard=effective_standard(manifest["configuration"], state),
    )


def report_text(state: dict[str, Any]) -> str:
    manifest_path = Path(state["manifest"]["path"])
    manifest = (
        read_manifest(manifest_path)
        if manifest_path.exists()
        else {"inputs": {}, "collections": {}, "configuration": {}}
    )
    return workflow_report.render(state, manifest, performance_report(state, manifest))


def commit(state_path: Path, state: dict[str, Any]) -> None:
    state["updated_at"] = utc_now()
    report = report_text(state)
    atomic_json(state_path, state)
    atomic_text(state_path.parent / "性能调优报告.md", report)


def _resume_payload(
    state: dict, state_path: Path, manifest_path: Path, manifest_id: dict
) -> tuple[dict, int]:
    manifest_entry = state.get("manifest", {})
    if (
        manifest_entry.get("path") != str(manifest_path)
        or manifest_entry.get("sha256") != manifest_id["sha256"]
    ):
        return {"status": "stale_inputs", "reason": "run_manifest_changed"}, 3
    if state.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported workflow state; start a new run")
    invalid = [
        name
        for name, record in state.get("stages", {}).items()
        if record.get("status") == "invalid"
    ]
    status = "resume_with_invalid_checkpoints" if invalid else "resume"
    return {"status": status, "invalid_stages": invalid, "state": str(state_path)}, (
        4 if invalid else 0
    )


def _new_state(manifest: dict, manifest_id: dict) -> dict:
    policy_keys = (
        "performance_standard",
        "schedule_policy",
        "search_policy",
        "code_review_skill",
        "experience_policy",
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": utc_now(),
        "updated_at": utc_now(),
        "manifest": manifest_id,
        "backend": manifest["configuration"].get("backend", "ascendc"),
        "dsl": manifest["configuration"].get("dsl"),
        **{
            key: manifest["configuration"][key]
            for key in policy_keys
            if key in manifest["configuration"]
        },
        "tuning_mode": manifest["configuration"].get("tuning_mode", "standard"),
        "reference_perf": manifest["configuration"].get("reference_perf"),
        "current_stage": None,
        "stages": {},
        "structural_directions": [],
        "events": [],
        "strict_precision": _strict_settings(manifest),
        "precision": {
            "policy": manifest["configuration"]["precision_diagnosis_policy"],
            "known_baseline_failures": [],
            "new_or_worsened_failures": [],
            "excluded_hypotheses": [],
            "current_hypothesis": None,
            "next_action": None,
        },
        "operator": {"awaiting": False, "safe_restore_point": "inputs_frozen"},
        "safe_restore_point": "inputs_frozen",
    }


def command_start(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    manifest_path = args.manifest.resolve()
    manifest = read_manifest(manifest_path)
    manifest_id = artifact_identity(manifest_path)
    with state_lock(state_path):
        if state_path.exists():
            state = read_json(state_path)
            validate_frozen_settings(state, manifest)
            payload, code = _resume_payload(
                state, state_path, manifest_path, manifest_id
            )
            emit(json.dumps(payload, ensure_ascii=False))
            return code
        state = _new_state(manifest, manifest_id)
        append_event(state, "start", message="输入与配置已冻结")
        commit(state_path, state)
    emit(
        json.dumps(
            {
                "status": "new",
                "state": str(state_path),
                "report": str(state_path.parent / "性能调优报告.md"),
            },
            ensure_ascii=False,
        )
    )
    return 0


def validate_frozen_settings(state, manifest):
    if state.get("performance_standard") != manifest["configuration"].get(
        "performance_standard"
    ):
        raise ValueError("frozen performance standard changed; use decision")
    if state.get("experience_policy") != manifest["configuration"].get(
        "experience_policy"
    ):
        raise ValueError("knowledge reflux choice changed; start a new run")
    _check_strict_settings(state, manifest)
    if state.get("code_review_skill") != manifest["configuration"].get(
        "code_review_skill"
    ):
        raise ValueError("code review skill changed; start a new run")
    if state.get("search_policy") != manifest["configuration"].get("search_policy"):
        raise ValueError("search policy changed; start a new run")
    if state.get("schedule_policy") != manifest["configuration"].get("schedule_policy"):
        raise ValueError("schedule policy changed; start a new run")
    if state.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported workflow state; start a new run")


def command_sync_manifest(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        manifest_path = Path(state["manifest"]["path"])
        manifest = read_manifest(manifest_path)
        validate_frozen_settings(state, manifest)
        fresh_manifest = artifact_identity(manifest_path)
        if state.get("strict_baseline") and fresh_manifest != state["manifest"]:
            raise ValueError(
                "strict precision manifest changed after original baseline capture"
            )
        state["manifest"] = fresh_manifest
        if state.get("backend", "ascendc") != manifest["configuration"].get(
            "backend", "ascendc"
        ) or state.get("dsl") != manifest["configuration"].get("dsl"):
            raise ValueError(
                "backend/DSL configuration changed; start a new run instead of switching language"
            )
        state["tuning_mode"] = manifest["configuration"].get("tuning_mode", "standard")
        state["reference_perf"] = manifest["configuration"].get(
            "reference_perf", state.get("reference_perf")
        )
        state["precision"]["policy"] = manifest["configuration"][
            "precision_diagnosis_policy"
        ]
        append_event(
            state, "manifest", message=args.message or "run manifest synchronized"
        )
        commit(state_path, state)
    emit(json.dumps({"status": "manifest_synchronized"}, ensure_ascii=False))
    return 0


def schedule_stage_kind(stage, *, search=False, paths=()):
    # Search consumes the accepted implementation gate at selection. A failed
    # trial or an analysis without a candidate cannot supply a passing gate.
    if search and re.fullmatch(rf"{search_policy.ROUND}\.complete", stage):
        return None
    if (
        search
        and re.fullmatch(rf"{search_policy.ROUND}\.analysis", stage)
        and not search_policy.contracts(paths)
    ):
        return None
    if stage == "phase.integration":
        return "integration"
    if stage == "phase.analysis" or re.fullmatch(
        r"(?:gen\.)?round[1-9]\d*\.analysis", stage
    ):
        return "model"
    if stage == "phase.implementation" or re.fullmatch(
        r"(?:gen\.)?round[1-9]\d*\.(?:impl\.[^.]+|complete)", stage
    ):
        return "runtime"
    return None


def _check_model_schedule(value, manifest_path, extra):
    """Verify an analysis schedule report and append its bound artifacts."""
    from validate_implementation_conformance import (
        required_feature_ids,
        validate_manifest_scope,
    )
    from validate_schedule_contract import ref, require, verify_ref, verify_report

    required_feature_ids(value)
    validate_manifest_scope(value, read_manifest(manifest_path))
    schedule = value.get("schedule", {})
    deps = {}
    contract = verify_ref(schedule.get("contract"), deps)
    gate = verify_ref(schedule.get("check"), deps)
    checked = verify_report(gate, manifest_path, "model")
    require(
        checked["contract"] == ref(contract)
        and checked["scheme_id"] == value["scheme_id"],
        "analysis schedule scheme mismatch",
    )
    extra.extend([str(contract), str(gate), *checked["dependencies"]])


def _check_implementation_schedule(
    value, level, manifest_path, selected_candidate, extra, path
):
    """Re-run implementation conformance and append its bound artifacts."""
    from validate_implementation_conformance import verify_gate
    from validate_schedule_contract import ref, require

    identity = value["evidence_identity"]
    require(
        value.get("decision") == "pass" and value.get("schedule"),
        "implementation requires schedule conformance gate",
    )
    require(
        identity["manifest"] == ref(manifest_path),
        "conformance manifest identity mismatch",
    )
    if selected_candidate is not None:
        candidate_ref = identity["candidate"]
        candidate_path = candidate_ref.get("path")
        if candidate_path is None and "git" in identity:
            # git 模式：candidate 身份为 {commit, tree}，物理路径在 git.candidate_root
            candidate_path = identity["git"].get("candidate_root")
        require(
            str(selected_candidate) == value.get("scheme_id")
            or (
                candidate_path is not None
                and Path(candidate_path).resolve() == Path(selected_candidate).resolve()
            ),
            "selected candidate differs from schedule conformance",
        )
    try:
        # The conformance gate already recomputes the runtime schedule.
        checked = verify_gate(path)["schedule"]["report"]
    except (OSError, KeyError, ValueError, TypeError, RuntimeError) as error:
        raise ValueError(
            f"implementation conformance is stale/invalid: {error}"
        ) from error
    if level == "integration":
        require(
            checked.get("integration"),
            "integration requires actual integrated source/build/load schedule evidence",
        )
    extra.extend(checked["dependencies"])
    extra.extend(value["schedule"][name]["path"] for name in ("model", "runtime"))
    # Source trees are re-snapshotted by conformance on recovery. Register
    # evidence files individually so unrelated logs do not invalidate it.
    extra.extend(
        identity[key]["path"] for key in ("contract", "result", "isolation_scope")
    )
    extra.extend(identity.get("feature_evidence", {}))


def check_schedule_artifacts(level, paths, manifest_path, selected_candidate=None):
    """Recompute saved gates; filenames or a declared pass are insufficient."""
    from validate_schedule_contract import policy_enabled

    if not policy_enabled(read_manifest(manifest_path)):
        return paths
    extra, found = [], 0
    for raw in paths:
        path = Path(raw).resolve()
        if path.suffix != ".json" or not path.is_file():
            continue
        value = read_json(path)
        if not isinstance(value, dict):
            continue
        if (
            level == "model"
            and value.get("schema_version") == 3
            and "implementation_mode" in value
        ):
            _check_model_schedule(value, manifest_path, extra)
            found += 1
        elif (
            level in ("runtime", "integration")
            and "evidence_identity" in value
            and "conformance_failures" in value
        ):
            _check_implementation_schedule(
                value, level, manifest_path, selected_candidate, extra, path
            )
            found += 1
    if not found:
        raise ValueError(
            f"schedule policy requires {level} bound contract/conformance artifacts"
        )
    return list(dict.fromkeys(paths + extra))


def check_schedule_handoff(stage, state, manifest_path):
    from validate_schedule_contract import policy_enabled

    if not policy_enabled(read_manifest(manifest_path)):
        return
    match = re.fullmatch(r"((?:gen\.)?round[1-9]\d*)\.impl\.([^.]+)", stage)
    predecessor = match[1] + ".analysis" if match else "phase.analysis"
    record = state.get("stages", {}).get(predecessor, {})
    if record.get("status") != "complete":
        raise ValueError(f"schedule analysis handoff incomplete: {predecessor}")
    paths = [a["path"] for a in record.get("artifacts", [])]
    for artifact in record.get("artifacts", []):
        if artifact_identity(artifact["path"]) != artifact:
            raise ValueError("schedule analysis artifact changed; re-analyze")
    check_schedule_artifacts("model", paths, manifest_path)
    if match:
        values = [read_json(Path(p)) for p in paths if Path(p).suffix == ".json"]
        schemes = {v.get("scheme_id") for v in values if isinstance(v, dict)}
        if match[2] not in schemes:
            raise ValueError("implementation scheme absent from this round's analysis")


def check_runtime_handoff(stage, paths, state):
    """The implemented scheme contract must be the one accepted at analysis."""
    from validate_schedule_contract import require

    match = re.match(r"((?:gen\.)?round[1-9]\d*)\.", stage)
    allowed = (
        [match[1] + ".analysis"]
        if match
        else [
            name
            for name in state.get("stages", {})
            if schedule_stage_kind(name) == "model"
        ]
    )
    accepted = {}
    for name in allowed:
        record = state.get("stages", {}).get(name, {})
        if record.get("status") != "complete":
            continue
        for artifact in record.get("artifacts", []):
            accepted[artifact["path"]] = artifact["sha256"]
    for raw in paths:
        path = Path(raw)
        if path.suffix != ".json" or not path.is_file():
            continue
        value = read_json(path)
        if not isinstance(value, dict) or "conformance_failures" not in value:
            continue
        scheme_match = re.fullmatch(r"(?:gen\.)?round[1-9]\d*\.impl\.([^.]+)", stage)
        if scheme_match:
            require(
                value.get("scheme_id") == scheme_match[1],
                "conformance scheme differs from implementation stage",
            )
        contract = value.get("evidence_identity", {}).get("contract", {})
        require(
            accepted.get(contract.get("path")) == contract.get("sha256"),
            "implementation contract was not frozen by this round's analysis",
        )


def _baseline_artifacts(files: dict, manifest_path: Path) -> list[str]:
    from build_performance_targets import build

    preflight = read_json(files["preflight-report.json"])
    if (
        preflight.get("status") not in ("pass", "warn")
        or preflight.get("fail_count") != 0
    ):
        raise ValueError("baseline phase requires a passing preflight")
    manifest = read_manifest(manifest_path)
    if manifest["configuration"].get("backend", "ascendc") == "cannbot_dsl":
        if preflight.get("backend") != "cannbot_dsl" or not preflight.get(
            "dsl_environment"
        ):
            raise ValueError(
                "DSL baseline requires its own backend/environment preflight"
            )
        from dsl_evidence import verify_file

        _dsl_env_extra = verify_file(preflight["dsl_environment"])
    manifest = read_manifest(manifest_path)
    if (
        "performance_reference" not in manifest["configuration"]
        or "request" not in manifest
    ):
        raise ValueError("baseline requires frozen request and performance_reference")
    if preflight.get("request_sha256") != manifest["request"]["sha256"]:
        raise ValueError("preflight request identity mismatch")
    saved = read_json(files["performance-targets.json"])
    evidence = Path(saved["evidence"]["path"])
    if build(manifest_path, evidence) != saved:
        raise ValueError("target evidence or input identity changed")
    extra = [str(evidence)]
    for row in saved["cases"]:
        extra.extend(item["path"] for item in row["source_artifacts"])
    if manifest["configuration"]["performance_reference"]["kind"] != "baseline":
        return extra
    identity_path = files.get("execution-identity.json")
    if identity_path is None:
        raise ValueError("baseline reference requires execution-identity.json")
    execution_identity = validate_execution_identity(manifest_path, identity_path)
    extra.extend(dependency_paths(execution_identity))
    return extra


def _geir_artifacts(manifest, files):
    """Require fresh results for every frozen case on each of the four GEIR routes."""
    import csv
    import shlex

    from prepare_case_sets import case_ids_from_collection
    from validate_schedule_contract import require, verify_ref

    cases = manifest.get("collections", {}).get("geir_full")
    if cases is None:
        return []
    require("geir-regression.json" in files, "GEIR regression report required")
    report = read_json(files["geir-regression.json"])
    require(
        report["cases"] == cases and file_sha(Path(cases["path"])) == cases["sha256"],
        "GEIR inventory changed",
    )
    expected = case_ids_from_collection(cases)
    require(expected, "GEIR inventory is empty")
    refs = {}
    kernel = verify_ref(report["kernel"], refs)
    cache = report["cache"]
    require(
        cache["action"] in ("invalidate", "isolated"), "GEIR cache refresh required"
    )
    receipt = verify_ref(cache["receipt"], refs)
    require(kernel.stat().st_size and receipt.stat().st_size, "empty GEIR evidence")
    variants = {}
    for source, binary in (("src", "false"), ("bin", "release")):
        variants[f"{source}-static"] = {"-c=true", "-d=false", f"-b={binary}"}
        variants[f"{source}-dyn"] = {"-c=false", "-d=true", f"-b={binary}"}
    pending = {
        (soc, v) for soc in manifest["configuration"]["target_socs"] for v in variants
    }
    results = set()
    for run in report["runs"]:
        key = run["soc"], run["variant"]
        require(key in pending, "unexpected or duplicate GEIR route")
        pending.remove(key)
        command = shlex.split(run["command"])
        flags = [v for v in command if v.startswith(("-c=", "-d=", "-b="))]
        require(
            len(command) >= 2
            and Path(command[0]).name == "ttk"
            and command[1] == "geir"
            and len(flags) == 3
            and set(flags) == variants[key[1]],
            "wrong GEIR command",
        )
        loaded = verify_ref(run["loaded"], refs)
        require(loaded.stat().st_size, "empty GEIR loaded artifact")
        path = verify_ref(run["result"], refs)
        require(
            path not in results
            and path.stat().st_mtime_ns > receipt.stat().st_mtime_ns,
            "stale or reused GEIR result",
        )
        results.add(path)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        require(
            len(rows) == len(expected)
            and {row["case_id"] for row in rows} == expected
            and all(row["status"] == "PASS" for row in rows),
            "GEIR coverage or status failed",
        )
    require(not pending, "missing GEIR routes")
    return [cases["path"], *refs]


def _integration_artifacts(files: dict, manifest_path: Path, paths):
    from git_workspace import verify_reuse
    from validate_postprocess_performance import checked_gate_dependencies

    manifest = read_manifest(manifest_path)
    gates = {}
    extra = _geir_artifacts(manifest, files)
    # Each SoC may use the same basename in its own directory.
    for path in dict.fromkeys(Path(raw).resolve() for raw in paths):
        if path.suffix != ".json":
            continue
        gate = read_json(path)
        if not isinstance(gate, dict):
            continue  # Raw execution records can be JSON arrays, not full gates.
        if {"ff_check", "tree_identity"}.issubset(gate) and gate.get("decision") in (
            "fast_forward",
            "merge",
        ):
            verify_reuse(gate, manifest["configuration"]["target_socs"])
            smoke = gate.get("smoke")
            if isinstance(smoke, dict) and smoke.get("path"):
                extra.append(smoke["path"])
            continue
        if (
            gate.get("schema_version") != 3
            or "target_soc" not in gate
            or "collections" not in gate
        ):
            continue
        if gate["target_soc"] in gates:
            raise ValueError("duplicate postprocess gate for target SoC")
        extra.extend(checked_gate_dependencies(gate, manifest_path))
        gates[gate["target_soc"]] = gate
    if set(gates) != set(manifest["configuration"]["target_socs"]):
        raise ValueError(
            "postprocess requires both full inventories on every target SoC"
        )
    return extra, {
        soc: gate["collections"]["performance"]["summary"]
        for soc, gate in gates.items()
    }


def _dsl_phase_artifacts(phase, files, manifest, manifest_path):
    extra = []
    if manifest["configuration"].get("backend", "ascendc") == "cannbot_dsl":
        if phase in ("baseline", "implementation", "integration"):
            from dsl_evidence import validate as validate_dsl_evidence

            evidence_path = files.get("dsl-compile-evidence.json")
            if evidence_path is None:
                raise ValueError(f"DSL {phase} requires dsl-compile-evidence.json")
            evidence = read_json(evidence_path)
            expected_collection = (
                "functional_acceptance"
                if phase == "baseline"
                else "generalization_full"
                if manifest["configuration"].get("tuning_mode") == "generalization"
                else "performance_full"
            )
            if evidence.get("collection") != expected_collection:
                raise ValueError(
                    f"DSL {phase} requires compiled coverage of {expected_collection}"
                )
            extra.extend(validate_dsl_evidence(evidence, manifest_path, phase))
    return extra


def check_code_review_report(
    config: dict, paths: Iterable[str], manifest_path: Path
) -> None:
    if "code_review_skill" not in config:
        return
    report = manifest_path.parent.resolve() / "integration" / "code-review.md"
    if (
        not any(Path(path).resolve() == report for path in paths)
        or not report.is_file()
        or not report.read_text(encoding="utf-8").strip()
    ):
        raise ValueError(
            f"code review requires a non-empty registered report: {report}"
        )


def check_phase_artifacts(
    phase: str,
    paths: list[str],
    manifest_path: Path,
    user_paths: list[str] | None = None,
) -> list[str]:
    """Check new phase outputs; source/route semantics remain separate gates.

    user_paths: artifacts explicitly registered by the operator for this phase,
    before schedule-dependency extras were appended. Phase evidence lookups are
    name-keyed, and schedule closures legitimately carry same-named evidence
    from earlier rounds (e.g. dsl-compile-evidence.json); the operator's
    explicit registration must win over closure extras.
    """
    manifest = read_manifest(manifest_path)
    registered = user_paths if user_paths is not None else paths
    # Integration records store the explicit registrations before the appended closure.
    ordered = reversed(registered) if phase == "integration" else registered
    files = {Path(path).name: Path(path).resolve() for path in ordered}
    required = {
        "baseline": (
            "环境检查报告.md",
            "性能目标.md",
            "performance-targets.json",
            "preflight-report.json",
            "workspace-manifest.json",
            "functional-acceptance.md",
            "source-compatibility.md",
        ),
        "analysis": ("analysis.md",),
        "implementation": (
            "final-functional-regression.md",
            "final-performance-comparison.md",
        ),
        "integration": ("VERIFY_REPORT.md",),
    }
    missing = set(required.get(phase, ())) - set(files)
    if missing:
        raise ValueError(f"{phase} phase missing artifacts: {sorted(missing)}")
    extra: list[str] = []
    if phase in ("analysis", "implementation", "integration"):
        level = {
            "analysis": "model",
            "implementation": "runtime",
            "integration": "integration",
        }[phase]
        extra.extend(check_schedule_artifacts(level, paths, manifest_path))
    extra.extend(_dsl_phase_artifacts(phase, files, manifest, manifest_path))
    if phase == "baseline":
        extra.extend(_baseline_artifacts(files, manifest_path))
    if phase == "integration":
        check_code_review_report(manifest["configuration"], registered, manifest_path)
        extra.extend(_integration_artifacts(files, manifest_path, registered)[0])
    return list(dict.fromkeys(paths + extra))


def _phase_artifact_check(
    args: argparse.Namespace,
    state: dict,
    manifest_path: Path,
    user_artifacts: list[str] | None = None,
) -> list[str]:
    read_manifest(manifest_path)
    if not args.stage.startswith("phase."):
        return args.artifact or []
    phase = args.stage.removeprefix("phase.")
    if phase not in PHASES:
        raise ValueError("unknown workflow phase")
    if args.status in ("in_progress", "complete"):
        for predecessor in PHASES[: PHASES.index(phase)]:
            if (
                state.get("stages", {}).get(f"phase.{predecessor}", {}).get("status")
                != "complete"
            ):
                raise ValueError(f"phase prerequisite incomplete: {predecessor}")
    if args.status == "complete":
        return check_phase_artifacts(
            phase, args.artifact or [], manifest_path, user_paths=user_artifacts
        )
    return args.artifact or []


def _record_completion(record, state, args, timestamp):
    started_at = resolve_stage_started_at(state, args.stage, record)
    if started_at:
        record["started_at"] = started_at
        record["elapsed_seconds"] = round(
            (parse_time(timestamp) - parse_time(started_at)).total_seconds(), 3
        )
    else:
        record.pop("started_at", None)
        record["elapsed_seconds"] = None
    record["completed_at"] = timestamp
    record["artifacts"] = [artifact_identity(path) for path in (args.artifact or [])]


def _validate_checkpoint_summaries(stage, performance, manifest, standard=None):
    standard = standard or effective_standard(manifest["configuration"])
    for path in dict.fromkeys(
        [performance["round_summary"], performance["cumulative_summary"]]
    ):
        saved = read_json(Path(path))
        if not compatible_measurement(saved, standard):
            raise ValueError("performance summary uses different measurement settings")
        if stage == "final.performance" or stage.startswith("integration.performance."):
            result = evaluate(saved, standard)
            if result["decision"] != "pass":
                raise ValueError(f"performance acceptance: {result['decision']}")


def _complete_record(
    record: dict,
    state: dict,
    args: argparse.Namespace,
    timestamp: str,
    has_performance: bool,
) -> None:
    _record_completion(record, state, args, timestamp)
    manifest = read_manifest(Path(state["manifest"]["path"]))
    # A screened or rejected trial may have no formal measurements. The search
    # result below records the outcome and checks measured candidates.
    search_round = "search_policy" in state and re.fullmatch(
        rf"{search_policy.ROUND}\.complete", args.stage
    )
    if has_performance or (performance_checkpoint(args.stage) and not search_round):
        performance, paths = prepare_performance(args)
        _validate_checkpoint_summaries(
            args.stage,
            performance,
            manifest,
            effective_standard(manifest["configuration"], state),
        )
        if uses_original_baseline(manifest):
            collection = manifest.get("collections", {}).get("performance_full")
            if collection:
                from prepare_case_sets import case_ids_from_collection

                summary = read_json(Path(performance["cumulative_summary"]))
                if {r["case_id"] for r in summary["cases"]} == case_ids_from_collection(
                    collection
                ):
                    performance["scope"] = "full"
                elif performance["scope"] == "full":
                    raise ValueError(
                        "full performance requires the complete performance inventory"
                    )
        record["performance"] = performance
        paths = list(
            dict.fromkeys([item["path"] for item in record["artifacts"]] + paths)
        )
        record["artifacts"] = [artifact_identity(path) for path in paths]
    else:
        record.pop("performance", None)
    # Rechecking an earlier checkpoint must not move recovery behind later work.
    last = state.get("safe_restore_point")
    rechecked = any(
        event.get("kind") == "stage"
        and event.get("stage") == args.stage
        and event.get("status") == "complete"
        for event in state.get("events", [])
    )
    if (
        not rechecked
        or state.get("stages", {}).get(last, {}).get("status") != "complete"
    ):
        state["safe_restore_point"] = args.stage
        state.setdefault("operator", {})["safe_restore_point"] = args.stage
    current_stage = state.get("current_stage") or ""
    round_prefix = args.stage.removesuffix(".complete") + "."
    stage_matches = current_stage == args.stage
    round_matches = (
        args.stage.endswith(".complete")
        and performance_checkpoint(args.stage)
        and current_stage.startswith(round_prefix)
    )
    if stage_matches or round_matches:
        state["current_stage"] = None


def _skipped_record(
    record: dict, state: dict, args: argparse.Namespace, timestamp: str
) -> None:
    _record_completion(record, state, args, timestamp)
    record["reason"] = args.reason
    state["safe_restore_point"] = args.stage


def _apply_mark_status(
    record: dict,
    state: dict,
    args: argparse.Namespace,
    timestamp: str,
    has_performance: bool,
) -> None:
    if args.status == "in_progress":
        record.setdefault("started_at", timestamp)
        state["current_stage"] = args.stage
    elif args.status == "complete":
        _complete_record(record, state, args, timestamp, has_performance)
    elif args.status == "skipped":
        _skipped_record(record, state, args, timestamp)
    elif args.status == "invalid":
        record["invalidated_at"] = timestamp
        record["reason"] = args.reason or "artifact_or_workflow_changed"


def _check_mark_handoffs(args, state, manifest, manifest_path):
    from validate_schedule_contract import policy_enabled

    if "search_policy" in state:
        search_policy.require(
            not search_policy.verify(state, check_stages=False),
            "saved search evidence is invalid; restore it before continuing",
        )
    if args.status in ("in_progress", "complete"):
        search_policy.check_handoff(state, args.stage)
    schedule_kind = schedule_stage_kind(
        args.stage, search="search_policy" in state, paths=args.artifact or []
    )
    user_artifacts = list(args.artifact or [])
    if schedule_kind and policy_enabled(manifest):
        if args.status == "skipped":
            raise ValueError("schedule handoff/acceptance cannot be skipped")
        if (
            schedule_kind == "runtime"
            and args.status in ("in_progress", "complete")
            and not args.stage.endswith(".complete")
        ):
            check_schedule_handoff(args.stage, state, manifest_path)
        if args.status == "complete":
            selected = args.selected_candidate if schedule_kind == "runtime" else None
            args.artifact = check_schedule_artifacts(
                schedule_kind, args.artifact or [], manifest_path, selected
            )
        if schedule_kind == "runtime" and args.status == "complete":
            check_runtime_handoff(args.stage, args.artifact, state)
    args.artifact = _phase_artifact_check(
        args, state, manifest_path, user_artifacts=user_artifacts
    )
    return _strict_mark_gate(args, state, manifest, manifest_path, user_artifacts)


def _complete_search_checkpoint(args, state, record, manifest):
    if args.status != "complete":
        return
    artifacts = []
    if re.fullmatch(rf"{search_policy.ROUND}\.analysis", args.stage):
        artifacts = search_policy.register_analysis(
            state, args.stage, args.artifact or [], manifest
        )
    elif args.stage == "phase.analysis":
        found = search_policy.contracts(args.artifact or [])
        search_policy.require(
            len(found) <= 1, "analysis may freeze only one implementation contract"
        )
        for _, contract in found:
            artifacts.extend(search_policy.validate_contract(contract, manifest))
    elif re.fullmatch(rf"{search_policy.ROUND}\.complete", args.stage):
        artifacts = search_policy.complete_round(state, args.stage, record, manifest)
    registered = {a["path"] for a in record.get("artifacts", [])}
    for artifact in artifacts:
        if artifact["path"] not in registered:
            record.setdefault("artifacts", []).append(
                artifact_identity(artifact["path"])
            )
            registered.add(artifact["path"])


def _should_recompute_case_ledger(
    args: argparse.Namespace, record: dict, previous: dict
) -> bool:
    performance_affected = (
        args.stage == "phase.baseline"
        or performance_checkpoint(args.stage)
        or record.get("performance")
        or previous.get("performance")
    )
    return bool(performance_affected) and args.status in (
        "complete",
        "invalid",
        "skipped",
    )


def command_mark(args: argparse.Namespace) -> int:
    has_performance = validate_mark_args(args)
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        manifest_path = Path(state["manifest"]["path"])
        manifest = read_manifest(manifest_path)
        validate_frozen_settings(state, manifest)
        strict_result = _check_mark_handoffs(args, state, manifest, manifest_path)
        previous = state.setdefault("stages", {}).get(args.stage, {})
        timestamp = utc_now()
        record = dict(previous)
        record["status"] = args.status
        record["updated_at"] = timestamp
        _apply_mark_status(record, state, args, timestamp, has_performance)
        if args.context:
            record["context"] = args.context
        state["stages"][args.stage] = record
        first_new_event = len(state.get("events", []))
        _complete_search_checkpoint(args, state, record, manifest)
        if args.status == "complete":
            for owner in [record, *state.get("events", [])[first_new_event:]]:
                if owner.get("artifacts"):
                    owner["artifacts"] = pin_workspace_refs(
                        owner["artifacts"], state_path.parent, manifest
                    )
        record.pop("strict_precision", None)
        if strict_result is not None:
            record["strict_precision"] = strict_result
        if args.status == "complete" and _check_strict_settings(state, manifest):
            _strict_round_selection(state, args.stage, record, manifest_path)
        if _should_recompute_case_ledger(args, record, previous):
            _recompute_case_ledger(state, manifest)
        append_event(
            state,
            "stage",
            stage=args.stage,
            status=args.status,
            message=args.message,
            next_action=args.next_action,
        )
        commit(state_path, state)
    emit(
        json.dumps(
            {"status": "marked", "stage": args.stage, "stage_status": args.status},
            ensure_ascii=False,
        )
    )
    return 0


def unique_append(items: list[Any], value: Any, key: str | None = None) -> None:
    if key is None:
        if value not in items:
            items.append(value)
        return
    if not any(
        item.get(key) == value.get(key) and item.get("message") == value.get("message")
        for item in items
    ):
        items.append(value)


def _apply_hypotheses(args: argparse.Namespace, precision: dict) -> None:
    if args.hypothesis:
        precision["current_hypothesis"] = args.hypothesis
    if not args.excluded_hypothesis:
        return
    excluded = precision.setdefault("excluded_hypotheses", [])
    for hypothesis in args.excluded_hypothesis:
        unique_append(excluded, hypothesis)


def _record_classification(args: argparse.Namespace, precision: dict) -> None:
    if not args.classification:
        return
    if not args.case_id:
        raise ValueError("precision classification requires --case-id")
    item = {
        "case_id": args.case_id,
        "candidate": args.candidate,
        "message": args.message,
        "evidence": args.evidence,
        "at": utc_now(),
    }
    if args.classification == "known_baseline_failure":
        target = "known_baseline_failures"
    elif args.classification == "new_or_worsened_failure":
        target = "new_or_worsened_failures"
    else:
        target = "diagnosis_results"
    unique_append(precision.setdefault(target, []), item, "case_id")


def command_progress(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        precision = state.setdefault("precision", {})
        kind = "diagnosis" if args.kind == "diagnosis" else "progress"
        payload = progress_payload(args)
        _apply_hypotheses(args, precision)
        if args.next_action:
            precision["next_action"] = args.next_action
            state["next_action"] = args.next_action
        _record_classification(args, precision)
        append_event(state, kind, **payload)
        commit(state_path, state)
    emit(json.dumps({"status": "recorded", "kind": kind}, ensure_ascii=False))
    return 0


def command_decision(args: argparse.Namespace) -> int:
    if args.awaiting and not args.question:
        raise ValueError("--awaiting requires --question")
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        operator = state.setdefault("operator", {})
        if args.awaiting:
            operator.update(
                {"awaiting": True, "question": args.question, "requested_at": utc_now()}
            )
            message = args.question
        else:
            operator.update(
                {
                    "awaiting": False,
                    "last_decision": args.decision,
                    "resolved_at": utc_now(),
                }
            )
            operator.pop("question", None)
            if state.get("terminal", {}).get("status") == "awaiting_operator":
                state.pop("terminal")
            message = args.decision
        if args.safe_restore_point:
            operator["safe_restore_point"] = args.safe_restore_point
            state["safe_restore_point"] = args.safe_restore_point
        changes = getattr(args, "performance_standard", None)
        if changes is None:
            changes = {}
        if not isinstance(changes, dict):
            raise ValueError("--performance-standard expects a JSON object")
        if changes:
            if args.awaiting:
                raise ValueError("performance settings need a decision")
            manifest = read_manifest(Path(state["manifest"]["path"]))
            config = manifest["configuration"]
            previous = effective_standard(config, state)
            operator["performance_overrides"] = merge_settings(
                operator.get("performance_overrides", {}), changes
            )
            current = effective_standard(config, state)
            if "objective" in changes:
                from prepare_case_sets import _validate_objective

                _validate_objective({"optimization_objective": current["objective"]})
            if current != previous:
                state.pop("terminal", None)
                if measurement_settings(current) != measurement_settings(previous):
                    _recompute_case_ledger(state, manifest)
        append_event(
            state,
            "decision",
            message=message,
            awaiting=args.awaiting,
            **({"performance_changes": changes} if changes else {}),
        )
        commit(state_path, state)
    emit(
        json.dumps(
            {"status": "awaiting" if args.awaiting else "resolved"}, ensure_ascii=False
        )
    )
    return 0


def command_structural_direction(args: argparse.Namespace) -> int:
    """Upsert a structural direction tracked across rounds."""
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        ledger = state.setdefault("structural_directions", [])
        entry = next((d for d in ledger if d.get("id") == args.id), None)
        if entry is None:
            entry = {"id": args.id, "created_at": utc_now()}
            ledger.append(entry)
        entry["status"] = args.status
        entry["updated_at"] = utc_now()
        if args.description:
            entry["description"] = args.description
        if args.round is not None:
            entry["round"] = args.round
        if args.evidence:
            entry["evidence"] = args.evidence
        if args.id.startswith(search_policy.AXIS_DIRECTION_PREFIX):
            entry.pop("evidence_ref", None)
            if args.status in search_policy.EXCLUDED_DIRECTION_STATUSES:
                search_policy.require(
                    args.evidence
                    and Path(args.evidence).is_file()
                    and Path(args.evidence).stat().st_size > 0,
                    "search-axis exclusion requires a nonempty --evidence file",
                )
                entry["evidence_ref"] = search_policy.ref(args.evidence)
                entry["evidence"] = entry["evidence_ref"]["path"]
        if args.estimated_gain:
            entry["estimated_gain"] = args.estimated_gain
        append_event(
            state,
            "structural_direction",
            message=f"{args.id} -> {args.status}",
            direction_id=args.id,
            status=args.status,
        )
        commit(state_path, state)
    emit(
        json.dumps(
            {
                "status": "recorded",
                "direction": args.id,
                "direction_status": args.status,
            },
            ensure_ascii=False,
        )
    )
    return 0


def command_search_frontier(args: argparse.Namespace) -> int:
    """Validate, prune and rank a frontier; state remains owned by workflow events."""
    state = read_json(args.state.resolve())
    manifest = read_manifest(Path(state["manifest"]["path"]))
    search_policy.require(
        search_policy.enabled(manifest), "search policy is not enabled"
    )
    frontier = search_policy.load(args.frontier)
    contract = search_policy.load(args.contract) if args.contract else None
    payload = {"status": "valid", "round": frontier.get("round")}
    if args.no_go:
        payload["advisory_only"] = True
        payload["axis_coverage"] = search_policy.axis_coverage(
            state, frontier, contract
        )
    else:
        accepted = search_policy.accepted_from_state(args.state)
        pruned = search_policy.prune(frontier, args.best_us)
        search_policy.validate_frontier(pruned, contract, manifest, accepted=accepted)
        observations = search_policy.view(state).get("observations", [])
        selection = search_policy.select(
            pruned,
            observations,
            strategy=args.strategy,
            width=args.width,
            force_explore=args.force_explore,
        )
        payload.update(
            pruned=pruned.get("pruned", []),
            selection=selection,
            axis_coverage=search_policy.axis_coverage(state, frontier, contract),
        )
    if args.out:
        args.out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    emit(json.dumps(payload, ensure_ascii=False))
    return 0


def command_search_replan(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        manifest = read_manifest(Path(state["manifest"]["path"]))
        validate_frozen_settings(state, manifest)
        search_policy.require(
            search_policy.enabled(manifest), "search policy is not enabled"
        )
        search_policy.require(
            artifact_identity(state["manifest"]["path"]) == state["manifest"],
            "manifest changed",
        )
        search_policy.require(
            not search_policy.verify(state), "saved search evidence is invalid"
        )
        search_policy.replan(
            state, args.reason, args.reopen or [], args.evidence, args.message
        )
        commit(state_path, state)
    emit(
        json.dumps(
            {"status": "replanned", "search": search_policy.view(state)},
            ensure_ascii=False,
        )
    )
    return 0


def _verify_artifact(
    stage: str, artifact: dict, invalid: list[dict[str, str]]
) -> str | None:
    try:
        current = artifact_identity(artifact["path"])
    except FileNotFoundError:
        invalid.append({"kind": "artifact", "stage": stage, "path": artifact["path"]})
        return "artifact_missing"
    if current["sha256"] != artifact["sha256"]:
        invalid.append({"kind": "artifact", "stage": stage, "path": artifact["path"]})
        return "artifact_changed"
    return None


def _verify_stage_artifacts(
    name: str, record: dict, invalid: list[dict[str, str]]
) -> None:
    for artifact in record.get("artifacts", []):
        reason = _verify_artifact(name, artifact, invalid)
        if reason:
            record.update(
                {"status": "invalid", "reason": reason, "invalidated_at": utc_now()}
            )


def _verify_stage_evidence(
    state: dict, name: str, record: dict, invalid: list[dict[str, str]]
) -> None:
    try:
        kind = schedule_stage_kind(
            name,
            search="search_policy" in state,
            paths=[a["path"] for a in record.get("artifacts", [])],
        )
        if kind:
            paths = [a["path"] for a in record.get("artifacts", [])]
            check_schedule_artifacts(kind, paths, Path(state["manifest"]["path"]))
            if kind == "runtime" and "schedule_policy" in state:
                check_runtime_handoff(name, paths, state)
        if record.get("performance"):
            recorded_performance(record)
        if name == "phase.integration":
            check_phase_artifacts(
                "integration",
                [a["path"] for a in record.get("artifacts", [])],
                Path(state["manifest"]["path"]),
            )
    except (ValueError, KeyError, TypeError, OSError) as error:
        invalid.append({"kind": "effect_evidence", "stage": name, "reason": str(error)})
        record.update(
            {
                "status": "invalid",
                "reason": "effect_evidence_changed",
                "invalidated_at": utc_now(),
            }
        )


def _verify_stage_records(state: dict, invalid: list[dict[str, str]]) -> None:
    for name, record in state.get("stages", {}).items():
        if record.get("status") != "complete":
            continue
        _verify_stage_artifacts(name, record, invalid)
        _verify_stage_evidence(state, name, record, invalid)


def command_verify(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    invalid: list[dict[str, str]] = []
    with state_lock(state_path):
        state = read_json(state_path)
        manifest = read_manifest(Path(state["manifest"]["path"]))
        validate_frozen_settings(state, manifest)
        current_manifest = artifact_identity(state["manifest"]["path"])
        if current_manifest["sha256"] != state["manifest"]["sha256"]:
            invalid.append({"kind": "manifest", "path": current_manifest["path"]})
        _verify_stage_records(state, invalid)
        invalid.extend(search_policy.verify(state))
        for case_id in _stale_converged_verdicts(state):
            invalid.append({"kind": "case_verdict", "case_id": case_id})
        _recompute_case_ledger(state, manifest)
        if invalid:
            append_event(
                state,
                "verification",
                message="state verification failed",
                invalid=invalid,
            )
        commit(state_path, state)
    emit(
        json.dumps(
            {"status": "invalid" if invalid else "valid", "invalid": invalid},
            ensure_ascii=False,
        )
    )
    return 2 if invalid else 0


def _inspect_collections(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        name: {key: value[key] for key in ("path", "sha256", "count") if key in value}
        for name, value in manifest["collections"].items()
        if isinstance(value, dict)
    }


def command_inspect(args: argparse.Namespace) -> int:
    """Read a bounded stage view; no state writes or completion inference."""
    recent = args.recent
    if recent < 0:
        raise ValueError("--recent must be non-negative")
    state = read_json(args.state.resolve())
    manifest_id = state["manifest"]
    if file_sha(Path(manifest_id["path"])) != manifest_id["sha256"]:
        raise ValueError("stale_inputs: run_manifest_changed")
    manifest = read_manifest(Path(manifest_id["path"]))
    standard = effective_standard(manifest["configuration"], state)
    stages = state.get("stages", {})
    selected = args.stage or (
        [state["current_stage"]] if state.get("current_stage") else []
    )
    events = [
        event for event in state.get("events", []) if event.get("stage") in selected
    ]
    emit(
        json.dumps(
            {
                "manifest": manifest_id,
                "configuration": {
                    **manifest["configuration"],
                    "optimization_objective": standard["objective"],
                    "performance_standard": standard,
                },
                "performance_standard": standard,
                "best_performance": workflow_report.best_performance(
                    *performance_view(state, manifest)
                )
                if uses_original_baseline(manifest)
                else None,
                "inputs": manifest["inputs"],
                "collections": _inspect_collections(manifest),
                "current_stage": state.get("current_stage"),
                "stage_statuses": {
                    name: record.get("status") for name, record in stages.items()
                },
                "stages": {name: stages.get(name) for name in selected},
                "recent_events": events[-recent:] if recent else [],
                "operator": state.get("operator"),
                "search": search_policy.view(state),
                "case_convergence": case_ledger.inspect_view(
                    state.get("case_convergence")
                ),
                "safe_restore_point": state.get("safe_restore_point"),
                "verification": (
                    "manifest_sha_only; use verify for saved artifacts "
                    "and stage gates for evidence ownership"
                ),
            },
            ensure_ascii=False,
        )
    )
    return 0


def command_render(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        atomic_text(
            args.output.resolve()
            if args.output
            else state_path.parent / "性能调优报告.md",
            report_text(state),
        )
    emit(json.dumps({"status": "rendered"}, ensure_ascii=False))
    return 0


def _check_phase_completion(state: dict, args: argparse.Namespace) -> dict | None:
    if args.status != "success":
        return None
    manifest_path = Path(state["manifest"]["path"])
    manifest = read_manifest(manifest_path)
    validate_frozen_settings(state, manifest)
    if artifact_identity(manifest_path) != state["manifest"]:
        raise ValueError("run manifest changed; verify before finishing")
    _check_strict_finish(state, manifest, manifest_path)
    for stage, saved in state.get("stages", {}).items():
        kind = schedule_stage_kind(
            stage,
            search="search_policy" in state,
            paths=[a["path"] for a in saved.get("artifacts", [])],
        )
        if kind and saved.get("status") == "complete":
            check_schedule_artifacts(
                kind, [a["path"] for a in saved.get("artifacts", [])], manifest_path
            )
            if kind == "runtime" and "schedule_policy" in state:
                check_runtime_handoff(
                    stage, [a["path"] for a in saved.get("artifacts", [])], state
                )
    for phase in PHASES:
        record = state.get("stages", {}).get(f"phase.{phase}", {})
        if record.get("status") != "complete":
            raise ValueError(f"required phase is incomplete: {phase}")
        for artifact in record.get("artifacts", []):
            if artifact_identity(artifact["path"]) != artifact:
                raise ValueError(f"phase artifact changed: {artifact['path']}")
        if phase == "integration":
            paths = [a["path"] for a in record.get("artifacts", [])]
            check_code_review_report(manifest["configuration"], paths, manifest_path)
            files = {}
            for path in map(Path, paths):
                files.setdefault(path.name, path)
            return _integration_artifacts(files, manifest_path, paths)[1]
    return None


def _finish_case_ledger(
    state: dict[str, Any], args: argparse.Namespace
) -> tuple[dict[str, Any] | None, str | None]:
    """Recompute the ledger (and objective scope) for a finish.

    Verified finishes (convergence claims and success under a per_case
    objective) never swallow verification errors; other reasons stay
    recordable on broken evidence like before.
    """
    try:
        manifest = read_manifest(Path(state["manifest"]["path"]))
        ledger = _recompute_case_ledger(state, manifest)
        objective = effective_standard(manifest["configuration"], state)["objective"]
        scope = (
            objective.get("scope")
            if objective.get("mode") == "target"
            and objective.get("scope") in ("per_case", "aggregate")
            else None
        )
        return ledger, scope
    except (OSError, KeyError, ValueError) as error:
        if args.reason_code in case_ledger.CONVERGENCE_REASON_CODES or (
            args.status == "success" and args.reason_code == "completed"
        ):
            raise ValueError(
                "cannot verify the per-case ledger/objective for this finish: "
                f"{error}. Fix the state/evidence or use an honest reason code."
            ) from error
        return None, None


def _record_delivery(state, manifest, summaries=None, ledger=None):
    """Use only full-inventory gates revalidated at this finish."""
    terminal = state["terminal"]
    summaries = summaries or {}
    config = manifest["configuration"]
    targets = set(config["target_socs"])
    complete = (
        state.get("stages", {}).get("phase.integration", {}).get("status") == "complete"
        and bool(targets)
        and set(summaries) == targets
    )
    scores = {soc: score(summary) for soc, summary in summaries.items()}
    accepted = complete and all(
        row["decision"] == "pass" and scores[soc] is not None
        for soc, row in summaries.items()
    )
    terminal.update(
        execution_complete=complete,
        delivery_scores=scores,
        performance_accepted=accepted,
        target_met=None,
    )
    objective = effective_standard(config, state)["objective"]
    if objective.get("mode") != "target" or not accepted:
        return
    if objective.get("scope") == "per_case":
        if ledger and not ledger.get("targets_error"):
            terminal["target_met"] = not case_ledger.unresolved_cases(ledger)
        return
    if objective.get("scope") != "aggregate" or objective["metric"] not in (
        "speedup",
        "geomean_speedup",
        "mean_speedup",
        "min_speedup",
    ):
        return
    import operator

    compare = {"ge": operator.ge, "le": operator.le, "eq": operator.eq}[
        objective["comparison"]
    ]
    terminal["target_met"] = all(
        compare(value, float(objective["value"])) for value in scores.values()
    )
    if (
        terminal["status"] == "success"
        and terminal["reason_code"] == "completed"
        and not terminal["target_met"]
    ):
        raise ValueError(
            "the current full performance does not meet the active objective"
        )


def _record_terminal(
    state: dict[str, Any],
    args: argparse.Namespace,
    ledger: dict[str, Any] | None,
    summaries=None,
) -> None:
    state["terminal"] = {
        "status": args.status,
        "reason_code": args.reason_code,
        "message": args.message,
        "at": utc_now(),
    }
    if args.status in ("success", "failed"):
        path = state.get("manifest", {}).get("path")
        if path and Path(path).is_file():
            manifest = read_manifest(Path(path))
            if uses_original_baseline(manifest):
                _record_delivery(state, manifest, summaries, ledger)
    # Machine-generated honesty block: an unresolved case ledger is attached to
    # every terminal record, so "优化不动" cannot silently absorb "预算耗尽".
    summary = case_ledger.terminal_summary(ledger) if ledger else None
    if summary and (summary["unresolved_count"] or summary.get("targets_error")):
        state["terminal"]["case_convergence"] = summary
    if args.status == "awaiting_operator":
        state.setdefault("operator", {})["awaiting"] = True


def command_finish(args: argparse.Namespace) -> int:
    if args.status in ("failed", "blocked") and args.reason_code in (
        "known_baseline_failure",
        "candidate_precision_regression",
    ):
        raise ValueError(
            "a known baseline failure or one candidate regression cannot terminate the workflow; "
            "record conditional_pass or eliminate that candidate"
        )
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        if "search_policy" in state and (
            args.status == "success"
            or args.reason_code in case_ledger.CONVERGENCE_REASON_CODES
        ):
            errors = search_policy.verify(state)
            search_policy.require(
                not errors,
                f"search evidence changed; verify before finishing: {errors}",
            )
        ledger, objective_scope = _finish_case_ledger(state, args)
        if args.reason_code in case_ledger.CONVERGENCE_REASON_CODES:
            case_ledger.gate_convergence_finish(ledger)
        if (
            args.status == "success"
            and args.reason_code == "completed"
            and objective_scope == "per_case"
        ):
            # Issue #205: an aggregate metric passing (e.g. geomean >= 1.48)
            # must not be reported ACHIEVED while per-case bottom lines fail.
            case_ledger.gate_per_case_objective(ledger)
        summaries = _check_phase_completion(state, args)
        _record_terminal(state, args, ledger, summaries)
        append_event(state, "finish", message=args.message, status=args.status)
        commit(state_path, state)
    emit(
        json.dumps(
            {
                "status": args.status,
                "report": str(state_path.parent / "性能调优报告.md"),
            },
            ensure_ascii=False,
        )
    )
    return 0


def parser() -> argparse.ArgumentParser:
    return build_parser(
        {
            "case_converge": command_case_converge,
            "case_ledger": command_case_ledger,
            "decision": command_decision,
            "finish": command_finish,
            "inspect": command_inspect,
            "mark": command_mark,
            "progress": command_progress,
            "remaining_work": command_remaining_work,
            "render": command_render,
            "search_frontier": command_search_frontier,
            "search_replan": command_search_replan,
            "start": command_start,
            "structural_direction": command_structural_direction,
            "sync_manifest": command_sync_manifest,
            "verify": command_verify,
        },
        __doc__,
    )


def main() -> int:
    return run_cli(parser)


if __name__ == "__main__":
    sys.modules.setdefault("workflow_state", sys.modules[__name__])
    raise SystemExit(main())
