# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Reconcile OpenCode projections with observed delegations, without model calls."""

import shutil
import hashlib
import json
import os
from pathlib import Path
from importlib import metadata
import re
import subprocess

from .history import collect, valid_session
from .snapshots import capture, verify
from .store import (
    HOOK,
    PLUGIN,
    STATE,
    claim_file,
    digest,
    encode,
    lines,
    load,
    locked,
    now,
    private,
    write,
)
from .report import review


def opencode_path():
    path = shutil.which("opencode")
    if not path:
        raise FileNotFoundError("opencode")
    return os.path.abspath(path)


def export_session(sid):
    if not valid_session(sid):
        raise ValueError("invalid session ID")
    result = subprocess.run(
        [opencode_path(), "session", "export", "--standalone", sid],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=45,
        check=True,
        env=dict(os.environ, CANNBOT_MK_ARCHIVE_READER="1"),
    )
    doc = json.loads(result.stdout)
    location = doc["info"].get("location") or {}
    if (
        location.get("directory")
        and Path(location["directory"]).resolve() != Path.cwd()
    ):
        raise ValueError("session belongs to another project")
    return doc


def orchestrator_version():
    """Read the version of this source checkout or its OpenCode installation."""
    manifest = PLUGIN / ".claude-plugin/plugin.json"
    try:
        if manifest.is_file():
            return json.loads(manifest.read_text("utf-8")).get("version")
        registry = load(Path(".opencode/cannbot-plugin.json"), {})
        return next(
            (
                p.get("pluginVersion")
                for p in registry.get("plugins", [])
                if isinstance(p, dict) and p.get("plugin") == PLUGIN.name
            ),
            None,
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def environment():
    try:
        host = subprocess.check_output(
            [opencode_path(), "--version"],
            stderr=subprocess.DEVNULL,
            timeout=5,
            text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        host = None
    skills = {}
    for name in (
        "ascend-mega-kernel-design",
        "kernel-swimlane",
        "cannbot-dsl-best-practice",
        "cannbot-dsl-env-check",
        "ops-profiling",
    ):
        source = Path(".agents/skills") / name / "SKILL.md"
        if source.is_file():
            version = re.search(
                r'(?m)^\s*version:\s*["\x27]?([\w.-]+)',
                source.read_text("utf-8")[:1500],
            )
            skills[name] = version[1] if version else None
    try:
        dsl = metadata.version("cannbot-dsl")
    except metadata.PackageNotFoundError:
        dsl = None
    source = hashlib.sha256()
    for script in [
        PLUGIN / "scripts/audit.py",
        *sorted((PLUGIN / "scripts/auditlib").glob("*.py")),
        PLUGIN / "hooks/opencode/audit.ts",
    ]:
        if script.is_file():
            source.update(hashlib.sha256(script.read_bytes()).digest())
    return dict(
        host=host,
        skills=skills,
        orchestrator=orchestrator_version(),
        cannbot_dsl=dsl,
        collector_sha256=source.hexdigest(),
        live_installed=HOOK.is_file(),
    )


def begin(folder, root, *, expect_live=False, start_message=None):
    manifest = folder / "manifest.json"
    with locked(folder):
        meta = load(manifest)
        if not meta:
            meta = dict(
                schema_version=1,
                run_id=folder.name,
                operator=str(folder.parent.parent),
                root_sessions=[],
                started_at=now(),
                start_message=start_message,
                **environment(),
            )
        wrong_root = (
            start_message and meta["root_sessions"] and meta["root_sessions"] != [root]
        )
        if meta.get("start_message") != start_message or wrong_root:
            raise ValueError("different capture scope for this run")
        if (
            meta["operator"] != str(folder.parent.parent)
            or meta["run_id"] != folder.name
        ):
            raise ValueError("manifest binding mismatch")
        if root not in meta["root_sessions"]:
            meta["root_sessions"].append(root)
        if expect_live and root not in meta.setdefault("live_roots", []):
            meta["live_roots"].append(root)
        meta["ended_at"] = None
        write(manifest, meta)
        write(
            folder / "coverage.json", dict(status="unknown", history_reconciled=False)
        )


def timestamp(row):
    value = row.get("time")
    if isinstance(value, dict):
        value = value.get("created")
    return value if isinstance(value, (float, int)) else 0


def merge_events(folder, additions):
    path = folder / "events.jsonl"
    events = {}
    for row in [*lines(path), *additions]:
        if row["event"] == "dispatch" and row.get("source") != "host":
            key = ("dispatch", row["session"], row["message"], row["call"])
        else:
            key = encode(row)
        events[key] = row
    ordered = sorted(events.values(), key=timestamp)
    write(path, "".join(map(encode, ordered)))
    return ordered


def host_events(root, incoming):
    """Accept metadata only. Never trust arbitrary stdout, paths, or tool content."""
    events = []
    for item in incoming:
        sid = item.get("session")
        if not valid_session(sid) or not isinstance(item.get("time"), (float, int)):
            continue
        name = item.get("event")
        if not isinstance(name, str) or not re.fullmatch(
            r"session\.[\w.-]{1,100}", name
        ):
            continue
        row = dict(event=name, session=sid, time=item["time"], source="host", root=root)
        if valid_session(item.get("parent")):
            row["parent"] = item["parent"]
        for key in ("id", "role"):
            if item.get(key) is not None and re.fullmatch(
                r"[\w.-]{1,128}", str(item[key])
            ):
                row[key] = item[key]
        events.append(row)
    return events


def observe(folder, root, incoming):
    events = host_events(root, incoming)
    with locked(folder):
        if load(folder / "manifest.json")["ended_at"] is not None:
            return
        additions = events + capture(folder.parent.parent, folder)
        if additions:
            merge_events(folder, additions)


def save_messages(path, rows):
    # Host compaction can drop older messages. Never discard an earlier projection.
    records = {m["id"]: m for m in lines(path)}
    for row in rows:
        records[row["id"]] = row
    write(path, "".join(encode(m) for m in sorted(records.values(), key=timestamp)))
    return len(records)


def _merge_calls(row, old):
    # A call can finish after the last checkpoint. Do not replace
    # already completed results with a shorter or truncated export.
    calls = {
        p["id"]: p
        for p in row.get("content", [])
        if p.get("type") == "tool" and p.get("id")
    }
    for j, part in enumerate(old["content"]):
        if part.get("type") != "tool":
            continue
        new = calls.pop(part.get("id"), None)
        if new and part.get("state", {}).get("status") not in (
            "completed",
            "error",
        ):
            old["content"][j] = new
    old["content"].extend(calls.values())


def keep_observed(path, rows):
    """Preserve public history when an export has compacted an existing turn."""
    previous = {m["id"]: m for m in lines(path)}
    for i, row in enumerate(rows):
        old = previous.get(row.get("id"))
        if not old:
            continue
        if (
            old["type"] != row.get("type")
            or timestamp(old) != timestamp(row)
            or row.get("sessionID", path.stem) != path.stem
        ):
            raise ValueError("conflicting message identity")
        if old["type"] == "shell" and old.get("status") == "running":
            continue
        if old["type"] == "assistant":
            if not old.get("content"):
                continue
            _merge_calls(row, old)

        rows[i] = old


def _recover_history(history_only, folder, meta, recovery):
    recovered = []
    if history_only:
        check(folder)
        if meta.get("start_message") != folder.name or len(meta["root_sessions"]) != 1:
            raise ValueError("reconcile requires a bound /audit request")
        if recovery is not None:
            root, incoming = recovery
            if meta["root_sessions"] != [root]:
                raise ValueError("journal belongs to a different session")
            recovered = host_events(root, incoming)
        # A live checkpoint can lack final hashes. Check its snapshot chain
        # before writing anything, never replace it with today's project.
        if not meta.get("ended_at"):
            verify(folder)
        if any(
            f.stem not in meta.get("sessions", {})
            for f in (folder / "sessions").glob("*.jsonl")
        ):
            raise ValueError("unindexed archived session")
    for sid in meta["root_sessions"]:
        if not valid_session(sid) or load(
            claim_file(sid, meta.get("start_message"))
        ) != dict(root=sid, run=folder.name, operator=str(folder.parent.parent)):
            raise ValueError("root session missing or not bound to this run")
    return recovered


def _replay_pending(final, meta, folder):
    # The host may have closed after storing a batch but before Python acknowledged it.
    # Replaying an acknowledged batch is also safe, as event IDs/records are deduplicated.
    if not final or meta.get("start_message"):
        return
    for root in meta["root_sessions"]:
        for pending in sorted(STATE.glob(f"pending.{root}.*.json")):
            batch = load(pending)
            if not batch or batch.get("binding") != dict(
                root=root, operator=meta["operator"], run=meta["run_id"]
            ):
                raise ValueError("pending batch belongs to a different run")
            observe(folder, root, batch["events"])
            pending.unlink(missing_ok=True)


def _collect_sessions(folder, recovered, meta, history_only):
    observed = {}
    for event in [*lines(folder / "events.jsonl"), *recovered]:
        if event.get("source") == "host" and event.get("parent"):
            observed[event["session"]] = event["parent"]
        elif event["event"] == "dispatch" and event.get("child"):
            observed.setdefault(event["child"], event["session"])
    start_message = meta.get("start_message")

    def read_bound(sid):
        doc = export_session(sid)
        if start_message and sid in meta["root_sessions"]:
            if not any(
                m.get("id") == start_message
                and m.get("type") == "user"
                and (m.get("metadata") or {}).get("megaKernelAudit") is True
                for m in doc["messages"]
            ):
                raise ValueError("missing confirmed /audit trigger")
        if history_only and sid in meta.get("sessions", {}):
            saved = meta["sessions"][sid]
            if saved.get("projectID") != doc["info"].get("projectID"):
                raise ValueError("session project changed")
            keep_observed(folder / "sessions" / (sid + ".jsonl"), doc["messages"])
        return doc

    data = collect(
        meta["root_sessions"],
        read_bound,
        observed=observed,
        start_message=start_message,
    )
    if history_only:
        root = meta["root_sessions"][0]
        if root not in data["sessions"]:
            raise ValueError("unable to verify original /audit trigger and session")
    return data


def _index_sessions(folder, meta, data, history_only, coverage):
    sessions = private(folder / "sessions")
    index = meta.setdefault("sessions", {})
    for sid, rows in data["sessions"].items():
        path = sessions / (sid + ".jsonl")
        count = save_messages(path, rows)
        if history_only and count > len(rows):
            coverage["retained_messages"] = (
                coverage.get("retained_messages", 0) + count - len(rows)
            )
            coverage["status"] = "partial"
        index[sid] = dict(data["info"][sid], records=count, sha256=digest(path))
    return sessions, index


def _update_coverage(events, index, data, meta, coverage, folder, final, recovery):
    live = {e["session"] for e in events if e.get("source") == "host"}
    missing = sorted((live | set(index)) - data["sessions"].keys())
    # Check both directions. A successful export can hide a failed listener.
    expected = set(meta.get("live_roots", []))
    for sid, info in data["info"].items():  # parent-before-child traversal
        if info.get("parentID") in expected:
            expected.add(sid)
    coverage["missing_live_sessions"] = sorted(expected - live)
    if missing:
        coverage["missing_observed"] = missing
    if (missing or expected - live) and coverage["status"] == "complete":
        coverage["status"] = "partial"
    skipped = verify(folder) if final else []
    coverage.update(
        history_reconciled=final and not missing and not coverage["missing_sessions"],
        live_events=sum(e.get("source") == "host" for e in events),
        skipped_artifacts=skipped,
    )
    if recovery is not None:
        # A dead process cannot attest to the state of today's project.
        meta["snapshot_gap"] = True
    if meta.get("snapshot_gap"):
        coverage["snapshot_gap"] = True
    unknown = meta.get("start_message") and coverage["unknown_outcome_sessions"]
    if skipped or meta.get("snapshot_gap") or unknown:
        if coverage["status"] == "complete":
            coverage["status"] = "partial"
    if not final:
        coverage["status"] = "unknown"


def reconcile(folder, *, final=True, exit_code=None, history_only=False, recovery=None):
    # No directory lock across an OpenCode call. The live plugin may also flush here.
    manifest = folder / "manifest.json"
    meta = load(manifest)
    recovered = _recover_history(history_only, folder, meta, recovery)

    _replay_pending(final, meta, folder)

    data = _collect_sessions(folder, recovered, meta, history_only)

    coverage = data["coverage"]
    with locked(folder):
        meta_now = load(manifest)
        if meta != meta_now:
            raise ValueError("run changed while collecting, retry archive")
        artifacts = (
            [] if history_only else capture(folder.parent.parent, folder, final=final)
        )
        events = merge_events(folder, data["events"] + artifacts + recovered)
        sessions, index = _index_sessions(folder, meta, data, history_only, coverage)

        _update_coverage(events, index, data, meta, coverage, folder, final, recovery)

        if exit_code is not None:
            meta["host_exit_code"] = exit_code
        if history_only:
            meta["reconciled_at"] = now()
            meta["ended_at"] = meta.get("ended_at") or meta["reconciled_at"]
        else:
            meta["ended_at"] = now() if final else None
        meta["events_sha256"] = digest(folder / "events.jsonl")
        meta["snapshot_head_sha256"] = digest(folder / "snapshots/head.json")
        write(folder / "REVIEW.md", review(meta, coverage, events, sessions))
        write(folder / "coverage.json", coverage)
        meta["coverage_sha256"] = digest(folder / "coverage.json")
        write(manifest, meta)
        return coverage


def check(folder):
    with locked(folder):
        meta = load(folder / "manifest.json")
        coverage = load(folder / "coverage.json")
        if not meta or not coverage:
            raise ValueError("audit has not been initialized")
        if meta["run_id"] != folder.name or meta["operator"] != str(
            folder.parent.parent
        ):
            raise ValueError("manifest binding mismatch")
        for sid, item in meta.get("sessions", {}).items():
            if (
                not valid_session(sid)
                or digest(folder / "sessions" / (sid + ".jsonl")) != item["sha256"]
            ):
                raise ValueError("archived session changed")
        if not meta.get("ended_at"):
            return dict(coverage, status="unknown")
        for path, field in (
            ("events.jsonl", "events_sha256"),
            ("snapshots/head.json", "snapshot_head_sha256"),
            ("coverage.json", "coverage_sha256"),
        ):
            if digest(folder / path) != meta[field]:
                raise ValueError(f"archived {path} changed")
        verify(folder)
        return coverage
