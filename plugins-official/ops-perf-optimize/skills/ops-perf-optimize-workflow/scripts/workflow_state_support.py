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

"""Shared state primitives for the ops-perf-optimize workflow."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from cli_output import emit
import workflow_report
import experiments
from summarize_performance_effects import (
    compatible_measurement,
    effective_standard,
    evaluate,
    summary_dependency_paths,
    uses_original_baseline,
)
import search_policy
import case_ledger
from strict_precision_state import _strict_settings

SCHEMA_VERSION = 5
TUNING_MODES = ("standard", "generalization")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


_SHA_CACHE: dict[tuple[str, int, int, int, int, int], str] = {}


def file_sha(path: Path) -> str:
    """SHA256 with a stat-keyed per-process memo.

    Stage commands re-verify large dependency closures (schedule reports,
    DSL compile evidence, phase artifacts) and hash the same files many
    times in one invocation; the stat signature keeps the cache coherent
    within the command while removing repeated full reads.
    """
    stat = path.stat()
    key = (
        str(path),
        stat.st_dev,
        stat.st_ino,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )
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
    if not (path.is_file() or path.is_dir()):
        raise ValueError(f"unsupported artifact type: {path}")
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


def _active_state(path: Path) -> dict:
    """Read under state_lock. Only verification, decisions and draining may bypass."""
    state = read_json(path)
    status = experiments.suspended(state)
    if status:
        raise ValueError(f"workflow is {status}; record an explicit decision to resume")
    return state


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


def _needs_recheck(record: dict) -> bool:
    # Re-entering or skipping a damaged checkpoint never revalidates its evidence.
    return record.get("status") == "invalid" or bool(record.get("invalidated_at"))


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
        if (entry.get("stale_verdict") or {}).get(
            "demoted_because"
        ) == "verdict_evidence_changed":
            stale.append(case_id)
            continue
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
        if not experiments.suspended(state):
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
        state = _active_state(state_path)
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
    if _needs_recheck(state.get("stages", {}).get("phase.baseline", {})):
        return [], {}, {"phase.baseline": "基线已失效，暂停所有相关性能比较"}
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


def report_text(state: dict[str, Any], *, snapshot=None) -> str:
    manifest_path = Path(state["manifest"]["path"])
    manifest = (
        read_manifest(manifest_path)
        if manifest_path.exists()
        else {"inputs": {}, "collections": {}, "configuration": {}}
    )
    if snapshot is None:
        snapshot = workflow_report.checkpoint_lines(
            state, manifest, performance_report(state, manifest)
        )
    return workflow_report.render(state, manifest, snapshot)


def _checkpoint_fingerprint(state):
    """A cheap invalidation hint for the display cache, never an identity proof."""
    paths = set()
    for record in state.get("stages", {}).values():
        if record.get("performance"):
            paths.update(item["path"] for item in record.get("artifacts", []))
    for event in state.get("events", []):
        if event.get("kind", "").startswith("search_"):
            paths.update(item["path"] for item in event.get("artifacts", []))
    digest = hashlib.sha256()
    for name in sorted(paths):
        try:
            stat = os.stat(name)
        except OSError:
            return None
        info = (
            name,
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )
        digest.update(repr(info).encode())
    return digest.hexdigest()


def _cached_checkpoint(path, state, fingerprint):
    """Reuse only the display fragment of a verified checkpoint, never gate data."""
    cache = state.get("report_snapshot")
    if (
        not fingerprint
        or not isinstance(cache, dict)
        or cache.get("files") != fingerprint
    ):
        return None
    try:
        text = path.read_text(encoding="utf-8")
        fragment = text.splitlines()[cache["start"]:cache["end"]]
        if hashlib.sha256("\n".join(fragment).encode()).hexdigest() == cache["sha256"]:
            return fragment
    except (OSError, UnicodeError, KeyError, TypeError):
        pass
    return None


def commit(state_path: Path, state: dict[str, Any], *, refresh=True) -> None:
    path = state_path.parent / "性能调优报告.md"
    if not refresh:
        manifest = state["manifest"]
        if file_sha(Path(manifest["path"])) != manifest["sha256"]:
            raise ValueError("stale_inputs: run_manifest_changed")
    fingerprint = _checkpoint_fingerprint(state)
    snapshot = None if refresh else _cached_checkpoint(path, state, fingerprint)
    state["updated_at"] = utc_now()
    report = report_text(state, snapshot=snapshot)
    state["report_snapshot"]["files"] = fingerprint
    atomic_json(state_path, state)
    atomic_text(path, report)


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
        if _needs_recheck(record)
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
    from workflow_state import validate_frozen_settings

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
