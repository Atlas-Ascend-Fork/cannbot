# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Discover profiling artifacts by content, retaining partial and unidentified data."""

import csv
import gzip
import io
import json
import math
import re
import sqlite3
import sys
import zlib
from itertools import islice
from pathlib import Path

from prof_archive import DB_SUFFIXES, Archive, open_db
from prof_msop_blocks import VISUALIZE

META = 128 * 1024
DEEP = 8 * 1024 * 1024
ERRORS = (
    ValueError,
    OSError,
    sqlite3.Error,
    csv.Error,
    EOFError,
    zlib.error,
    RecursionError,
)
NA = {"", "na", "n/a", "null", "none", "nan"}
HELPERS = {
    "manifest.json",
    "summary.jsonl",
    "profile-report.json",
    "kernel-inventory.json",
}


def _fields(names, values, units):
    result = {}
    for name, (valid, zero) in zip(names, values):
        match = re.search(r"\(([^()]+)\)$", name)
        unit = units.get(name) or (match.group(1) if match else None)
        result[name] = {"non_null": valid, "zero": zero}
        if unit:
            result[name]["unit"] = unit
    return result


def _csv(data):
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    names = next(rows, [])
    # Some BasicInfo exports have a terminal comma.
    while names and not names[-1]:
        names.pop()
    width = len(names)
    if not names or width > 1024 or width != len(set(names)):
        raise ValueError("missing, duplicate or excessive CSV columns")
    count = invalid = 0
    counts = [[0, 0] for _ in names]
    for row in rows:
        if not row:
            continue
        if len(row) < width or any(row[width:]):
            invalid += 1
            continue
        count += 1
        for val, stats in zip(row, counts):
            val = val.strip()
            if val.lower() in NA:
                continue
            stats[0] += 1
            if re.fullmatch(r"[+-]?0+(?:\.0+)?(?:[eE][+-]?\d+)?", val):
                stats[1] += 1
    return {
        "rows": count,
        "invalid_rows": invalid,
        "fields": _fields(names, counts, {}),
    }


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _field_units(db):
    units = {}
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='FieldUnitMap'"
    ).fetchone():
        return units
    try:
        for field, unit in db.execute(
            "SELECT field_name, unit FROM FieldUnitMap LIMIT 2048"
        ):
            if isinstance(field, str) and isinstance(unit, str):
                units[field] = unit
    except sqlite3.Error:
        pass
    return units


def _table_stats(db, table, units):
    q = _quote(table)
    cols = [row[1] for row in db.execute(f"PRAGMA table_info({q})")]
    if not cols or len(cols) > 256:
        raise ValueError("missing or excessive SQLite columns")
    # Avoid fetching large text/blob fields. NULL and numeric zero differ.
    parts = []
    for column in cols:
        field = _quote(column)
        parts.append(f"count({field}),count(CASE WHEN {field}=0 THEN 1 END)")
    row = db.execute(f"SELECT count(*),{','.join(parts)} FROM {q}").fetchone()
    return {
        "rows": row[0],
        "fields": _fields(cols, zip(row[1::2], row[2::2]), units),
    }


