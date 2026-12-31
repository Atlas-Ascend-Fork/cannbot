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
import experiments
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


from workflow_state_support import (
    SCHEMA_VERSION,
    TUNING_MODES,
    utc_now,
    parse_time,
    file_sha,
    tree_sha,
    artifact_identity,
    atomic_text,
    atomic_json,
    read_json,
    read_manifest,
    state_lock,
    _active_state,
    append_event,
    stage_first_event_time,
    resolve_stage_started_at,
    _needs_recheck,
    performance_checkpoint,
    recorded_performance,
    _completed_in_order,
    _completed_checkpoints,
    _expected_target_keys,
    _ledger_inputs,
    _ledger_checkpoints,
    _stale_verdict_reference,
    _stale_converged_verdicts,
    _recompute_case_ledger,
    command_case_ledger,
    _verdict_issues,
    _record_waived_case,
    _record_converged_case,
    command_case_converge,
    command_remaining_work,
    _recorded_value,
    _performance_availability,
    performance_view,
    performance_report,
    report_text,
    _checkpoint_fingerprint,
    _cached_checkpoint,
    commit,
    _resume_payload,
    _new_state,
    command_start,
)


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
        state = _active_state(state_path)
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

        # Freeze can copy this file from the request to the run directory.
        # The DSL gate verifies the frozen copy, including the installed package.
        verify_file(preflight["dsl_environment"])
        frozen = manifest["inputs"].get("dsl_environment", {})
        if preflight["dsl_environment"]["sha256"] != frozen.get("sha256"):
            raise ValueError("DSL preflight and frozen environment snapshots differ")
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
                else (
                    "generalization_full"
                    if manifest["configuration"].get("tuning_mode") == "generalization"
                    else "performance_full"
                )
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


def _round_analysis_contracts(state, manifest):
    prefix = "" if uses_original_baseline(manifest) else "gen."
    first = state.get("stages", {}).get(f"{prefix}round1.analysis", {})
    if first.get("status") != "complete":
        return []
    from phase_evidence import has_report

    contracts = []
    for item in first.get("artifacts", []):
        path = Path(item["path"])
        if path.name != "analysis.md" and not path.match("implementation-contract-*.json"):
            continue
        if artifact_identity(path) != item:
            raise ValueError(f"round analysis evidence changed: {path}")
        if has_report({path.name: path}, "analysis.md"):
            return [(path, None)]
        contracts.extend(search_policy.contracts([path]))
    return contracts


def _validate_analysis_contract(contracts, manifest):
    from validate_implementation_conformance import required_feature_ids, validate_manifest_scope

    if len(contracts) != 1:
        raise ValueError("analysis requires analysis.md or an implementation contract")
    path, contract = contracts[0]
    if contract is None:
        return [str(path)]
    required_feature_ids(contract)
    validate_manifest_scope(contract, manifest)
    return [str(path)]


def _analysis_evidence(files, manifest, state):
    """Accept the first recorded round without requiring a second analysis file."""
    from phase_evidence import has_report

    if has_report(files, "analysis.md"):
        return []
    contracts = search_policy.contracts(files.values())
    if not contracts:
        contracts = _round_analysis_contracts(state, manifest)
    return _validate_analysis_contract(contracts, manifest)


def _final_performance_evidence(state, manifest):
    """Only reuse a complete, still valid final checkpoint over the full inventory."""
    from prepare_case_sets import case_ids_from_collection

    record = state.get("stages", {}).get("final.performance", {})
    performance = record.get("performance", {})
    if record.get("status") != "complete" or performance.get("scope") != "full":
        raise ValueError(
            "need final-performance-comparison.md or full final.performance"
        )
    _, summary = recorded_performance(record)
    name = (
        "performance_full"
        if uses_original_baseline(manifest)
        else "generalization_full"
    )
    collection = manifest["collections"][name]
    measured = {r["case_id"] for r in summary["cases"]}
    if artifact_identity(collection["path"])["sha256"] != collection[
        "sha256"
    ] or measured != case_ids_from_collection(collection):
        raise ValueError(f"final.performance must cover the frozen {name} collection")
    _validate_checkpoint_summaries(
        "final.performance",
        performance,
        manifest,
        effective_standard(manifest["configuration"], state),
    )
    return [
        collection["path"],
        performance["cumulative_summary"],
        summary["baseline_path"],
        summary["candidate_path"],
        *summary_dependency_paths(summary),
    ]


