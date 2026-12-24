# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Read a single launch's PC samples or pipe ratios from an existing capture."""

import csv
import io
import json
import math
import re
import sqlite3
from collections import defaultdict

from prof_archive import Archive, open_db
from prof_fields import launch_key
from prof_msop_blocks import VISUALIZE
from prof_pc import read_pc

PIPE_FIELD = re.compile(
    r"(ai[cv]?_(?:scalar|mte[123]|cube|vec|fixpipe))_(?:ratio|time)$"
)
CSV_NAMES = {
    "pipes": re.compile(r"PipeUtilization(?:_[0-9]+)?\.csv$", re.IGNORECASE),
    "pc": re.compile(r"pc_?sampling(?:_[0-9]+)?\.csv$", re.IGNORECASE),
}
INVALID = (OSError, ValueError, csv.Error, sqlite3.Error, RecursionError)


def _sources(archive, view):
    """A PC database can contain extra counters even if a sampling CSV exists."""
    for leaf in archive.leaves:
        prefix = "" if leaf.path == "." else leaf.path + "/"
        csvs = {f for f in leaf.files if CSV_NAMES[view].fullmatch(f)}
        for name in leaf.files:
            binary = view == "pc" and VISUALIZE.fullmatch(name)
            if not (binary or leaf.is_sqlite(name) or name.lower().endswith(".csv")):
                continue
            if view == "pc":
                preferred = bool(
                    binary or re.fullmatch(r"summary(?:_\d+)?\.db", name, re.IGNORECASE)
                )
            else:
                preferred = not csvs and name.lower() == "summary.db"
            yield (
                prefix + name,
                leaf,
                name,
                archive.kind == "file" or name in csvs or preferred,
            )


def _number(raw):
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _merge_identity(identity, row, issues):
    for key, value in row.items():
        field = launch_key(key)
        if not field or value is None:
            continue
        val = str(value).strip()
        previous = identity.setdefault(field, val)
        if previous != val:
            issues.append(
                f"{field} conflict: {previous!r} vs {val!r}, skipping task-level annotations"
            )
            return False
    return True


def _summary(leaf, result, issues):
    # Preserve task-level values separately from block-level arithmetic.
    paths = [f for f in leaf.files if f.lower() == "summary.jsonl"]
    if not paths:
        return {}, []
    if len(paths) != 1:
        issues.append("multiple summary files, skipping task-level annotations")
        return {}, []
    result["summary_file"] = paths[0]
    if sum(bool(CSV_NAMES["pipes"].fullmatch(f)) for f in leaf.files) > 1:
        issues.append(
            "multiple PipeUtilization files in leaf, task summary not attributed to selected file"
        )
        return {}, []
    return _read_summary(leaf, paths[0], result["identity"].copy(), issues)


def _read_summary(leaf, path, identity, issues):
    hints, summary = [], []
    tasks = 0
    try:
        for line in leaf.read(path).decode("utf-8-sig").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                issues.append("invalid summary row")
                continue
            if not _merge_identity(identity, row, issues):
                return {}, []
            if row.get("category") == "OpInfoSummary":
                tasks += 1
            elif row.get("category") == "PipeUtilization":
                summary.append(row)
            elif row.get("category") == "PerformanceHints" and isinstance(
                row.get("hints"), list
            ):
                hints.extend(h for h in row["hints"] if isinstance(h, str))
    except INVALID as exc:
        issues.append(f"{path}: {exc}")
        return {}, []
    if len(summary) > 1 or tasks > 1:
        issues.append("multiple task summaries, skipping annotations")
        return {}, []
    return (summary[0] if summary else {}), hints


def _pipe_columns(fields, units, issues):
    columns = {}
    for index, col in enumerate(fields):
        key, sep, unit = col.strip().partition("(")
        key = key.strip()
        key = launch_key(key) or key
        if not key:
            continue
        if key in columns:
            raise ValueError(f"duplicate pipe column: {key}")
        columns[key] = (index, unit.rstrip(")").strip() if sep else units.get(key))
    names = sorted({m[1] for key in columns if (m := PIPE_FIELD.fullmatch(key))})
    # Only combine times with a known unit. A dimensionless ratio is in [0, 1] units.
    factors = {"us": 1.0, "µs": 1.0, "ns": 0.001, "ms": 1000.0}
    rates = {}
    for key, (index, unit) in columns.items():
        if key.endswith("_time"):
            factor = factors.get(unit)
        elif key.endswith("_ratio"):
            factor = 1.0 if not unit else 0.01 if unit == "%" else None
        else:
            continue
        if factor is not None:
            rates[key] = (index, factor)
        elif PIPE_FIELD.fullmatch(key) or key in {"aic_time", "aiv_time", "ai_time"}:
            issues.append(f"{key}: unrecognized or absent unit {unit!r}")
    scope = {key: i for key, (i, _) in columns.items() if launch_key(key)}
    return names, rates, scope


def _pipe_values(row, rates):
    values = {}
    invalid = 0
    for key, (i, factor) in rates.items():
        raw = row[i]
        number = _number(raw)
        if number is not None and math.isfinite(number * factor):
            values[key] = number * factor
        elif raw is not None and str(raw).strip().upper() not in {"", "NA", "N/A"}:
            invalid += 1
    return values, invalid