def _database(leaf, name, limit):
    tables = {}
    with open_db(leaf, name) as db:
        rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND sql NOT LIKE 'CREATE VIRTUAL%' ORDER BY name LIMIT ?",
            (limit + 1,),
        )
        table_names = [row[0] for row in rows]
        units = _field_units(db)
        for table in table_names[:limit]:
            try:
                tables[table] = _table_stats(db, table, units)
            except (ValueError, sqlite3.Error) as error:
                tables[table] = {"issue": str(error)}
    return {"tables": tables, "more_tables": len(table_names) > limit}


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _selection(obj):
    """Read the recorded choice without following references or inferring a new sum."""
    invocation = obj.get("invocation")
    selected = obj.get("selected_record")
    if isinstance(selected, dict):
        rows, value = [selected], selected.get("duration_us")
    elif isinstance(invocation, dict):
        rows, value = invocation.get("records"), invocation.get("duration_us")
    elif (
        isinstance(obj.get("timing"), dict)
        and isinstance(obj.get("records"), list)
        and len(obj["records"]) == 1
    ):
        rows, value = obj["records"], obj["timing"].get("duration_us")
    else:
        return {}
    if not isinstance(rows, list):
        return {}
    summary = {"selected_count": len(rows)}
    if _is_integer(value) or (isinstance(value, float) and math.isfinite(value)):
        summary["duration_us"] = value
    if len(rows) == 1 and isinstance(rows[0], dict):
        row = rows[0]
        source = row.get("source")
        path = source.get("path") if isinstance(source, dict) else source
        if isinstance(path, str):
            summary["selected_path"] = path[-512:]
            if len(path) > 512:
                summary["path_truncated"] = True
        if _is_integer(row.get("line")):
            summary["line"] = row["line"]
    return summary


def _report_fields(obj):
    fields = {}
    for key in ("provider", "case_id", "status", "reviewed", "measurement"):
        value = obj.get(key)
        if isinstance(value, (bool, str)):
            fields[key] = value[:256] if isinstance(value, str) else value
    return fields


def _report_or_trace(obj):
    if isinstance(obj, dict):
        if obj.get("kind") == "consolidated_profile_report":
            kind = "consolidated"
        elif "kernel_alignment" in obj and "reviewed" in obj:
            kind = "inventory" if "target_layout" in obj else "initial_alignment"
        elif "provider" in obj and ("measurements" in obj or "diagnostic_only" in obj):
            kind = "specialist"
        else:
            kind = None
        if kind:
            return {
                "kind": "report",
                "report_type": kind,
                "verified": False,
                **_selection(obj),
                **_report_fields(obj),
            }
        if obj.get("traceEvents") == []:
            return {"kind": "trace", "events": 0, "complete_events": 0}
        obj = obj.get("traceEvents")
    if isinstance(obj, list) and any(isinstance(x, dict) and "ph" in x for x in obj):
        return {
            "kind": "trace",
            "events": len(obj),
            "complete_events": sum(
                isinstance(x, dict) and x.get("ph") == "X" and "ts" in x and "dur" in x
                for x in obj
            ),
        }
    return {"kind": "json"}


def _manifest(data, names, limit):
    entries = data.get("objects") if isinstance(data, dict) else None
    entries = (
        [r for r in entries if isinstance(r, dict)] if isinstance(entries, list) else []
    )
    declared = {}
    for entry in entries:
        name = entry.get("file")
        if isinstance(name, str):
            count = entry.get("row_count")
            declared[name] = count if _is_integer(count) else None
    missing = sorted(
        k
        for k, n in declared.items()
        if k not in names and isinstance(n, int) and n > 0
    )
    extra = sorted(k for k in names if k.endswith(".csv") and k not in declared)
    marker = (
        isinstance(data, dict)
        and data.get("profile") == "emulate"
        and isinstance(data.get("schemaVersion"), (int, float))
    ) or any(
        r.get("name") in ("AnalysisState", "KernelInfo", "AsmMetrics") for r in entries
    )
    return (
        marker,
        declared,
        {
            "named": len(declared),
            "found": len(declared.keys() & names.keys()),
            "missing_positive": len(missing),
            "missing": missing[:limit],
            "extra_csv_count": len(extra),
            "extra_csv": extra[:limit],
        },
    )


def _op_summaries(data):
    ops = []
    for i, line in enumerate(data.splitlines(), 1):
        obj = json.loads(line) if line.strip() else {}
        if not isinstance(obj, dict) or obj.get("category") != "OpInfoSummary":
            continue
        op = {"line": i}
        for key in ("Op Name", "Op Type", "Device Id", "Pid", "Block Dim"):
            value = obj.get(key)
            if isinstance(value, (str, int)):
                op[key] = value
        ops.append(op)
    return ops