def _phase_file_map(phase, registered):
    if phase in ("baseline", "implementation", "integration"):
        reports = {
            Path(path).resolve()
            for path in registered
            if Path(path).name == "acceptance-run-manifest.json"
        }
        if len(reports) > 1:
            raise ValueError("multiple acceptance-run-manifest.json files for one phase")
    ordered = reversed(registered) if phase == "integration" else registered
    files = {Path(path).name: Path(path).resolve() for path in ordered}
    required = {
        "baseline": (
            "performance-targets.json",
            "preflight-report.json",
            "workspace-manifest.json",
        ),
        "integration": ("VERIFY_REPORT.md",),
    }
    missing = set(required.get(phase, ())) - set(files)
    if missing:
        raise ValueError(f"{phase} phase missing artifacts: {sorted(missing)}")
    return files


def _phase_schedule_dependencies(phase, paths, manifest_path, files, manifest):
    extra = []
    if phase in ("analysis", "implementation", "integration"):
        level = {
            "analysis": "model",
            "implementation": "runtime",
            "integration": "integration",
        }[phase]
        extra.extend(check_schedule_artifacts(level, paths, manifest_path))
    extra.extend(_dsl_phase_artifacts(phase, files, manifest, manifest_path))
    if phase == "baseline":
        from phase_evidence import check_compatibility

        extra.extend(_baseline_artifacts(files, manifest_path))
        check_compatibility(files, manifest["configuration"]["target_socs"])
    return extra


def _phase_functional_dependencies(
    phase, files, manifest, manifest_path, state, registration
):
    from phase_evidence import functional_dependencies

    if phase not in ("baseline", "implementation") and not (
        phase == "integration" and "acceptance-run-manifest.json" in files
    ):
        return []
    baseline = state.get("stages", {}).get("phase.baseline", {})
    checked = functional_dependencies(
        phase, files, manifest, manifest_path, baseline.get("artifacts", [])
    )
    if registration is not None and checked:
        registration.checked_functional = True
    return checked


def _phase_integration_dependencies(
    phase, files, manifest, manifest_path, registered, registration
):
    from phase_evidence import has_report

    if phase != "integration":
        return []
    if not has_report(files, "VERIFY_REPORT.md"):
        raise ValueError("integration requires a non-empty VERIFY_REPORT.md")
    check_code_review_report(manifest["configuration"], registered, manifest_path)
    dependencies, summaries = _integration_artifacts(files, manifest_path, registered)
    if registration is not None:
        registration.summaries = summaries
    return dependencies


