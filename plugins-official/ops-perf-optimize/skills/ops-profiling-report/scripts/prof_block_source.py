# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read one launch's raw block tables without merging leaves or CSV/DB mirrors."""

import csv
import io
import json
import re
import sqlite3
from decimal import Decimal, localcontext

from prof_archive import MAX_BYTES, Archive, open_db
from prof_fields import launch_key

TABLES = (
    "PipeUtilization",
    "ArithmeticUtilization",
    "Memory",
    "MemoryL0",
    "MemoryUB",
    "L2Cache",
    "ResourceConflictRatio",
)
_NAMES = {table.lower(): table for table in TABLES}
_CSV = re.compile(r"(" + "|".join(TABLES) + r")(?:_[0-9]+)?\.csv", re.IGNORECASE)
_META = re.compile(
    r"(?:(?:Op)?BasicInfo[^/]*\.csv|summary(?:_[0-9]+)?\.jsonl)", re.IGNORECASE
)
_DB = re.compile(r"summary(?:_[0-9]+)?\.db", re.IGNORECASE)
_INVALID = (OSError, ValueError, csv.Error, TypeError, sqlite3.Error, RecursionError)
# Both the outer join and per-column statistics retain every selected row.
MAX_ROWS = 32768
MAX_CELLS = 500_000
_EXTRA = {
    name.replace("_", ""): name
    for name in ("block_dim", "mix_block_dim", "tiling_key", "model_id", "context_id")
}
_EXTRA.update(blocknum="block_dim", mixblocknum="mix_block_dim", processid="pid")
_TIMES = {
    "taskstarttime": "task_start_time",
    "taskendtime": "task_end_time",
    "taskduration": "task_duration",
}
_SCALE = {"ns": -3, "us": 0, "µs": 0, "μs": 0, "ms": 3, "s": 6}
_TIME_FIELD = re.compile(r"(taskstarttime|taskendtime|taskduration)([numµμ]?s)")


class _Ambiguous(Exception):
    """More than one possible launch."""


class _TooLarge(Exception):
    """Partial rows would distort the statistics or hide a launch conflict."""


def _identity_field(name):
    field = re.sub(r"[ _()-]", "", name).lower()
    if match := _TIME_FIELD.fullmatch(field):
        return _TIMES[match[1]] + "_us", _SCALE[match[2]]
    return launch_key(name) or _EXTRA.get(field) or _TIMES.get(field), None


def identity_key(name):
    """Recognize task-level metadata without treating per-engine times as identity."""
    return _identity_field(name)[0]


def _identity(result, row):
    for name, value in row.items():
        key, scale = _identity_field(name)
        if not key or value is None:
            continue
        value = str(value).strip()
        if value.upper() in {"", "NA", "N/A", "NULL"}:
            continue
        if scale is not None:
            if not re.fullmatch(
                r"[+-]?[0-9]{1,24}(?:\.[0-9]{1,18})?(?:[eE][+-]?[0-9]{1,2})?", value
            ):
                raise _Ambiguous(f"invalid task time in {name}")
            with localcontext() as ctx:
                ctx.prec = 48
                value = format(Decimal(value).scaleb(scale).normalize(), "f")
        if key.removesuffix("_us") in _TIMES.values():
            other = key[:-3] if key.endswith("_us") else key + "_us"
            if other in result:
                raise _Ambiguous(f"missing unit for {other.removesuffix('_us')}")
        if result.setdefault(key, value) != value:
            raise _Ambiguous(f"conflicting {key} in launch records")