def _describe_metadata(
    leaf, name, data, item, profiles, declared, limit, *, standalone=False
):
    lower = name.lower()
    if lower == "manifest.json":
        marker, files, info = _manifest(json.loads(data), leaf.files, limit)
        # Opening manifest.json itself must not imply a scan of sibling members.
        item["manifest"] = (
            {"named": info["named"], "members_checked": False} if standalone else info
        )
        declared.update(files)
        if marker:
            profiles.add("emulate")
            item["signals"].append("emulate_manifest")
    elif lower == "summary.jsonl":
        ops = _op_summaries(data)
        if ops:
            profiles.add("compute")
            item["signals"].append(name + "#OpInfoSummary")
            if len(ops) == 1:
                item["op_info"] = ops[0]
            else:
                item["op_candidates"] = ops[:limit]
                item["op_count"] = len(ops)
    elif lower.endswith(".csv"):
        reader = csv.DictReader(
            io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True
        )
        fields = set(reader.fieldnames or ())
        if "Op Name" in fields:
            if lower.startswith("op_summary") and {"Task ID", "Stream ID"} <= fields:
                profiles.add("msprof")
            elif lower.startswith("opbasicinfo"):
                profiles.add("msopprof" if leaf.directory is not None else "compute")
            item["signals"].append(name)
            existing = dict.fromkeys(item.get("op_names", ()))
            existing.update(
                dict.fromkeys(r["Op Name"] for r in reader if r.get("Op Name"))
            )
            item["op_names"] = list(islice(existing, limit))
    elif lower.endswith(".json") or data.lstrip()[:1] in (b"[", b"{"):
        info = _report_or_trace(json.loads(data))
        if info["kind"] != "json":
            item.setdefault("descriptions", {})[name] = info


def _kind(name):
    key = name.lower()
    if key.endswith(DB_SUFFIXES):
        return "sqlite"
    if key.endswith((".rep", ".npu-rep")):
        return "archive_candidate"
    if key.endswith(".json.gz"):
        return "gzip"
    if key.endswith((".csv", ".json", ".jsonl")):
        return key.rsplit(".", 1)[1]
    return "unknown"


def _detail(leaf, name, kind, limit, budget):
    info = {"kind": kind, "bytes": leaf.files[name]}
    if kind in ("unknown", "archive_candidate"):
        return info
    if kind == "sqlite" and leaf.directory is not None:
        info.update(_database(leaf, name, limit))
        return info
    if leaf.files[name] > budget["deep"]:
        raise ValueError("deep read budget reached")
    budget["deep"] -= leaf.files[name]
    if kind == "sqlite":
        info.update(_database(leaf, name, limit))
    elif kind == "csv":
        info.update(_csv(leaf.read(name, max_bytes=DEEP)))
    elif kind == "jsonl":
        with leaf.open(name) as stream:
            if leaf.files[name] > DEEP:
                raise ValueError("JSONL exceeds deep read budget")
            info["rows"] = sum(1 for line in stream if line.strip())
    else:
        if kind == "gzip":
            with leaf.open(name) as stream, gzip.GzipFile(fileobj=stream) as gz:
                data = gz.read(DEEP + 1)
            if len(data) > DEEP:
                raise ValueError("inflated JSON exceeds deep read budget")
        else:
            data = leaf.read(name, max_bytes=DEEP)
        info.update(_report_or_trace(json.loads(data)))
    return info


def _metadata_name(name):
    key = name.lower()
    return key in HELPERS or (
        key.endswith(".csv") and key.startswith(("opbasicinfo", "op_summary"))
    )