def check_phase_artifacts(
    phase: str,
    paths: list[str],
    manifest_path: Path,
    user_paths: list[str] | None = None,
    *,
    state: dict | None = None,
    registration: argparse.Namespace | None = None,
) -> list[str]:
    """Check new phase outputs; source and route semantics stay separate."""
    from phase_evidence import has_report

    manifest = read_manifest(manifest_path)
    registered = user_paths if user_paths is not None else paths
    files = _phase_file_map(phase, registered)
    extra = _phase_schedule_dependencies(phase, paths, manifest_path, files, manifest)
    extra.extend(
        _phase_functional_dependencies(
            phase, files, manifest, manifest_path, state or {}, registration
        )
    )
    if phase == "analysis":
        extra.extend(_analysis_evidence(files, manifest, state or {}))
    if phase == "implementation" and not has_report(
        files, "final-performance-comparison.md"
    ):
        extra.extend(_final_performance_evidence(state or {}, manifest))
    extra.extend(
        _phase_integration_dependencies(
            phase, files, manifest, manifest_path, registered, registration
        )
    )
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
    if args.status == "complete" or (
        args.status == "in_progress" and phase == "integration"
    ):
        for predecessor in PHASES[: PHASES.index(phase)]:
            if (
                state.get("stages", {}).get(f"phase.{predecessor}", {}).get("status")
                != "complete"
            ):
                raise ValueError(f"phase prerequisite incomplete: {predecessor}")
    if args.status == "complete":
        return check_phase_artifacts(
            phase,
            args.artifact or [],
            manifest_path,
            user_paths=user_artifacts,
            state=state,
            registration=args,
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


def _record_performance(record, state, args, manifest, has_performance, search_round):
    if not (has_performance or (performance_checkpoint(args.stage) and not search_round)):
        record.pop("performance", None)
        return
    performance, paths = prepare_performance(args)
    _validate_checkpoint_summaries(
        args.stage, performance, manifest, effective_standard(manifest["configuration"], state)
    )
    if uses_original_baseline(manifest):
        collection = manifest.get("collections", {}).get("performance_full")
        if collection:
            from prepare_case_sets import case_ids_from_collection

            summary = read_json(Path(performance["cumulative_summary"]))
            measured = {row["case_id"] for row in summary["cases"]}
            expected = case_ids_from_collection(collection)
            if measured == expected:
                performance["scope"] = "full"
            elif performance["scope"] == "full":
                raise ValueError("full performance requires the complete performance inventory")
    record["performance"] = performance
    paths = list(dict.fromkeys([item["path"] for item in record["artifacts"]] + paths))
    record["artifacts"] = [artifact_identity(path) for path in paths]


def _update_restore_point(state, args):
    last = state.get("safe_restore_point")
    rechecked = any(
        event.get("kind") == "stage"
        and event.get("stage") == args.stage
        and event.get("status") == "complete"
        for event in state.get("events", [])
    )
    if not rechecked or state.get("stages", {}).get(last, {}).get("status") != "complete":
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


def _complete_record(
    record: dict,
    state: dict,
    args: argparse.Namespace,
    timestamp: str,
    has_performance: bool,
) -> None:
    _record_completion(record, state, args, timestamp)
    record.pop("reason", None)
    record.pop("invalidated_at", None)
    if args.stage in ("phase.implementation", "phase.integration"):
        record["checked_functional"] = getattr(args, "checked_functional", False)
    manifest = read_manifest(Path(state["manifest"]["path"]))
    search_round = "search_policy" in state and re.fullmatch(
        rf"{search_policy.ROUND}\.complete", args.stage
    )
    _record_performance(record, state, args, manifest, has_performance, search_round)
    _update_restore_point(state, args)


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


def _check_schedule_mark(args, state, manifest, manifest_path, schedule_kind):
    from validate_schedule_contract import policy_enabled

    if not schedule_kind or not policy_enabled(manifest):
        return
    if args.status == "skipped":
        raise ValueError("schedule handoff/acceptance cannot be skipped")
    runtime_active = schedule_kind == "runtime" and args.status in ("in_progress", "complete")
    if runtime_active and not args.stage.endswith(".complete"):
        implementation_start = args.stage == "phase.implementation" and args.status == "in_progress"
        if not implementation_start:
            check_schedule_handoff(args.stage, state, manifest_path)
    if args.status == "complete":
        selected = args.selected_candidate if schedule_kind == "runtime" else None
        args.artifact = check_schedule_artifacts(
            schedule_kind, args.artifact or [], manifest_path, selected
        )
    if schedule_kind == "runtime" and args.status == "complete":
        check_runtime_handoff(args.stage, args.artifact, state)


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
    _check_schedule_mark(args, state, manifest, manifest_path, schedule_kind)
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
        state = _active_state(state_path)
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
        state = _active_state(state_path)
        precision = state.setdefault("precision", {})
        kind = "diagnosis" if args.kind == "diagnosis" else "progress"
        payload = progress_payload(args)
        _apply_hypotheses(args, precision)
        if args.next_action:
            precision["next_action"] = args.next_action
            state["next_action"] = args.next_action
        _record_classification(args, precision)
        append_event(state, kind, **payload)
        commit(state_path, state, refresh=False)
    emit(json.dumps({"status": "recorded", "kind": kind}, ensure_ascii=False))
    return 0


def _decision_guard(args, previous_terminal, closed):
    if args.reopen and (args.awaiting or not closed):
        raise ValueError("--reopen requires a closed run and --decision")
    if not args.awaiting and not (args.decision or "").strip():
        raise ValueError("expected a non-empty decision")
    if closed and not (args.reopen or args.performance_standard):
        raise ValueError(
            f"workflow is {previous_terminal['status']}; use --reopen with authorization"
        )


def _apply_operator_decision(state, args, previous_terminal, closed):
    operator = state.setdefault("operator", {})
    if args.awaiting:
        operator.update({"awaiting": True, "question": args.question, "requested_at": utc_now()})
        message = args.question
    else:
        operator.update({"awaiting": False, "last_decision": args.decision, "resolved_at": utc_now()})
        operator.pop("question", None)
        message = args.decision
        if previous_terminal and (not closed or args.reopen):
            state.pop("terminal")
    if args.safe_restore_point:
        operator["safe_restore_point"] = args.safe_restore_point
        state["safe_restore_point"] = args.safe_restore_point
    return message


def _apply_performance_changes(state, args):
    changes = getattr(args, "performance_standard", None) or {}
    if not isinstance(changes, dict):
        raise ValueError("--performance-standard expects a JSON object")
    if not changes:
        return changes
    if args.awaiting:
        raise ValueError("performance settings need a decision")
    manifest = read_manifest(Path(state["manifest"]["path"]))
    config = manifest["configuration"]
    previous = effective_standard(config, state)
    operator = state.setdefault("operator", {})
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
    return changes


def command_decision(args: argparse.Namespace) -> int:
    if args.awaiting and not args.question:
        raise ValueError("--awaiting requires --question")
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        previous_terminal = state.get("terminal")
        closed = (previous_terminal or {}).get("status") in ("success", "failed")
        _decision_guard(args, previous_terminal, closed)
        message = _apply_operator_decision(state, args, previous_terminal, closed)
        changes = _apply_performance_changes(state, args)
        if closed and "terminal" in state:
            raise ValueError("closed workflow requires a changed objective or --reopen")
        resumed = previous_terminal and "terminal" not in state
        append_event(
            state,
            "decision",
            **({"previous_terminal": previous_terminal} if resumed else {}),
            message=message,
            awaiting=args.awaiting,
            **({"performance_changes": changes} if changes else {}),
        )
        commit(state_path, state)
    emit(json.dumps({"status": "awaiting" if args.awaiting else "resolved"}, ensure_ascii=False))
    return 0


def command_structural_direction(args: argparse.Namespace) -> int:
    """Upsert a structural direction tracked across rounds."""
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = _active_state(state_path)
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
        state = _active_state(state_path)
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
    except (OSError, RuntimeError, ValueError) as error:
        invalid.append(
            {
                "kind": "artifact",
                "stage": stage,
                "path": artifact["path"],
                "reason": str(error),
            }
        )
        return "artifact_missing"
    if (
        current["sha256"] != artifact.get("sha256")
        or current["path"] != artifact["path"]
        or current["kind"] != artifact.get("kind", current["kind"])
    ):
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
) -> dict | None:
    try:
        paths = [a["path"] for a in record.get("artifacts", [])]
        manifest_path = Path(state["manifest"]["path"])
        if record.get("performance"):
            recorded_performance(record)
        if name == "phase.integration":
            # Rebuild the facts even for older states without a stage marker.
            facts = argparse.Namespace(checked_functional=False)
            check_phase_artifacts(
                "integration", paths, manifest_path, state=state, registration=facts
            )
            record["checked_functional"] = facts.checked_functional
            return facts.summaries
        kind = schedule_stage_kind(name, search="search_policy" in state, paths=paths)
        if kind:
            check_schedule_artifacts(kind, paths, manifest_path)
            if kind == "runtime" and "schedule_policy" in state:
                check_runtime_handoff(name, paths, state)
    except (ValueError, KeyError, TypeError, OSError) as error:
        invalid.append({"kind": "effect_evidence", "stage": name, "reason": str(error)})
        record.update(
            {
                "status": "invalid",
                "reason": "effect_evidence_changed",
                "invalidated_at": utc_now(),
            }
        )
    return None


