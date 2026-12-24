# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Juxtapose observations from independent runs without pooling clocks or selecting a winner."""

import csv
import re
import sqlite3
from pathlib import Path

import prof_blocks
import prof_intervals
import prof_samples
from prof_archive import Archive

_ERRORS = (
    OSError,
    ValueError,
    ArithmeticError,
    csv.Error,
    sqlite3.Error,
    RecursionError,
)
_TIMING = re.compile(
    r"(?:OpBasicInfo.*\.csv|op_summary.*\.csv|summary\.jsonl|profile-report\.json)$",
    re.IGNORECASE,
)
_PMU = re.compile(
    r"(?:(?:PipeUtilization|ArithmeticUtilization)(?:_\d+)?\.csv|summary(?:_[0-9]+)?\.db)$",
    re.IGNORECASE,
)
_ACTIVE = re.compile(r"ai[cv]?_(?:cube|vec|mte[123]|scalar|fixpipe)_time(?:\(.+\))?$")
_WARN = re.compile(
    r"\b(?:loss|lose|lost|missed|dropped|overflow|truncated|exceed\w*|fail\w*|error)\b",
    re.IGNORECASE,
)
_LOG_BYTES = 128 * 1024
_AUTO_TRACE_BYTES = 8 * 1024 * 1024
_TRACE_FILES = ("trace.json", "biu_perf.db")


def _log(path, result, limit):
    """Observation only. Log warnings need not apply to every pass or block."""
    with path.open("rb") as stream:
        data = stream.read(_LOG_BYTES + 1)
    if len(data) > _LOG_BYTES:
        result["issues"].append(f"{path}: first {_LOG_BYTES} log bytes only")
        data = data[:_LOG_BYTES].rpartition(b"\n")[0]
    for line, text in enumerate(data.decode(errors="replace").splitlines(), 1):
        if not _WARN.search(text):
            continue
        if len(result["warnings"]) == limit:
            result["issues"].append("more warning lines than requested")
            break
        result["warnings"].append({"path": str(path), "line": line, "text": text[:360]})


def _timeline(path, limit):
    result = prof_intervals.query(path, limit=limit)
    fields = (
        "path",
        "status",
        "kind",
        "time_unit",
        "clock_scope",
        "clock_count",
        "pipe_channels",
        "event_count",
        "limitations",
    )
    return {k: result[k] for k in fields if k in result}


def _pmu(path, member, limit):
    data = prof_blocks.query(
        path, member=member, columns="*", stats="min,max", limit=limit
    )
    fields = ("member", "identity", "status", "issues", "candidates", "candidate_count")
    result = {k: data[k] for k in fields if k in data}
    result["pipes"] = pipes = {}
    result["rows"] = data.get("matched", 0)
    if not data.get("groups"):
        if not result["issues"]:
            result["issues"].append("no attributable block counters")
        return result
    stats = data["groups"][0]["stats"]
    for col, counts in data["distribution"].items():
        base = col.rsplit(".", 1)[-1]
        if not _ACTIVE.fullmatch(base) and not base.endswith(
            ("_cube_total_instr_number", "_simt_instructions", "_simd_instructions")
        ):
            continue
        tables = data["column_sources"][col]
        invalid = data["matched"] - counts["valid"] - counts["missing"]
        if invalid:
            result["issues"].append(f"{col}: {invalid} nonnumeric rows")
            result["status"] = "partial"
        if not counts["valid"]:
            result.setdefault("no_valid_values", []).append(col)
            continue
        pipes[col] = {
            "valid": counts["valid"],
            "nonzero": counts["nonzero"],
            "zero": counts["valid"] - counts["nonzero"],
            "missing": counts["missing"],
            "nonnumeric": invalid,
            "min": stats[col]["min"],
            "max": stats[col]["max"],
            "unit": data["units"].get(col),
            "sources": {t: data["tables"][t]["file"] for t in tables},
        }
    if not pipes:
        result["issues"].append("no numeric pipe activity columns")
        result["status"] = "partial"
    return result