def _table(name, fields, records, issues, tables, units=None):
    columns, labels, rows, lines = [], {}, [], []
    used = sum(len(t["rows"]) for t in tables.values())
    cells = sum(len(t["rows"]) * len(t["fields"]) for t in tables.values())
    if len(fields) > 512:
        raise _TooLarge(f"{name} exceeds 512 columns")
    aliases = set()
    for field in fields:
        field = field.strip()
        match = re.search(r"\(([^()]+)\)$", field)
        unit = match[1] if match else (units or {}).get(field)
        if unit:
            if not match:
                field = f"{field}({unit})"
            labels[field] = unit
        if not field or field in columns:
            raise ValueError(f"empty or duplicate column {field!r}")
        compact = re.sub(r"[ _-]", "", field).lower()
        key = identity_key(field) or (
            compact if compact in {"blockid", "subblockid"} else None
        )
        if key:
            if key in aliases:
                raise ValueError(f"duplicate alias for {field!r}")
            aliases.add(key)
        columns.append(field)
    invalid = 0
    for line, values in records:
        if not values:
            continue
        if len(values) != len(columns):
            invalid += 1
            continue
        if used + len(rows) >= MAX_ROWS:
            raise _TooLarge(f"{name} row {line}: exceeds {MAX_ROWS} rows across tables")
        if cells + (len(rows) + 1) * len(columns) > MAX_CELLS:
            raise _TooLarge(
                f"{name} row {line}: exceeds {MAX_CELLS} cells across tables"
            )
        rows.append(dict(zip(columns, values)))
        lines.append(line)
    if invalid:
        issues.append(f"{name}: skipped {invalid} rows with incorrect width")
    return {
        "file": name,
        "fields": columns,
        "units": labels,
        "rows": rows,
        "lines": lines,
    }


