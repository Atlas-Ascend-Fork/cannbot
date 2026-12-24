# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Read and join block-level PMU tables for one capture without assuming row order."""

import math
import operator
import re
from collections import defaultdict
from difflib import get_close_matches

from prof_block_source import identity_key, read
from prof_stats import summarize

KEYS = ("block_id", "sub_block_id")
DEFAULT_COLUMNS = (
    "aic_time(us)",
    "aiv_time(us)",
    "aic_cube_total_instr_number",
    "aiv_simt_instructions",
    "aiv_simd_instructions",
    "aic_cube_ratio",
    "aic_mte2_ratio",
    "aiv_vec_ratio",
    "aiv_mte3_ratio",
)
OPS = {
    "=": operator.eq,
    "==": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    "<": operator.lt,
    ">=": operator.ge,
    "<=": operator.le,
}
CONDITION = re.compile(r"([^<>=!~]+?)\s*(==|!=|>=|<=|=|>|<|~)\s*(.+)")
NULLS = {"", "NA", "N/A", "NULL", "NONE", "NAN", "INF", "-INF", "+INF"}


def _value(raw):
    if raw is None or isinstance(raw, bytes):
        return None
    text = str(raw).strip()
    if text.upper() in NULLS:
        return None
    try:
        if re.fullmatch(r"[-+]?\d{1,32}", text):
            return int(text)
        number = float(text)
    except ValueError:
        return text
    return number if math.isfinite(number) else None


def _index(source, issues):
    """Return unique rows by (block, sub-block). Duplicate lines stay locatable."""
    indexed = {}
    metrics = defaultdict(list)
    for table, data in source.items():
        fields = data["fields"]
        keys = {re.sub("[ _-]", "", k).lower(): k for k in fields}
        if "blockid" not in keys:
            issues.append(f"{table}: missing block_id, not joined")
            continue
        block = keys["blockid"]
        sub = keys.get("subblockid")
        names = [f for f in fields if f not in (block, sub) and not identity_key(f)]
        for name in names:
            metrics[name].append(table)
        seen = defaultdict(list)
        valid = {}
        for line, row in zip(data["lines"], data["rows"]):
            bid = _value(row[block])
            sid = _value(row[sub]) if sub else None
            missing_sub = sub and sid is None
            if not isinstance(bid, int) or bid < 0 or missing_sub:
                issues.append(f"{table}:{line}: invalid block or sub-block ID")
                continue
            key = (bid, sid)
            seen[key].append(line)
            if len(seen[key]) == 1:
                valid[key] = (line, {name: _value(row[name]) for name in names})
            else:
                valid.pop(key, None)
        for key, lines in seen.items():
            if len(lines) > 1:
                issues.append(
                    f"{table}: duplicate {key} at rows {lines}, excluded from this table"
                )
        indexed[table] = valid
    return indexed, metrics


def _joined_row(key, indexed, metrics, conflicts):
    values = dict(zip(KEYS, key))
    refs = {}
    for table, records in indexed.items():
        record = records.get(key)
        if record is None:
            continue
        line, fields = record
        refs[table] = line
        for field, value in fields.items():
            if len(metrics[field]) > 1 and field in values and values[field] != value:
                conflicts.add(field)
            values[field] = value
            values[f"{table}.{field}"] = value
    return values, refs


def _join(source, result):
    issues = result["issues"]
    indexed, metrics = _index(source, issues)
    keys = sorted(set().union(*indexed.values()), key=lambda k: (k[0], str(k[1])))
    result["tables"] = {}
    for table, data in source.items():
        counts = len(indexed.get(table, {}))
        result["tables"][table] = {
            "file": data["file"],
            "rows": len(data["rows"]),
            "joined": counts,
            "absent": len(keys) - counts,
        }
        if counts != len(keys):
            issues.append(
                f"{table}: {len(keys) - counts} block/sub-block keys not matched"
            )
    conflicts = set()
    rows = []
    for key in keys:
        rows.append(_joined_row(key, indexed, metrics, conflicts))
    # A bare name is unambiguous only if all overlapping cells agree, including NA.
    names = {f"{t}.{k}": [t] for k, tables in metrics.items() for t in tables}
    names.update({k: tables for k, tables in metrics.items() if k not in conflicts})
    for key in sorted(conflicts):
        issues.append(
            f"{key}: conflicting values; qualify with table ({', '.join(metrics[key])})"
        )
    result["columns"] = [
        *KEYS,
        *(k for k in names if k in metrics or k.partition(".")[2] in conflicts),
    ]
    result["total"] = len(rows)
    return rows, names


def _items(names):
    if not names:
        return []
    return list(
        dict.fromkeys(item.strip() for item in names.split(",") if item.strip())
    )


def _column(key, names):
    if key not in names and key not in KEYS:
        choices = [*KEYS, *names]
        hints = [k for k in choices if k.endswith("." + key)] or get_close_matches(
            key, choices
        )
        raise ValueError(f"unknown or ambiguous field {key!r}, candidates: {hints}")
    return key