def _is_input(name):
    return bool(_TIMING.fullmatch(name) or _PMU.fullmatch(name) or name in _TRACE_FILES)


def _read_input_logs(path, leaf, result, limit):
    for name in leaf.files:
        if name in ("run.log", "log") or (path.is_file() and name.endswith(".log")):
            _log(leaf.directory / name, result, limit)


def _matching_leaves(path, leaves, result, member, limit):
    """Read input-wide logs before applying the member filter."""
    candidates = {}
    for leaf in leaves:
        if leaf.directory and leaf.path == ".":
            _read_input_logs(path, leaf, result, limit)
        if member is not None and leaf.path != member:
            continue
        matches = [name for name in leaf.files if _is_input(name)]
        if matches:
            candidates[leaf.path] = (leaf, matches)
    return candidates


def _read_standalone(path, result, member, limit):
    if member is not None:
        result["issues"].append(f"no matching leaf: {member}")
    elif path.is_file() and path.name.endswith((".json", ".json.gz")):
        result["timeline"] = _timeline(path, limit)
    elif path.is_file() and (path.suffix == ".log" or path.name == "log"):
        result["status"] = "partial" if result["issues"] else "observed"
    else:
        result["issues"].append("no recognized timing, pipe or timeline input")


def _read_timing(path, leaf, names, result, limit):
    if names == ["profile-report.json"] and leaf.directory:
        data = prof_samples.query([leaf.directory / names[0]], limit=limit)
    else:
        data = prof_samples.query([path], member=leaf.path, limit=limit)
    result["issues"].extend(data["issues"])
    result["sample_count"] = data["sample_count"]
    result["samples"] = data["samples"]
    if data["sample_count"] > 1:
        result["issues"].append(
            "multiple timing rows; no per-launch join to counters or traces"
        )


def _read_one(path, result, member, limit):
    """Restrict implicit association to a single export leaf."""
    with Archive(path) as archive:
        result["issues"].extend(archive.issues[:limit])
        leaves = _matching_leaves(path, archive.leaves, result, member, limit)
        if len(leaves) > 1:
            result.update(
                status="ambiguous",
                candidates=list(leaves)[:limit],
                candidate_count=len(leaves),
            )
            return
        if not leaves:
            _read_standalone(path, result, member, limit)
            return
        leaf, names = next(iter(leaves.values()))
        result["member"] = leaf.path
        if any(_TIMING.fullmatch(n) for n in names):
            _read_timing(path, leaf, names, result, limit)
        if any(_PMU.fullmatch(n) for n in names):
            result["pmu"] = _pmu(path, leaf.path, limit)
            result["issues"].extend(result["pmu"]["issues"])
        traces = [name for name in names if name in _TRACE_FILES]
        if traces:
            result["trace_files"] = traces
            if not leaf.directory:
                result["issues"].append(
                    "trace embedded in archive; supply extracted trace for intervals"
                )
            elif len(traces) > 1 or (
                path.is_dir() and leaf.files[traces[0]] > _AUTO_TRACE_BYTES
            ):
                result["issues"].append(
                    "supply a single trace or BIU database path for detailed intervals"
                )
            else:
                result["timeline"] = _timeline(leaf.directory / traces[0], limit)


def query(paths, *, labels=None, member=None, limit=20):
    if not paths or limit < 1:
        raise ValueError("provide input paths and a positive limit")
    if labels and len(labels) not in (1, len(paths)):
        raise ValueError("use one shared label or one label per input")
    runs = []
    for i, raw in enumerate(paths):
        label = labels[i if len(labels) > 1 else 0] if labels else None
        run = {"label": label, "path": str(raw), "issues": [], "warnings": []}
        runs.append(run)
        try:
            path = Path(raw).resolve(strict=True)
            run["path"] = str(path)
            _read_one(path, run, member, limit)
        except _ERRORS as err:
            run["issues"].append(str(err))
        if "status" not in run:
            found = (
                run.get("samples")
                or run.get("pmu", {}).get("pipes")
                or run.get("timeline")
                or run["warnings"]
            )
            if not found:
                run["status"] = "unavailable"
            else:
                run["status"] = (
                    "partial"
                    if run["issues"]
                    or run.get("timeline", {}).get("status") == "incomplete"
                    else "available"
                )
    return {
        "view": "evidence",
        "runs": runs,
        "status": "ok"
        if all(r["status"] in ("available", "observed") for r in runs)
        else "partial",
        "performance_eligible": False,
        "scope": (
            "PMU counts valid block/sub-block rows. Timeline counts observed channels with activity. "
            "Counts need not cover the same replay, clock or hardware. Missing evidence is unknown."
        ),
    }