def _verify_stage_records(
    state: dict, invalid: list[dict], warnings: list[dict]
) -> dict:
    summaries = {}
    # Only standalone diagnosis checkpoints belonging to a discarded trial are
    # advisory. A second reference from any formal gate is still checked there.
    diagnostics = set()
    outcomes = {
        "implementation_failed",
        "precision_failed",
        "screened",
        "evidence_invalid",
    }
    for event in state.get("events", []):
        if event.get("kind") != "search_result" or event.get("anchor"):
            continue
        result = event.get("result", {})
        if not result.get("scheme_id") or result.get("outcome") not in outcomes:
            continue
        diagnostics.add(f"{event['round']}.diagnosis.{result['scheme_id']}")
    for name, record in state.get("stages", {}).items():
        if _needs_recheck(record):
            invalid.append(
                {
                    "kind": "checkpoint",
                    "stage": name,
                    "reason": record.get("reason", "invalid"),
                }
            )
            continue
        if record.get("status") != "complete":
            continue
        if name in diagnostics and not record.get("performance"):
            _verify_stage_artifacts(name, dict(record), warnings)
            continue
        _verify_stage_artifacts(name, record, invalid)
        if record["status"] == "complete":
            delivery = _verify_stage_evidence(state, name, record, invalid)
            if delivery is not None:
                summaries = delivery
    return summaries


