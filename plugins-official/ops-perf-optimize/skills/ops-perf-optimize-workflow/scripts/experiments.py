# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Record asynchronous screening experiments separately from formal search decisions."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from cli_output import emit
from git_tree import (
    GitError,
    commit_identity,
    git_show_bytes,
    registered_workspace,
    run_git,
)

_TIMES = {
    "experiment_start": "started_at",
    "experiment_cancel": "cancelled_at",
    "experiment_finish": "finished_at",
}
_PROTECTED = re.compile(
    r"(?:^|[/_.-])(?:tests?|testcases?|cases?|goldens?|thresholds?|tolerances?"
    r"|checkers?|comparators?|conftest)(?:$|[/_.-])",
    re.IGNORECASE,
)


def _digest(path):
    # A directory, FIFO or redirected path must never be hashed as a receipt.
    from workflow_state import file_sha

    try:
        resolved = Path(path).resolve(strict=True)
        if str(resolved) != path:
            return None, "path_changed"
        if not resolved.is_file():
            return None, "not_a_file"
        return file_sha(resolved), None
    except FileNotFoundError:
        return None, "missing"
    except (OSError, RuntimeError, ValueError):
        return None, "unreadable"


def _verify_item(event, item, cache):
    ref = item if isinstance(item, dict) else {}
    path = ref.get("path")
    if not isinstance(path, str) or ref.get("kind") != "file":
        reason = "invalid_receipt"
    else:
        if path not in cache:
            cache[path] = _digest(path)
        digest, reason = cache[path]
        if not reason and digest != ref.get("sha256"):
            reason = "digest_changed"
    if not reason:
        return None
    return {
        "kind": "experiment_evidence",
        "id": event["id"],
        "path": path,
        "reason": reason,
    }


def _verify_event(event, cache):
    evidence = event.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        evidence = [None]
    warnings = []
    for item in evidence:
        warning = _verify_item(event, item, cache)
        if warning:
            warnings.append(warning)
    return warnings


def verify(state):
    """Recheck screening files independently of formal gates and preserve receipts."""
    warnings = []
    cache = {}
    for event in state.get("events", []):
        if event.get("kind") == "experiment_finish":
            warnings.extend(_verify_event(event, cache))
    if warnings:
        state["experiment_warnings"] = warnings
    else:
        state.pop("experiment_warnings", None)
    return warnings


def view(state, brief=False):
    """Fold receipts by immutable experiment ID without consulting mutable checkouts."""
    records = {}
    for event in state.get("events", []):
        time_key = _TIMES.get(event.get("kind"))
        if time_key:
            item = records.setdefault(event["id"], {})
            if brief:
                item["status"] = event["status"]
            else:
                item.update({k: v for k, v in event.items() if k not in ("at", "kind")})
                item[time_key] = event["at"]
    errors = {}
    for warning in state.get("experiment_warnings", []):
        errors.setdefault(warning["id"], []).append(warning)
    counts = dict.fromkeys(("running", "finished", "cancelled", "diagnostic"), 0)
    running = []
    for key, item in records.items():
        if key in errors:
            if item["status"] == "finished":
                item.update(status="diagnostic", diagnostic_reason="invalid_evidence")
            if not brief:
                item["evidence_errors"] = errors[key]
        counts[item["status"]] += 1
        if item["status"] == "running":
            running.append(key)
    result = {"counts": counts, "running": running[:3] if brief else running}
    if errors:
        result["invalid_evidence_count"] = len(errors)
        result["invalid_evidence"] = list(errors)[:3] if brief else list(errors)
    if not brief:
        result["records"] = records
    return result


def require_settled(state):
    """Call under the state lock before claiming completion or convergence."""
    pending = view(state)["running"]
    if pending:
        raise ValueError(f"running experiments: {', '.join(pending)}")


def suspended(state):
    """Return the reason that blocks new activity, including a pending decision."""
    if state.get("terminal"):
        return state["terminal"]["status"]
    if state.get("operator", {}).get("awaiting"):
        return "awaiting_operator"
    return None