def _read_metadata(leaf, name, file_kind, budget, deep, within_limit):
    size = leaf.files[name]
    if size > META or size > budget["metadata"]:
        if not deep or not within_limit or size > DEEP:
            raise ValueError("skipped large metadata")
        # The expanded view already checks generic file contents. Additional
        # launch metadata is only needed for manifests or named inputs.
        if not _metadata_name(name) or name.lower() in (
            "profile-report.json",
            "kernel-inventory.json",
        ):
            return None
        if size > budget["deep"] // 2:
            raise ValueError("skipped large metadata")
        budget["deep"] -= size
        ceiling = DEEP
    else:
        budget["metadata"] -= size
        ceiling = META
    if file_kind != "gzip":
        return leaf.read(name, max_bytes=ceiling)
    if deep:
        budget["metadata"] += size
        return None
    with leaf.open(name) as stream, gzip.GzipFile(fileobj=stream) as gz:
        data = gz.read(META + 1)
    if len(data) > META:
        raise ValueError("skipped large compressed metadata")
    return data


def _scan_metadata(leaf, names, file_kind, deep, limit, budget, result, issues):
    profiles = set()
    declared = {}
    for i, name in enumerate(names):
        if file_kind == "sqlite" or not (
            _metadata_name(name) or file_kind in ("json", "csv", "gzip")
        ):
            continue
        try:
            data = _read_metadata(leaf, name, file_kind, budget, deep, i < limit)
            if data is None:
                continue
            _describe_metadata(
                leaf,
                name,
                data,
                result,
                profiles,
                declared,
                limit,
                standalone=file_kind is not None,
            )
        except ERRORS as exc:
            issues.append(f"{name}: {exc}")
    return profiles, declared


def _check_entry(name, entry, declared, issues):
    if entry.get("invalid_rows"):
        issues.append(f"{name}: malformed CSV rows")
    if "rows" in entry and name in declared and declared[name] != entry["rows"]:
        entry["declared_rows"] = declared[name]
        issues.append(f"{name}: actual rows differ from manifest")
    for table, value in entry.get("tables", {}).items():
        if value.get("issue"):
            issues.append(f"{name}/{table}: {value['issue']}")


def _member_details(leaf, names, file_kind, limit, budget, declared, issues):
    details = {}
    for name in names[:limit]:
        kind = file_kind or ("sqlite" if leaf.is_sqlite(name) else _kind(name))
        try:
            entry = _detail(leaf, name, kind, limit, budget)
            _check_entry(name, entry, declared, issues)
            details[name] = entry
        except ERRORS as exc:
            issues.append(f"{name}: {exc}")
            details[name] = {"kind": kind, "issue": str(exc)}
    return details


def _candidate_views(leaf, names, profiles, details):
    views = set()
    if profiles.intersection(("msprof", "msopprof")) and leaf.directory is not None:
        views.add("launches")
    if any(
        re.fullmatch(r"pipeutilization(?:_\d+)?\.csv", n, re.IGNORECASE) for n in names
    ):
        views.add("pipes")
    if any(
        re.fullmatch(r"pc_?sampling(?:_\d+)?\.csv", n, re.IGNORECASE) for n in names
    ):
        views.add("pc")
    if any(VISUALIZE.fullmatch(n) for n in names):
        views.add("pc")
    if (
        any(re.fullmatch(r"time_stamp_core_\d+\.csv", n) for n in names)
        and leaf.directory
    ):
        views.add("markers")
    if set(names).intersection(
        (
            "ExecutedInstructions.csv",
            "KernelInfo.csv",
            "AsmMetrics.csv",
            "SourceLineMetrics.csv",
        )
    ):
        views.add("hotspots")
        views.add("sim-coverage")
    for entry in details.values():
        for table in entry.get("tables", {}):
            view = {
                "pcsampling": "pc",
                "sourcecounter": "pc",
                "pipeutilization": "pipes",
                "executedinstructions": "hotspots",
                "asmmetrics": "hotspots",
            }.get(table.lower().replace("_", ""))
            if view:
                views.add(view)
            if view == "hotspots" or table.lower() == "kernelinfo":
                views.add("sim-coverage")
    return sorted(views)