def _verify_receipts(
    state: dict, warnings: list[dict], reason=None
) -> tuple[list[dict], dict]:
    """Return errors and the integrated measurements from this verification pass."""
    invalid = []
    path = Path(state["manifest"]["path"])
    try:
        if artifact_identity(path) != state["manifest"]:
            raise ValueError("run manifest changed")
        manifest = read_manifest(path)
        validate_frozen_settings(state, manifest)
    except (OSError, KeyError, TypeError, ValueError) as error:
        return [{"kind": "manifest", "path": str(path), "reason": str(error)}], {}
    summaries = _verify_stage_records(state, invalid, warnings)
    invalid.extend(search_policy.verify(state))
    # A broken verdict remains invalid for a convergence claim. A normal
    # delivery has its own measurements, independent of the old verdict.
    reason = reason or state.get("terminal", {}).get("reason_code")
    advisory = reason and reason not in case_ledger.CONVERGENCE_REASON_CODES
    issues = warnings if advisory else invalid
    for case_id in _stale_converged_verdicts(state):
        issues.append({"kind": "case_verdict", "case_id": case_id})
    _recompute_case_ledger(state, manifest)
    return invalid, summaries


def _invalidate_delivery(state: dict, invalid: list[dict]) -> None:
    """Withdraw the live success while retaining the exact historical decision."""
    terminal = state.get("terminal", {})
    withdrawn = terminal.get("status") == "success" or (
        terminal.get("reason_code") in case_ledger.CONVERGENCE_REASON_CODES
    )
    if withdrawn:
        state.pop("terminal")
    # Recovery can only start from a complete checkpoint preceding the loss.
    if any(_needs_recheck(row) for row in state.get("stages", {}).values()):
        safe = "inputs_frozen"
        for name, record in _completed_in_order(state):
            if _needs_recheck(record):
                break
            if record.get("status") == "complete":
                safe = name
        state["safe_restore_point"] = safe
        state.setdefault("operator", {})["safe_restore_point"] = safe
    append_event(
        state,
        "verification",
        message="state verification failed",
        invalid=invalid,
        next_action="正式证据待复核，请修复并重新验收失效的保存点",
        **({"previous_terminal": terminal} if withdrawn else {}),
    )


def _save_without_manifest(state_path: Path, state: dict) -> None:
    """Persist the failure without loading untrusted settings for the report."""
    state.pop("report_snapshot", None)
    state["updated_at"] = utc_now()
    atomic_json(state_path, state)
    status = state.get("terminal", {}).get("status", "invalid")
    atomic_text(
        state_path.parent / "性能调优报告.md",
        f"# 性能调优报告\n\n任务状态 `{status}`。清单失效，原结论待复核。恢复冻结清单后重新运行 verify。\n",
    )


def _record_invalid(state_path: Path, state: dict, invalid: list[dict]) -> None:
    _invalidate_delivery(state, invalid)
    if any(item["kind"] == "manifest" for item in invalid):
        _save_without_manifest(state_path, state)
    else:
        commit(state_path, state)