def _parent(state, manifest):
    # Plans pin their sources even when exploration resumes from an older result.
    for event in reversed(state["events"]):
        if event.get("kind") == "search_result" and event.get("anchor"):
            return event["anchor"]
        if event.get("kind") == "search_plan" and event.get("sources"):
            return event["sources"][0]
    code = manifest["inputs"].get("code", {})
    if code.get("git"):
        return {"commit": code["git"]["head_commit"], "tree": code["sha256"]}
    return {"sha256": code.get("sha256", state["manifest"]["sha256"])}


def _workspace(manifest, run, requested, allow):
    inputs = manifest["inputs"]
    if not allow and not requested and "workspace" not in inputs:
        return None, None
    info = registered_workspace(manifest) if "workspace" in inputs else {}
    primary = Path(info.get("path", run / "worktree"))
    prefix = Path(info.get("code_dir", primary)).relative_to(primary)
    root = (requested or primary).resolve()
    if not inputs.get("code", {}).get("git"):
        raise ValueError("editable experiments require a frozen Git source")
    original = Path(info.get("original_dir", inputs["code"]["path"])).resolve()
    isolated = info.get("workspace_kind") == "isolated" and root == primary
    if not isolated and (run not in root.parents or original.is_relative_to(root)):
        raise ValueError("experiment workspace must be an isolated checkout in the run")
    return root, prefix


def _source(path):
    from validate_source_isolation import BUILD_NAMES, CODE_SUFFIXES

    return path.suffix.lower() in CODE_SUFFIXES or path.name in BUILD_NAMES


def _build_product(path):
    # Detached worktrees need not inherit the primary worktree's excludes.
    from git_workspace import ARTIFACT_EXCLUDE_PATTERNS

    return any(
        pattern[:-1] in path.parts if pattern.endswith("/") else path.match(pattern)
        for pattern in ARTIFACT_EXCLUDE_PATTERNS[1:]
    )


def _target(code_dir, name):
    from validate_implementation_conformance import is_public_contract_path
    from validate_source_isolation import IGNORED_DIRS

    path = Path(name)
    target = code_dir / path
    if not path.parts or path.is_absolute() or path.as_posix() != name:
        raise ValueError(f"protected or invalid experiment target: {name}")
    if ".." in path.parts or IGNORED_DIRS.intersection(path.parts):
        raise ValueError(f"protected or invalid experiment target: {name}")
    if is_public_contract_path(name) or _PROTECTED.search(name):
        raise ValueError(f"protected or invalid experiment target: {name}")
    if _build_product(path):
        raise ValueError(f"protected or invalid experiment target: {name}")
    if target.resolve() != target or (target.is_file() and target.stat().st_nlink != 1):
        raise ValueError(f"experiment target is not an isolated file: {name}")
    if not target.is_dir() and not _source(path):
        raise ValueError(f"expected an implementation file or directory: {name}")
    if target.exists() and not target.is_file() and not target.is_dir():
        raise ValueError(f"experiment target is not an isolated file: {name}")
    return target


def _directories(root, prefix, allowed):
    from validate_source_isolation import source_files

    result = []
    for name in allowed:
        target = _target(root / prefix, name)
        if target.is_dir():
            source_files(target)  # Reject links before authorizing directory writes.
            result.append(name)
    return result


