# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Execution plan I/O and parameterized expansion."""

import json
import os
import re
import tempfile
from copy import deepcopy
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from .trace import reject_duplicate_keys
from .timebase import fraction_literal


def substitute(value, row):
    if isinstance(value, str):

        def resolve(name):
            if name not in row:
                raise ValueError(f"repeat: missing column {name}")
            return row[name]

        pattern = r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}"
        match = re.fullmatch(pattern, value)
        if match:
            return resolve(match[1])
        return re.sub(pattern, lambda m: str(resolve(m[1])), value)
    if isinstance(value, list):
        return [substitute(x, row) for x in value]
    if isinstance(value, dict):
        return {k: substitute(v, row) for k, v in value.items()}
    return value


def _validate_tiles(extent, tile, rows, index, where, valid, coverage):
    count = (extent + tile - 1) // tile
    seen = set()
    for pos, row in enumerate(rows):
        i = row.get(index) if isinstance(row, dict) else None
        if type(i) is not int or not 0 <= i < count or i in seen:
            raise ValueError(
                f"{where}: row {pos} needs a unique {index} in [0, {count})"
            )
        seen.add(i)
        size = min(tile, extent - i * tile)
        if valid and (type(row.get(valid)) is not int or row[valid] != size):
            raise ValueError(f"{where}: row {pos} needs {valid}={size}")
    if coverage == "complete" and len(rows) != count:
        raise ValueError(f"{where}: expected {count} tiles, got {len(rows)}")


def check_tile_rows(axis, rows, where):
    """Verify one declared iteration axis, including sparse windows and tails."""
    required = {"extent", "tile", "index"}
    if (
        not isinstance(axis, dict)
        or not required <= axis.keys()
        or axis.keys() - required - {"valid", "coverage"}
    ):
        raise ValueError(
            f"{where}: expected extent, tile, index and optional valid, coverage"
        )
    extent, tile = axis["extent"], axis["tile"]
    if any(type(n) is not int or n <= 0 for n in (extent, tile)):
        raise ValueError(f"{where}: extent and tile must be positive integers")
    index, valid = axis["index"], axis.get("valid")
    for key in ("index", "valid"):
        if key in axis and (not isinstance(axis[key], str) or not axis[key].strip()):
            raise ValueError(f"{where}.{key}: expected a column name")
    coverage = axis.get("coverage", "complete")
    if coverage not in ("complete", "partial") or index == valid:
        raise ValueError(
            f"{where}: require complete or partial coverage and distinct columns"
        )
    _validate_tiles(extent, tile, rows, index, where, valid, coverage)


def _expand_table(table, plan):
    for row in table["rows"]:
        if not isinstance(row, dict):
            raise ValueError("repeat.rows entries must be objects")
        for key in ("tasks", "dependencies", "event_dependencies"):
            if key in table:
                plan.setdefault(key, []).extend(substitute(table[key], row))
        for key, entries in table.get("protocols", {}).items():
            plan.setdefault("protocols", {}).setdefault(key, []).extend(
                substitute(entries, row)
            )


def expand(raw):
    plan = deepcopy(raw)
    if not isinstance(plan, dict):
        raise ValueError("expected a plan object")
    for pos, table in enumerate(plan.pop("repeat", [])):
        if set(table) - {
            "rows",
            "tile_axis",
            "tasks",
            "dependencies",
            "event_dependencies",
            "protocols",
        }:
            raise ValueError(
                "repeat: expected rows and task/dependency/protocol prototypes"
            )
        if not isinstance(table.get("rows"), list) or not table["rows"]:
            raise ValueError("repeat.rows needs at least one row")
        if "tile_axis" in table:
            check_tile_rows(
                table["tile_axis"], table["rows"], f"repeat[{pos}].tile_axis"
            )
        _expand_table(table, plan)

    return plan


def dumped(obj):
    def encode(value):
        if isinstance(value, Fraction):
            return fraction_literal(value)
        if isinstance(value, Decimal):
            if not value.is_finite():
                raise ValueError("Expected a finite JSON number")
            return str(value)
        if isinstance(value, dict):
            return (
                "{"
                + ",".join(encode(k) + ":" + encode(v) for k, v in value.items())
                + "}"
            )
        if isinstance(value, (list, tuple)):
            return "[" + ",".join(map(encode, value)) + "]"
        return json.dumps(value, ensure_ascii=False, allow_nan=False)

    return encode(obj) + "\n"


def read_plan(path):
    return parse_plan(path.read_text(encoding="utf-8-sig"))


def parse_plan(source):
    raw = json.loads(
        source, parse_float=Decimal, object_pairs_hook=reject_duplicate_keys
    )
    if not isinstance(raw, dict) or raw.get("version") != 3:
        return json.loads(source, object_pairs_hook=reject_duplicate_keys)
    return raw


def atomic_write(dest, contents):
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", dir=dest.parent, delete=False
    ) as f:
        try:
            f.write(contents)
        except BaseException:
            f.close()
            Path(f.name).unlink(missing_ok=True)
            raise
    try:
        os.replace(f.name, dest)
    finally:
        Path(f.name).unlink(missing_ok=True)