def command_verify(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        warnings = list(experiments.verify(state))
        invalid, summaries = _verify_receipts(state, warnings)
        if not invalid and state.get("terminal", {}).get("status") == "success":
            try:
                experiments.require_settled(state)
                _check_phase_completion(state)
                _record_delivery(
                    state,
                    read_manifest(Path(state["manifest"]["path"])),
                    summaries,
                    state.get("case_convergence"),
                )
            except (OSError, KeyError, TypeError, ValueError) as error:
                invalid.append({"kind": "delivery", "reason": str(error)})
        if invalid:
            _record_invalid(state_path, state, invalid)
        else:
            commit(state_path, state)
    result = {"status": "invalid" if invalid else "valid", "invalid": invalid}
    if warnings:
        result["warnings"] = warnings
    emit(json.dumps(result, ensure_ascii=False))
    return 2 if invalid else 0


def _inspect_collections(manifest: dict[str, Any]) -> dict[str, Any]:
    return {
        name: {key: value[key] for key in ("path", "sha256", "count") if key in value}
        for name, value in manifest["collections"].items()
        if isinstance(value, dict)
    }


_BRIEF_LIMIT = 3


def _brief_text(value):
    if isinstance(value, str) and len(value) > 200:
        return value[:120] + "…" + value[-79:]
    return value


def _brief_fields(record, *keys):
    if record is None:
        return None
    return {key: _brief_text(record[key]) for key in keys if key in record}


def _brief_search(search):
    if search is None:
        return None
    if errors := search.get("errors"):
        # Failed replay leaves the pending count unknown.
        return {
            "next_action": search["next_action"],
            "error_count": len(errors),
            "errors": [_brief_fields(error, *error) for error in errors[:_BRIEF_LIMIT]],
        }
    pending = search["pending_candidates"]
    return {
        **_brief_fields(
            search, "next_action", "anchor", "anchor_decision", "anchor_status"
        ),
        "frontier": _brief_fields(
            search["frontier"], "round", "selected", "ranking_error"
        ),
        "pending_count": len(pending),
        "pending_candidates": [
            _brief_fields(item, "round", "scheme_id") for item in pending[:_BRIEF_LIMIT]
        ],
    }


def _brief_terminal(view, state, unavailable):
    view["operator"] = _brief_fields(view["operator"], "awaiting", "question")
    view["terminal"] = _brief_fields(
        state.get("terminal"),
        "status", "reason_code", "message", "execution_complete",
        "functional_acceptance", "performance_accepted", "target_met",
        "implementation", "evidence",
    )
    view["next_action"] = _brief_text(workflow_report.report_next_action(state))
    view["search"] = _brief_search(view["search"])
    for owner, key, errors in (
        (view["case_convergence"], "evidence_errors", view["case_convergence"].get("evidence_errors")),
        (view, "performance_unavailable", unavailable),
    ):
        if errors:
            owner[key + "_count"] = len(errors)
            owner[key] = _brief_fields(errors, *list(errors)[:_BRIEF_LIMIT])


def _brief_ledger(view):
    ledger = view["case_convergence"]
    ledger["unresolved_count"] = len(ledger["unresolved"])
    ledger["unresolved"] = ledger["unresolved"][:_BRIEF_LIMIT]
    if "targets_error" in ledger:
        ledger["targets_error"] = _brief_text(ledger["targets_error"])


def _brief_inspect(view, state_path, state, unavailable):
    """Project the same decisions as inspect, without copying histories or receipts."""
    config = view["configuration"]
    view["configuration"] = {
        "backend": config.get("backend", "ascendc"),
        "tuning_mode": config.get("tuning_mode", "standard"),
        "target_socs": config["target_socs"],
        "optimization_objective": config["optimization_objective"],
    }
    # Only the full view supplies settings suitable for a collection plan.
    view["performance_overview"] = _brief_fields(
        view.pop("performance_standard"),
        "mode",
        "tolerance",
        "aggregation",
        "max_regression_percent",
    )
    view["state"] = str(state_path)
    view["details"] = "Use inspect --state <state> [--stage <key>] without --brief"
    invalid = [
        name
        for name, record in state.get("stages", {}).items()
        if _needs_recheck(record)
    ]
    if invalid:
        view["invalid_stage_count"] = len(invalid)
        view["invalid_stages"] = invalid[:_BRIEF_LIMIT]
    _brief_ledger(view)
    _brief_terminal(view, state, unavailable)


def _inspect_context(state, manifest, args):
    current = state.get("current_stage")
    stages = state.get("stages", {})
    selected = args.stage or ([current] if current else [])
    records = {name: stages.get(name) for name in selected}
    if args.brief:
        return {
            "current_stage": current,
            "stages": {
                name: _brief_fields(record, "status", "reason", "outcome")
                for name, record in records.items()
            },
        }
    events = [
        event for event in state.get("events", []) if event.get("stage") in records
    ]
    return {
        "inputs": manifest["inputs"],
        "collections": _inspect_collections(manifest),
        "current_stage": current,
        "stage_statuses": {
            name: record.get("status") for name, record in stages.items()
        },
        "stages": records,
        "recent_events": events[-args.recent:] if args.recent else [],
    }


def command_inspect(args: argparse.Namespace) -> int:
    """Read a bounded stage view; no state writes or completion inference."""
    if args.recent < 0:
        raise ValueError("--recent must be non-negative")
    state_path = args.state.resolve()
    state = read_json(state_path)
    manifest_id = state["manifest"]
    if file_sha(Path(manifest_id["path"])) != manifest_id["sha256"]:
        raise ValueError("stale_inputs: run_manifest_changed")
    manifest = read_manifest(Path(manifest_id["path"]))
    standard = effective_standard(manifest["configuration"], state)
    performance = (
        performance_view(state, manifest) if uses_original_baseline(manifest) else None
    )
    view = {
        "manifest": manifest_id,
        "configuration": {
            **manifest["configuration"],
            "optimization_objective": standard["objective"],
            "performance_standard": standard,
        },
        "performance_standard": standard,
        "best_performance": (
            workflow_report.best_performance(*performance) if performance else None
        ),
        **_inspect_context(state, manifest, args),
        "operator": state.get("operator"),
        "terminal": state.get("terminal"),
        "search": search_policy.view(state),
        "case_convergence": case_ledger.inspect_view(state.get("case_convergence")),
        "safe_restore_point": state.get("safe_restore_point"),
        "verification": (
            "manifest_sha_only; use verify for saved artifacts "
            "and stage gates for evidence ownership"
        ),
    }
    trials = experiments.view(state, brief=args.brief)
    if any(trials["counts"].values()):
        view["experiments"] = trials
    if args.brief:
        _brief_inspect(view, state_path, state, performance[2] if performance else {})
    emit(json.dumps(view, ensure_ascii=False))
    return 0


def command_render(args: argparse.Namespace) -> int:
    state_path = args.state.resolve()
    with state_lock(state_path):
        state = read_json(state_path)
        atomic_text(
            (
                args.output.resolve()
                if args.output
                else state_path.parent / "性能调优报告.md"
            ),
            report_text(state),
        )
    emit(json.dumps({"status": "rendered"}, ensure_ascii=False))
    return 0


def _check_phase_completion(state: dict) -> None:
    """Called after _verify_receipts has verified all registered dependencies."""
    manifest_path = Path(state["manifest"]["path"])
    manifest = read_manifest(manifest_path)
    _check_strict_finish(state, manifest, manifest_path)
    for phase in PHASES:
        if (
            state.get("stages", {}).get(f"phase.{phase}", {}).get("status")
            != "complete"
        ):
            raise ValueError(f"required phase is incomplete: {phase}")


def _stage_source(record):
    """Report the identity captured by this stage, without inferring equivalence."""
    version = (record.get("strict_precision") or {}).get("implementation")
    for ref in record.get("artifacts", []):
        path = Path(ref["path"])
        if path.name == "merge-equivalence.json":
            merge = read_json(path)
            if isinstance(merge, dict) and isinstance(merge.get("ff_check"), dict):
                version = merge["ff_check"].get("merged") or version
        if path.name == "dsl-compile-evidence.json":
            source = read_json(path)["source"]
            git = source.get("git") or {}
            if git.get("head_commit") and not git.get("dirty_files"):
                return git["head_commit"]
            return source.get("sha256")
    return version


def _measured_source(stages, soc, summary):
    """A checkpoint label only describes the timing table it actually measured."""
    labels = set()
    for key in (f"integration.performance.{soc}", "final.performance"):
        stage = stages.get(key, {})
        perf = stage.get("performance")
        if not perf or stage.get("status") != "complete" or perf["scope"] != "full":
            continue
        measured = read_json(Path(perf["cumulative_summary"]))
        if measured["candidate_path"] == summary.get("candidate_path"):
            labels.add(
                (perf.get("candidate_source") or {}).get("commit")
                or perf["selected_candidate"]
            )
    return next(iter(labels)) if len(labels) == 1 else None


def _delivery_identity(state, terminal, summaries):
    stages = state["stages"]
    integration = stages["phase.integration"]
    checked = integration.get("checked_functional")
    prior = stages.get("phase.implementation", {})
    functional = integration if checked else prior
    delivery = _stage_source(integration)
    measured = {soc: _measured_source(stages, soc, row) for soc, row in summaries.items()}
    terminal.update(
        implementation=delivery,
        functional_acceptance="verified" if checked else None,
        evidence={
            "functional": _stage_source(functional) if functional.get("checked_functional") else None,
            "performance": measured,
            "delivery": delivery,
        },
        target_met=None,
    )
    return integration, delivery, measured


def _delivery_acceptance(terminal, integration, summaries, config):
    complete = (
        integration.get("status") == "complete"
        and bool(summaries)
        and set(summaries) == set(config["target_socs"])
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
    )
    return complete, scores, accepted


def _delivery_target(terminal, objective, scores):
    import operator

    compare = {"ge": operator.ge, "le": operator.le, "eq": operator.eq}[objective["comparison"]]
    if objective.get("scope") == "per_case":
        rows = terminal["delivery_cases"]
        if rows and all(row["target_us"] is not None for row in rows):
            ratio = objective["metric"] in ("speedup", "case_gpu_npu_ratio")
            terminal["target_met"] = all(
                compare(-row["gap_us"] if ratio else row["gap_us"], 0) for row in rows
            )
    elif objective.get("scope") == "aggregate" and objective["metric"] in (
        "speedup", "geomean_speedup", "mean_speedup", "min_speedup"
    ):
        terminal["target_met"] = all(
            compare(value, float(objective["value"])) for value in scores.values()
        )


def _record_delivery(state, manifest, summaries, ledger=None):
    """Keep evidence owners distinct. Only the Agent judges cross-version reuse."""
    terminal = state["terminal"]
    config = manifest["configuration"]
    integration, delivery, measured = _delivery_identity(state, terminal, summaries)
    if not uses_original_baseline(manifest):
        return
    complete, scores, accepted = _delivery_acceptance(terminal, integration, summaries, config)
    objective = effective_standard(config, state)["objective"]
    if objective.get("scope") == "per_case":
        terminal["delivery_cases"] = case_ledger.delivery_cases(ledger, summaries, objective)
    if complete and delivery and any(identity != delivery for identity in measured.values()):
        terminal["performance_accepted"] = None
        return
    if not accepted or objective.get("mode") != "target":
        return
    _delivery_target(terminal, objective, scores)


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
        "execution_complete": args.status == "success",
        "functional_acceptance": None,
        "performance_accepted": None,
        "target_met": None,
        "implementation": None,
    }
    if args.status == "success":
        _record_delivery(
            state, read_manifest(Path(state["manifest"]["path"])), summaries, ledger
        )
    summary = case_ledger.terminal_summary(ledger) if ledger else None
    if summary and (summary["unresolved_count"] or summary.get("targets_error")):
        state["terminal"]["case_convergence"] = summary
    if args.status == "awaiting_operator":
        state.setdefault("operator", {})["awaiting"] = True