def _pipe_stats(fields, rows, units, issues):
    """Aggregate valid block ratios and paired times independently by engine."""
    names, rates, scope = _pipe_columns(fields, units, issues)
    if not names:
        return {"status": "missing_columns", "columns": fields}
    sums = defaultdict(float)
    ratio_rows = defaultdict(int)
    time_rows = defaultdict(int)
    first = None
    count = invalid = 0
    for row in rows:
        count += 1
        if len(row) != len(fields):
            invalid += 1
            continue
        group = {key: str(row[i]).strip() for key, i in scope.items()}
        if first is None:
            first = group
        elif first != group:
            return {
                "status": "ambiguous",
                "reason": "multiple launch identities in pipe rows",
                "conflicting_records": [first, group],
            }
        values, invalid_cells = _pipe_values(row, rates)
        invalid += invalid_cells
        for name in names:
            ratio = values.get(name + "_ratio")
            if ratio is not None:
                sums[name] += ratio
                ratio_rows[name] += 1
            active = values.get(name + "_time")
            total = values.get(name.split("_")[0] + "_time")
            if active is not None and total:
                sums[name + "_active"] += active
                sums[name + "_total"] += total
                time_rows[name] += 1
    if invalid:
        issues.append(f"{invalid} invalid cells or malformed rows excluded")
    return _pipe_report(names, count, first, sums, ratio_rows, time_rows)


def _pipe_report(names, count, first, sums, ratio_rows, time_rows):
    pipes = {}
    for name in names:
        n, m = ratio_rows[name], time_rows[name]
        if not n and not m:
            continue
        active, total = sums[name + "_active"], sums[name + "_total"]
        pipes[name] = {
            "ratio_rows": n,
            "mean_of_ratios_pct": round(100 * sums[name] / n, 6) if n else None,
            "time_rows": m,
            "active_us": round(active, 12) if m else None,
            "total_us": round(total, 12) if m else None,
            "ratio_of_sums_pct": round(100 * active / total, 6) if m else None,
        }
    return {
        "row_count": count,
        "identity": first or {},
        "pipes": pipes,
        "no_valid_values": sorted(set(names) - pipes.keys()),
        "status": "available" if pipes else "no_valid_rows" if count else "empty",
        "basis": {
            "mean_of_ratios_pct": "100 × mean of available block/sub-block ratios",
            "summary_pct": "100 × producer task ratio from this leaf, when attributable. No cross-file summation.",
            "ratio_of_sums_pct": "100 × sum(active_us) / sum(engine_us) on paired rows "
            "with positive engine time. Concurrent blocks can overlap.",
        },
    }


def _pipe_table(db, issues):
    table_names = db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {r[0].lower() for r in table_names}
    if "pipeutilization" not in tables:
        return {"status": "missing_table", "expected": ["PipeUtilization"]}
    units = {}
    if "fieldunitmap" in tables:
        try:
            units = dict(db.execute("SELECT field_name, unit FROM FieldUnitMap"))
        except sqlite3.Error as exc:
            issues.append(f"FieldUnitMap: {exc}")
    rows = db.execute("SELECT * FROM PipeUtilization")
    result = _pipe_stats([d[0] for d in rows.description], rows, units, issues)
    result["table"] = "PipeUtilization"
    return result


def _read_pipes(leaf, name, issues):
    if not leaf.is_sqlite(name):
        with io.TextIOWrapper(
            leaf.open(name), encoding="utf-8-sig", newline=""
        ) as stream:
            reader = csv.reader(stream, strict=True)
            result = _pipe_stats(next(reader, []), reader, {}, issues)
    else:
        with open_db(leaf, name) as db:
            result = _pipe_table(db, issues)
    if "pipes" in result:
        summary, hints = _summary(leaf, result, issues)
        result["producer_hints"] = hints
        for key, values in result["pipes"].items():
            task_ratio = _number(summary.get(key + "_ratio"))
            values["summary_pct"] = (
                round(100 * task_ratio, 6) if task_ratio is not None else None
            )
    return result


def _code_base(archive, leaf, issues):
    # Only follow a dump explicitly present in the supplied directory inventory.
    if archive.kind == "directory":
        dump = leaf.directory / "dump"
        if any(
            item.directory == dump and "pc_start_addr.txt" in item.files
            for item in archive.leaves
        ):
            if sum(1 for n in leaf.files if VISUALIZE.fullmatch(n)) > 1:
                issues.append(
                    "multiple visualize files in leaf; shared code base not attributable"
                )
                return None
            return dump / "pc_start_addr.txt"
    return None


def query(path, *, view, member=None, limit=20, address=None):
    """Never choose the first of multiple launches, or merge unrelated artifacts."""
    if view not in CSV_NAMES or limit <= 0:
        raise ValueError("expected view pc or pipes and a positive limit")
    with Archive(path) as archive:
        issues = list(archive.issues)
        result = {"view": view, "path": str(archive.path), "issues": issues}
        options = list(_sources(archive, view))
        targets = [item for item in options if item[0] == member]
        if not targets:
            targets = [
                item for item in options if item[3] and member in (None, item[1].path)
            ]
        if len(targets) != 1:
            candidates = [key for key, _, _, auto in options if auto]
            return dict(
                result,
                status="ambiguous" if targets else "missing",
                candidates=candidates[:limit],
                candidate_count=len(candidates),
                requested_member=member,
            )
        _, leaf, name, _ = targets[0]
        result.update(member=leaf.path, file=name)
        try:
            if view == "pc" and VISUALIZE.fullmatch(name):
                import prof_msop_pc

                result.update(
                    prof_msop_pc.read_pc(
                        leaf,
                        name,
                        limit=limit,
                        address=address,
                        base_file=_code_base(archive, leaf, issues),
                    )
                )
            elif view == "pc":
                result.update(read_pc(leaf, name, limit=limit, address=address))
            else:
                result.update(_read_pipes(leaf, name, issues))
        except INVALID as exc:
            issues.append(str(exc))
            result.update(status="unavailable")
        if issues and result.get("status") == "available":
            result["status"] = "partial"
        return result