def _snapshot(root, prefix, scope):
    """Check the whole checkout, fingerprint only authorized edits relative to HEAD."""
    if root is None:
        return {}

    from validate_implementation_conformance import python_signatures_from_text
    from validate_source_isolation import IGNORED_DIRS
    from workflow_state import file_sha

    if Path(run_git(root, "rev-parse", "--show-toplevel").strip()) != root:
        raise ValueError("experiment workspace must be a Git checkout root")
    code_dir = root / prefix
    directories = {code_dir / name for name in scope["directories"]}
    files = {code_dir / name for name in scope["allow"]} - directories
    # -z and --no-renames expose both sides literally, including whitespace.
    changes = run_git(
        root,
        "--no-optional-locks",
        "status",
        "--porcelain",
        "--no-renames",
        "--untracked-files=all",
        "--ignored",
        "-z",
    )
    result = {}
    for entry in changes.split("\0")[:-1]:
        status, relative = entry[:2], entry[3:]
        target = root / relative
        if status in ("??", "!!") and _build_product(Path(relative)):
            continue
        if status == "!!" and (
            IGNORED_DIRS.intersection(Path(relative).parts)
            or not (_source(target) or _PROTECTED.search(relative))
        ):
            continue
        if target not in files and not directories.intersection(target.parents):
            raise ValueError(f"changes outside experiment scope: {relative}")
        name = target.relative_to(code_dir).as_posix()
        if not _target(code_dir, name).is_file() or "D" in status:
            raise ValueError(f"deleted or invalid experiment source: {name}")
        if status[0] not in "A?!" and target.suffix == ".py":
            try:
                before = python_signatures_from_text(
                    git_show_bytes(root, "HEAD", relative).decode()
                )
                after = python_signatures_from_text(target.read_text(encoding="utf-8"))
            except SyntaxError as error:
                raise ValueError(
                    f"cannot check Python public signatures: {name}"
                ) from error
            if any(after.get(k) != v for k, v in before.items()):
                raise ValueError(f"public Python signature changed: {name}")
        result[name] = file_sha(target)
    return result


def _request(args, root):
    from workflow_state import artifact_identity

    if args.action == "start":
        return {
            "workspace": str(root) if root else None,
            "allow": sorted(set(args.allow)),
            "change": args.change,
            "conditions": args.conditions,
        }
    if args.action == "cancel":
        return {"cancel_reason": args.reason}
    if args.elapsed_s is not None and (
        not math.isfinite(args.elapsed_s) or args.elapsed_s < 0
    ):
        raise ValueError("--elapsed-s must be finite and non-negative")
    if any(not path.is_file() for path in args.evidence):
        raise ValueError("experiment evidence must be an existing file")
    return {
        "observation": args.observation,
        "evidence": [artifact_identity(path) for path in args.evidence],
        "measured_s": args.elapsed_s,
    }


def _result(old, state, manifest, run):
    # A cancelled checkout may already be assigned to someone else.
    if old["status"] == "cancelled":
        return {"status": "diagnostic", "diagnostic_reason": "cancelled"}
    reason = suspended(state)
    if reason:
        return {"status": "diagnostic", "diagnostic_reason": f"workflow_{reason}"}
    if old.get("manifest_sha256") != state["manifest"]["sha256"]:
        return {"status": "diagnostic", "diagnostic_reason": "stale_inputs"}
    stale = {"status": "diagnostic", "diagnostic_reason": "stale_parent"}
    if old["parent"] != _parent(state, manifest):
        return stale
    if not old["workspace"]:
        return {"status": "finished"}
    root, prefix = _workspace(manifest, run, Path(old["workspace"]), old["allow"])
    if str(root) != old["workspace"] or commit_identity(root) != old["parent"]:
        return stale
    if _directories(root, prefix, old["allow"]) != old["directories"]:
        raise ValueError("experiment file/directory scope changed")
    return {"status": "finished", "after": _snapshot(root, prefix, old)}


def _start_payload(args, state, manifest, run, old, records):
    reason = suspended(state)
    if not old and reason:
        raise ValueError(f"cannot start an experiment while workflow is {reason}")
    root, prefix = _workspace(manifest, run, args.workspace, args.allow)
    parent = old["parent"] if old else _parent(state, manifest)
    if args.parent and args.parent != parent.get("commit", parent.get("sha256")):
        raise ValueError("experiment parent differs from expected version")
    payload = _request(args, root)
    if old and _TIMES["experiment_start"] in old:
        return payload
    for item in records.values():
        if item["status"] != "running" or item["workspace"] != payload["workspace"]:
            continue
        if item["allow"] or payload["allow"]:
            raise ValueError(f"workspace in use by experiment: {item['id']}")
    if root and commit_identity(root) != parent:
        raise ValueError("experiment parent differs from current anchor or checkout")
    payload["directories"] = _directories(root, prefix, payload["allow"])
    payload.update(
        status="running",
        parent=parent,
        before=_snapshot(root, prefix, payload),
        manifest_sha256=state["manifest"]["sha256"],
    )
    return payload