def _finish_verification(state_path, state, args, previous, claiming):
    before = state.get("experiment_warnings", [])
    warnings = list(experiments.verify(state))
    summaries = {}
    if claiming:
        experiments.require_settled(state)
        invalid, summaries = _verify_receipts(state, warnings, args.reason_code)
        if invalid:
            if previous:
                _record_invalid(state_path, state, invalid)
            raise ValueError(f"artifact changed or invalid; verify before finishing: {invalid}")
    return before, warnings, summaries


def _finish_manifest(state_path, state, args, previous, claiming):
    try:
        has_manifest = artifact_identity(state["manifest"]["path"]) == state["manifest"]
    except (OSError, ValueError):
        has_manifest = False
    if claiming and not has_manifest:
        raise ValueError("run manifest changed during finish")
    try:
        if args.status == "success":
            _check_phase_completion(state)
        ledger = state.get("case_convergence")
        if has_manifest and not claiming:
            ledger = _recompute_case_ledger(state, read_manifest(Path(state["manifest"]["path"])))
        return has_manifest, ledger
    except (KeyError, TypeError, ValueError, OSError) as error:
        if previous and claiming:
            _record_invalid(state_path, state, [{"kind": "delivery", "reason": str(error)}])
        raise ValueError(str(error)) from error