def _object(leaf, deep, limit, budget, file_kind, selected_file=None):
    issues = []
    # Give manifests and structural data priority over incidental files.
    names = sorted(
        [selected_file] if selected_file else leaf.files,
        key=lambda name: (
            not _metadata_name(name),
            _kind(name) != "sqlite",
            _kind(name) == "unknown",
            name,
        ),
    )
    result = {
        "path": leaf.path,
        "member_count": len(names),
        "members": names[:limit],
        "signals": [],
    }
    for folder in (Path(leaf.path), *Path(leaf.path).parents):
        if folder.name.startswith(
            ("OPPROF_", "PROF_", "npu-compute-import-")
        ) or folder.name.endswith("_reports"):
            result["capture"] = str(folder)
            break
    if len(names) > limit:
        result["more_members"] = len(names) - limit
    profiles, declared = _scan_metadata(
        leaf, names, file_kind, deep, limit, budget, result, issues
    )
    result["signals"] = result["signals"][:limit]
    result["profile"] = (
        next(iter(profiles))
        if len(profiles) == 1
        else "mixed"
        if profiles
        else "unknown"
    )
    if deep:
        result["details"] = _member_details(
            leaf, names, file_kind, limit, budget, declared, issues
        )
    result["candidate_views"] = _candidate_views(
        leaf, names, profiles, result.get("details", {})
    )
    if issues:
        result["issues"] = issues[:limit]
    return result


def _select_members(archive, member, issues):
    if member is None:
        return archive.leaves, None
    leaves = [leaf for leaf in archive.leaves if member == leaf.path]
    if leaves:
        return leaves, None
    parent, _, selected_file = member.rpartition("/")
    leaves = []
    for leaf in archive.leaves:
        if leaf.path == (parent or ".") and selected_file in leaf.files:
            leaves.append(leaf)
    if not leaves:
        issues.append(f"unknown member {member}")
    return leaves, selected_file


def _file_kind(archive):
    kind = archive.file_kind or _kind(archive.path.name)
    if kind == "unknown" and archive.signature.lstrip()[:1] in (b"{", b"["):
        return "json"
    return kind


def inspect_path(path, *, deep=False, limit=20, member=None):
    """Inventory, no device binding. Layout signals never establish source identity."""
    if not 1 <= limit < sys.maxsize:
        raise ValueError(f"limit must be positive and less than {sys.maxsize}")
    budget = {"metadata": 4 * 1024 * 1024, "deep": 64 * 1024 * 1024}
    with Archive(path) as archive:
        issues = archive.issues[:limit]
        leaves, selected_file = _select_members(archive, member, issues)
        file_kind = _file_kind(archive) if archive.kind == "file" else None
        kind = file_kind or archive.kind
        objects = [
            _object(leaf, deep, limit, budget, file_kind, selected_file)
            for leaf in leaves[:limit]
        ]
        if archive.kind == "file" and objects:
            name = archive.path.name
            obj = objects[0]
            for key in ("descriptions", "details"):
                kind = obj.get(key, {}).get(name, {}).get("kind", kind)
            if kind == "archive_candidate":
                kind = "unknown"
                issues.append("unrecognized container signature")
        status = "ok" if objects else "empty"
        if issues or any("issues" in x for x in objects):
            status = "partial"
        return {
            "status": status,
            "kind": kind,
            "source": "Unknown",
            "performance_eligible": False,
            "path": str(archive.path),
            "deep": deep,
            "header": archive.header,
            "index_bytes": archive.scan_bytes + 4 * 1024 * 1024 - budget["metadata"],
            "object_count": len(leaves),
            "member_count": len(leaves)
            if selected_file
            else sum(len(x.files) for x in leaves),
            "more_objects": max(0, len(leaves) - limit),
            "objects": objects,
            "issues": issues,
            **(
                {"candidates": [leaf.path for leaf in archive.leaves[:limit]]}
                if member is not None and not leaves
                else {}
            ),
        }