def _batch_archive(path, archive, out, limit, brief):
    import prof_activity

    out["issues"].extend(archive.issues[:limit])
    if any(_PMU.fullmatch(n) for leaf in archive.leaves for n in leaf.files):
        out["pmu"] = prof_activity.summarize(path)
        if brief:
            prof_activity.compact(out["pmu"])
    for leaf in archive.leaves:
        for name in _TRACE_FILES:
            if name not in leaf.files:
                continue
            timelines = out.setdefault("timelines", [])
            if len(timelines) >= limit:
                out["truncated"] = True
                continue
            record = {"path": str(Path(leaf.path) / name)}
            timelines.append(record)
            if not leaf.directory or leaf.files[name] > _AUTO_TRACE_BYTES:
                record["status"] = "not_read"
                record["reason"] = (
                    "embedded or large trace; query the trace file directly"
                )
                continue
            try:
                trace = _timeline(leaf.directory / name, limit)
                trace.pop("path", None)
                record.update(trace)
            except _ERRORS as exc:
                record.update(status="failed", reason=str(exc))


def _batch_observation(entry, limit, brief):
    """Keep observations at manifest-row scope, even for multi-launch exports."""
    out = {"issues": [], "warnings": []}
    path = entry["path"]
    if entry["log"]:
        try:
            _log(entry["log"], out, limit)
            for warning in out["warnings"]:
                warning["path"] = str(entry["log"].relative_to(entry["root"]))
        except _ERRORS as exc:
            out["issues"].append(str(exc))
    try:
        with Archive(path) as archive:
            _batch_archive(path, archive, out, limit, brief)
    except _ERRORS as exc:
        out["issues"].append(str(exc))
    return {k: v for k, v in out.items() if v != []}


def batch(root, manifest, *, view, limit=20, brief=False):
    """Batch display only. The CSV supplies grouping context, never executable flags."""
    import prof_manifest

    entries, issues = prof_manifest.read(root, manifest)
    result = prof_manifest.summarize(entries, limit=limit, brief=brief)
    result.update(manifest=str(manifest), root=str(root), view=view)
    result["issue_count"] += len(issues)
    result["issues"] = (issues + result["issues"])[:limit]
    if result["issue_count"]:
        result["status"] = "partial"
    if not entries:
        result["status"] = "failed"
        if not result["issues"]:
            result.update(issues=["no data rows in manifest"], issue_count=1)
        return result
    if view == "evidence":
        result["scope"] = (
            "Observations refer to manifest rows, not individual launches. "
            "Counter rows and observed trace channels may cover different replays. "
            "Missing data is unknown. Times in groups are device durations."
        )
        result["observations"] = observations = []
        for entry in entries:
            item = _batch_observation(entry, limit, brief)
            if not item:  # timing-only entry
                continue
            item = {
                "manifest_line": entry["line"],
                "label": entry["label"],
                "purpose": entry["purpose"],
                **item,
            }
            if (
                item.get("issues")
                or item.get("pmu", {}).get("status", "available") != "available"
                or any(
                    t.get("status") != "available" for t in item.get("timelines", [])
                )
            ):
                result["status"] = "partial"
            if len(observations) < limit:
                observations.append(item)
            else:
                result["truncated"] = True
            if item.get("truncated"):
                result["truncated"] = True
    return result