def _finish_persist(state_path, state, args, previous, before, has_manifest, ledger, summaries):
    if not previous:
        _record_terminal(state, args, ledger, summaries)
        append_event(state, "finish", message=args.message, status=args.status)
        if has_manifest:
            commit(state_path, state)
        else:
            _save_without_manifest(state_path, state)
        return
    if before == state.get("experiment_warnings", []):
        return
    stored = read_json(state_path)
    if state.get("experiment_warnings"):
        stored["experiment_warnings"] = state["experiment_warnings"]
    else:
        stored.pop("experiment_warnings", None)
    commit(state_path, stored)


def _finish_locked(state_path, args):
    state = read_json(state_path)
    previous = state.get("terminal")
    if previous and any(previous.get(k) != getattr(args, k) for k in ("status", "reason_code", "message")):
        raise ValueError(f"workflow is {previous['status']}; cannot overwrite the terminal decision")
    claiming = args.status == "success" or args.reason_code in case_ledger.CONVERGENCE_REASON_CODES
    if claiming and state.get("operator", {}).get("awaiting") and not previous:
        raise ValueError("awaiting_operator: resolve the pending decision before finishing")
    before, warnings, summaries = _finish_verification(state_path, state, args, previous, claiming)
    has_manifest, ledger = _finish_manifest(state_path, state, args, previous, claiming)
    _finish_persist(state_path, state, args, previous, before, has_manifest, ledger, summaries)
    return state, warnings


def command_finish(args: argparse.Namespace) -> int:
    if args.status in ("failed", "blocked") and args.reason_code in (
        "known_baseline_failure", "candidate_precision_regression"
    ):
        raise ValueError(
            "a known baseline failure or one candidate regression cannot terminate the workflow; "
            "record conditional_pass or eliminate that candidate"
        )
    state_path = args.state.resolve()
    with state_lock(state_path):
        state, warnings = _finish_locked(state_path, args)
    result = {"status": args.status, "report": str(state_path.parent / "性能调优报告.md")}
    if warnings:
        result["warnings"] = warnings
    emit(json.dumps(result, ensure_ascii=False))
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