def _expression(text, names, *, plain=False):
    """Compile a single condition to a closure, never execute user-supplied code."""
    match = CONDITION.fullmatch(text.strip())
    if not match:
        if plain:
            key = _column(text.strip(), names)
            return lambda row: row.get(key)
        raise ValueError(f"expected FIELD OP VALUE in {text!r}")
    name, op, value = match.groups()
    field = _column(name.strip(), names)
    value = value.strip()
    if value[:1] in ('"', "'") and value[-1:] == value[:1]:
        value = value[1:-1]
    elif op != "~":
        value = _value(value)
    if op in ("<", "<=", ">", ">=") and not isinstance(value, (float, int)):
        raise ValueError(f"numeric value expected in {text!r}")

    def compare(row):
        left = row.get(field)
        if left is None and value is not None:
            return None
        if op == "~":
            return value in str(left)
        if op in (">", "<", ">=", "<=") and not isinstance(left, (float, int)):
            return None
        return OPS[op](left, value)

    return compare


def _numeric(values):
    return [v for v in values if isinstance(v, (int, float))]


def _ref(row):
    return {k: row[k] for k in KEYS}


def _distributions(rows, columns, limit):
    out = {}
    for col in columns:
        numeric = [v for v, _ in rows if isinstance(v.get(col), (int, float))]
        nonzero = [v for v in numeric if v[col]]
        missing = sum(v.get(col) is None for v, _ in rows)
        out[col] = {
            "valid": len(numeric),
            "missing": missing,
            "nonnumeric": len(rows) - missing - len(numeric),
            "nonzero": len(nonzero),
            "blocks": [_ref(v) for v in nonzero[:limit]],
            "truncated": len(nonzero) > limit,
            "max_block": _ref(max(numeric, key=lambda r: r[col])) if numeric else None,
        }
    return out


def _stat(values, selected, stats):
    out = {}
    for col in selected:
        cells = [r.get(col) for r in values]
        numbers = _numeric(cells)
        out[col] = {
            "valid": len(numbers),
            "missing": cells.count(None),
            "nonnumeric": len(cells) - cells.count(None) - len(numbers),
            **summarize(numbers, stats),
        }
    return out


def _sort(rows, sort, names):
    # Stable passes, NA last in both directions.
    for text in reversed(_items(sort)):
        key = _column(text.lstrip("+-"), names)
        present = [r for r in rows if r[0].get(key) is not None]
        present.sort(
            key=lambda r, k=key: (isinstance(r[0][k], str), r[0][k]),
            reverse=text.startswith("-"),
        )
        rows = present + [r for r in rows if r[0].get(key) is None]
    return rows


def _select(rows, names, result, source, columns, where, group_by, stats, sort, limit):
    requested = _items(columns)
    available = result["columns"][2:]
    if requested:
        selected = (
            available
            if requested == ["*"]
            else [_column(k, names) for k in requested if k not in KEYS]
        )
    else:
        selected = [k for k in DEFAULT_COLUMNS if k in names] or available[:8]
    checks = [
        _expression(term, names)
        for term in ([where] if isinstance(where, str) else where or [])
    ]
    group = {label: _expression(label, names, plain=True) for label in _items(group_by)}
    stats = _items(stats) or (["min", "mean", "max"] if group else [])
    summarize([], stats)  # Validate before emitting rows, even with no matches.
    filtered = [(v, r) for v, r in rows if all(test(v) for test in checks)]
    filtered = _sort(filtered, sort, names)
    units = {k: source[names[k][0]]["units"].get(k.split(".")[-1]) for k in selected}
    result.update(
        columns_requested=requested or None,
        selected_columns=selected,
        units=units,
        column_sources={k: names[k] for k in selected},
        matched=len(filtered),
        truncated=len(filtered) > limit,
        distribution=_distributions(filtered, selected, limit),
    )
    for column, coverage in result["distribution"].items():
        if coverage["nonnumeric"] and (coverage["valid"] or units.get(column)):
            result["issues"].append(
                f"{column}: {coverage['nonnumeric']} nonnumeric cells excluded from statistics"
            )
    _group_rows(filtered, selected, group, stats, limit, result)
    if result["issues"]:
        result["status"] = "partial"
    elif not filtered:
        result["status"] = "empty"


def _group_rows(filtered, selected, group, stats, limit, result):
    groups = defaultdict(list)
    displayed = []
    for values, refs in filtered:
        key = tuple(fn(values) for fn in group.values())
        if stats:
            groups[key].append(values)
        if len(displayed) < limit:
            displayed.append(
                {
                    **_ref(values),
                    "group": dict(zip(group, key)),
                    "values": {k: values.get(k) for k in selected},
                    "sources": refs,
                }
            )
    result["rows"] = displayed
    summaries = []
    for key, items in list(groups.items())[:limit]:
        summaries.append(
            {
                "key": dict(zip(group, key)),
                "count": len(items),
                "stats": _stat(items, selected, stats),
            }
        )
    result["groups"] = summaries
    result["group_count"] = len(groups)


def query(
    path,
    *,
    member=None,
    columns=None,
    where=None,
    group_by=None,
    stats=None,
    sort=None,
    limit=20,
):
    """Query one launch in a directory, CSV, SQLite DB or npu-rep member."""
    result = read(path, member=member, limit=limit)
    result["view"] = "blocks"
    source = result.pop("tables")
    if source:
        rows, names = _join(source, result)
        try:
            _select(
                rows,
                names,
                result,
                source,
                columns,
                where,
                group_by,
                stats,
                sort,
                limit,
            )
        except ValueError as exc:
            result.update(status="invalid_query", reason=str(exc))
            result["issues"].append(str(exc))
    return result