def _csv(leaf, name, issues, tables):
    with io.TextIOWrapper(leaf.open(name), encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        fields = next(reader, [])
        # msopprof emits an unnamed trailing column. Keep real empty metric cells.
        if fields and not fields[-1].strip():
            fields.pop()

        def records():
            for row in reader:
                if len(row) == len(fields) + 1 and not row[-1].strip():
                    row.pop()
                yield reader.line_num, row

        return _table(name, fields, records(), issues, tables)


def _single_launch(name, rows, identity):
    if len(rows) > 1:
        raise _Ambiguous(f"{name}: multiple launch records")
    if rows:
        _identity(identity, rows[0])


def _database(leaf, name, issues, identity):
    tables = {}
    with open_db(leaf, name) as db:
        present = {
            row[0].lower()
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        units = {}
        if "fieldunitmap" in present:
            try:
                units = dict(db.execute("SELECT field_name, unit FROM FieldUnitMap"))
            except sqlite3.Error as exc:
                issues.append(f"{name}: FieldUnitMap: {exc}")
        for key in ("OpBasicInfo", "OpInfoSummary", *TABLES):
            if key.lower() not in present:
                continue
            limit = "" if key in TABLES else " LIMIT 2"
            cursor = db.execute(f'SELECT * FROM "{key}"{limit}')
            fields = [col[0] for col in cursor.description]
            data = _table(name, fields, enumerate(cursor, 1), issues, tables, units)
            if key in TABLES:
                tables[key] = data
            else:
                _single_launch(key, data["rows"], identity)
    return tables


def _metadata(leaf, files, identity, issues):
    names = [name for name in leaf.files if _META.fullmatch(name)]
    if len(names) > 1:
        raise _Ambiguous("multiple BasicInfo or summary files")
    if not names:
        return
    _check_timestamps(files + names)
    name = names[0]
    if name.lower().endswith(".csv"):
        _single_launch(name, _csv(leaf, name, issues, {})["rows"], identity)
        return
    seen = set()
    for line in leaf.read(name).decode("utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = json.loads(line, parse_float=Decimal)
        if not isinstance(row, dict):
            raise TypeError(f"{name}: invalid summary record")
        category = row.get("category")
        if category in (*TABLES, "OpInfoSummary", None):
            if category in seen:
                raise _Ambiguous(f"{name}: multiple {category} summaries")
            seen.add(category)
        _identity(identity, row)


def _options(archive, member):
    for leaf in archive.leaves:
        prefix = "" if leaf.path == "." else leaf.path + "/"
        csvs = [
            name
            for name in leaf.files
            if _CSV.fullmatch(name) and not leaf.is_sqlite(name)
        ]
        dbs = []
        for name in leaf.files:
            if not leaf.is_sqlite(name):
                continue
            if archive.kind == "file" or _DB.fullmatch(name) or member == prefix + name:
                dbs.append(name)
        if csvs or dbs:
            yield leaf, prefix, csvs, dbs


def _check_timestamps(files):
    stamps = {m[1] for name in files if (m := re.search(r"_([0-9]+)\.[^.]+$", name))}
    if len(stamps) > 1:
        raise _Ambiguous("conflicting timestamps in source files")


def _tables(leaf, files, issues, identity):
    if sum(leaf.files[name] for name in files) > MAX_BYTES:
        raise _TooLarge(f"selected files exceed {MAX_BYTES} bytes")
    if leaf.is_sqlite(files[0]):
        if len(files) > 1:
            raise _Ambiguous("multiple databases")
        return _database(leaf, files[0], issues, identity)
    _check_timestamps(files)
    tables = {}
    seen = set()
    for name in files:
        key = _NAMES[_CSV.fullmatch(name)[1].lower()]
        if key in seen:
            raise _Ambiguous(f"{name}: duplicate {key} table")
        seen.add(key)
        try:
            tables[key] = _csv(leaf, name, issues, tables)
        except _INVALID as exc:
            issues.append(f"{name}: {exc}")
    return tables


def _load(leaf, csvs, dbs, selected, result):
    issues = result["issues"]
    files = [selected] if selected else csvs or dbs
    identity = {}
    tables = _tables(leaf, files, issues, identity)
    if not tables:
        return
    for table in tables.values():
        scope = [name for name in table["fields"] if identity_key(name)]
        if scope:
            for row in table["rows"]:
                _identity(identity, {name: row[name] for name in scope})
    # Selecting a specific file can disambiguate rows, but not sibling metadata.
    if not selected or (len(csvs) <= 1 and len(dbs) <= 1):
        annotated = identity.copy()
        try:
            _metadata(leaf, files, annotated, issues)
        except _Ambiguous as exc:
            if not selected:
                raise
            issues.append(f"skipping metadata: {exc}")
        except _INVALID as exc:
            issues.append(f"invalid launch metadata: {exc}")
        else:
            identity = annotated
    populated = any(table["rows"] for table in tables.values())
    status = "partial" if issues else "available"
    result.update(
        identity=identity, tables=tables, status=status if populated else "empty"
    )


def read(path, member=None, limit=20):
    """Limit only the candidate list. Block statistics need every source row."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    with Archive(path) as archive:
        issues = list(archive.issues)
        result = {
            "status": "missing",
            "path": str(archive.path),
            "member": member or ".",
            "issues": issues,
            "identity": {},
            "tables": {},
            "candidates": [],
            "candidate_count": 0,
        }
        options = list(_options(archive, member))
        candidates = [leaf.path for leaf, *_ in options]
        single = member is None and len(options) == 1
        for leaf, prefix, csvs, dbs in options:
            files = [name for name in csvs + dbs if prefix + name == member]
            if not files and member != leaf.path and not single:
                continue
            result["member"] = leaf.path
            try:
                _load(leaf, csvs, dbs, files[0] if files else None, result)
            except _TooLarge as exc:
                issues.append(f"{exc}. No rows returned. Try a single --member.")
                result["status"] = "partial"
            except _Ambiguous as exc:
                issues.append(str(exc))
                result["status"] = "ambiguous"
            except _INVALID as exc:
                issues.append(str(exc))
                return result
            else:
                return result
            candidates = [prefix + name for name in csvs + dbs]
            break
        else:
            if member is None and len(options) > 1:
                result["status"] = "ambiguous"
        result.update(candidates=candidates[:limit], candidate_count=len(candidates))
        return result