def _finish_payload(args, state, manifest, run, old):
    from workflow_state import parse_time, utc_now

    payload = _request(args, None)
    payload.update(_result(old, state, manifest, run))
    elapsed = (parse_time(utc_now()) - parse_time(old["started_at"])).total_seconds()
    payload["elapsed_s"] = elapsed if args.elapsed_s is None else args.elapsed_s
    return payload


def _cancel_payload(args, old):
    if old["status"] != "running":
        raise ValueError("cannot cancel a finished experiment")
    payload = _request(args, None)
    payload["status"] = "cancelled"
    return payload


def _reuse_record(old, args, kind, payload):
    if not old or _TIMES[kind] not in old:
        return None
    if any(old[k] != v for k, v in payload.items()):
        raise ValueError(f"conflicting {args.action} for experiment: {args.id}")
    return old


def _record(args, state, manifest, run):
    from workflow_state import append_event

    records = view(state)["records"]
    old = records.get(args.id)
    if not old and args.action != "start":
        raise ValueError(f"unknown experiment: {args.id}")
    kind = f"experiment_{args.action}"
    if old and _TIMES[kind] in old and args.action != "start":
        reused = _reuse_record(old, args, kind, _request(args, None))
        if reused is not None:
            return reused, False
    if args.action == "start":
        payload = _start_payload(args, state, manifest, run, old, records)
    elif args.action == "cancel":
        payload = _cancel_payload(args, old)
    else:
        payload = _finish_payload(args, state, manifest, run, old)
    reused = _reuse_record(old, args, kind, payload)
    if reused is not None:
        return reused, False
    append_event(state, kind, id=args.id, **payload)
    return {**(old or {}), **payload}, True


def command(args):
    import workflow_state as ws

    state_path = args.state.resolve()
    with ws.state_lock(state_path):
        state = ws.read_json(state_path)
        path = Path(state["manifest"]["path"])
        if ws.artifact_identity(path) != state["manifest"]:
            raise ValueError("stale_inputs: run_manifest_changed")
        manifest = ws.read_manifest(path)
        ws.validate_frozen_settings(state, manifest)
        try:
            record, changed = _record(args, state, manifest, state_path.parent)
        except (GitError, OSError) as error:
            raise ValueError(str(error)) from error
        if changed:
            ws.commit(state_path, state, refresh=False)
    keys = ("status", "parent", "diagnostic_reason", "elapsed_s")
    result = {k: record[k] for k in keys if k in record}
    emit(json.dumps({"id": args.id, **result}, ensure_ascii=False))
    return 0


def add_parser(subparsers):
    def text(value):
        if not value.strip():
            raise ValueError("expected nonempty text")
        return value.strip()

    experiment = subparsers.add_parser("experiment", help="record screening only")
    actions = experiment.add_subparsers(dest="action", required=True)
    for name in ("start", "finish", "cancel"):
        action = actions.add_parser(name)
        action.set_defaults(func=command)
        action.add_argument("--state", type=Path, required=True)
        action.add_argument("--id", type=text, required=True)
        if name == "start":
            action.add_argument(
                "--workspace", type=Path, help="isolated Git checkout root"
            )
            action.add_argument(
                "--parent", type=text, help="expected full commit or input SHA"
            )
            action.add_argument(
                "--allow",
                action="append",
                default=[],
                type=lambda p: p.rstrip("/"),
                help="editable file or directory relative to code_dir (omit for read-only)",
            )
            action.add_argument("--change", type=text, required=True)
            action.add_argument("--conditions", type=text, required=True)
        elif name == "finish":
            action.add_argument("--observation", type=text, required=True)
            action.add_argument("--evidence", type=Path, required=True, action="append")
            action.add_argument(
                "--elapsed-s", type=float, help="actual seconds, defaults to wall time"
            )
        else:
            action.add_argument("--reason", type=text, required=True)
