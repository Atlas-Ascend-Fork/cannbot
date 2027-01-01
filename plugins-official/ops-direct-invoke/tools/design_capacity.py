#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------
"""Deterministic capacity check from design/capacity/input.yaml.

--check evaluates declared buffer formulas at the selected config across every
case and domain extreme, then writes design/capacity/report.txt.
The tool only evaluates data; semantic review of the declarations is separate.
"""

import argparse
import ast
import collections
import logging
from pathlib import Path
import sys

import yaml

LOGGER = logging.getLogger(__name__)
ERROR_LOGGER = logging.getLogger(__name__ + ".errors")

_BINOPS = {
    ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
    ast.Pow: lambda a, b: a ** b,
}
_CMPOPS = {
    ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
    ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
    ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
}
_FUNCS = {"min": min, "max": max}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _parse_expr(expr):
    try:
        return ast.parse(expr, mode="eval")
    except SyntaxError as error:
        raise ValueError(f"invalid expression {expr!r}: {error.msg}") from error


def _eval_binop(op, left, right, expr):
    if isinstance(op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
        raise ValueError(f"division by zero in {expr!r}")
    return _BINOPS[type(op)](left, right)


def safe_eval(expr, variables):
    tree = _parse_expr(expr)

    def variable_value(name):
        if name not in variables:
            raise ValueError(f"unknown variable {name!r} in {expr!r}")
        value = variables[name]
        if not _is_number(value):
            raise ValueError(f"variable {name!r} is not numeric")
        return value

    def call_function(node):
        if node.keywords:
            raise ValueError(f"keyword arguments not allowed in {expr!r}")
        return _FUNCS[node.func.id](*[visit(arg) for arg in node.args])

    def visit(node):
        if isinstance(node, ast.Expression):
            return visit(node.body)
        if isinstance(node, ast.Constant) and _is_number(node.value):
            return node.value
        if isinstance(node, ast.Name):
            return variable_value(node.id)
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _eval_binop(node.op, visit(node.left), visit(node.right), expr)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = visit(node.operand)
            return value if isinstance(node.op, ast.UAdd) else -value
        if isinstance(node, ast.BoolOp):
            values = [visit(item) for item in node.values]
            if isinstance(node.op, ast.And):
                return all(values)
            if isinstance(node.op, ast.Or):
                return any(values)
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _CMPOPS:
            return _CMPOPS[type(node.ops[0])](visit(node.left), visit(node.comparators[0]))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
            return call_function(node)
        raise ValueError(f"unsupported expression in {expr!r}: {ast.dump(node)[:80]}")

    return visit(tree)


def load_input(work):
    path = work / "design/capacity/input.yaml"
    if not path.is_file():
        raise ValueError(f"missing {path}")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("input.yaml must be a mapping")
    for key in ("limits", "buffers", "cases"):
        if not doc.get(key):
            raise ValueError(f"input.yaml requires nonempty {key}")
    return doc


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text")
    return value


def buffer_entries(doc):
    if not isinstance(doc["buffers"], list):
        raise ValueError("buffers must be a list")
    entries = []
    for index, item in enumerate(doc["buffers"]):
        if not isinstance(item, dict):
            raise ValueError(f"buffers[{index}] must be a mapping")
        entries.append({
            "name": text(item.get("name"), f"buffers[{index}].name"),
            "space": text(item.get("space"), f"buffers[{index}].space"),
            "size": text(item.get("size"), f"buffers[{index}].size"),
            "slots": item.get("slots", 1),
        })
    return entries


def instances(doc):
    if not isinstance(doc["cases"], list):
        raise ValueError("cases must be a list")
    rows = []
    for case in doc["cases"]:
        if not isinstance(case, dict):
            raise ValueError("cases entries must be mappings")
        case_id = case.get("case_id")
        if not case_id:
            raise ValueError("cases entries require case_id")
        dims = {key: value for key, value in case.items()
                if key != "case_id" and _is_number(value)}
        if not dims:
            raise ValueError(f"{case_id}: no numeric dims")
        rows.append(("case:" + str(case_id), dims))
    for extreme in doc.get("domain_extremes") or []:
        if not isinstance(extreme, dict) or not extreme.get("name"):
            raise ValueError("domain_extremes entries require name")
        dims = {key: value for key, value in extreme.items()
                if key != "name" and _is_number(value)}
        if not dims:
            raise ValueError(f"{extreme['name']}: no numeric dims")
        rows.append(("extreme:" + str(extreme["name"]), dims))
    return rows


def slot_count(slots, variables):
    if _is_number(slots):
        return slots
    if isinstance(slots, str):
        return safe_eval(slots, variables)
    raise ValueError(f"invalid slots: {slots!r}")


def occupancy(buffers, limits, variables):
    totals = collections.Counter()
    detail = []
    for buf in buffers:
        size = safe_eval(buf["size"], variables)
        count = slot_count(buf["slots"], variables)
        if size <= 0 or count <= 0:
            raise ValueError(f"{buf['name']}: nonpositive size or slots")
        if buf["space"] not in limits:
            raise ValueError(f"{buf['name']}: unknown space {buf['space']!r}")
        totals[buf["space"]] += size * count
        detail.append(f"{buf['name']}={size}x{count}")
    return totals, detail


def check(work, doc):
    if not isinstance(doc["limits"], dict):
        raise ValueError("limits must be a mapping")
    limits = {text(k, "limit name"): v for k, v in doc["limits"].items()}
    if not all(_is_number(v) and v > 0 for v in limits.values()):
        raise ValueError("limits must be positive numbers")
    selected = doc.get("selected") or {}
    if not isinstance(selected, dict):
        raise ValueError("selected must be a mapping")
    buffers = buffer_entries(doc)
    rows = instances(doc)
    lines = [f"capacity check: {len(rows)} instance(s), selected={selected}"]
    failed = []
    for label, dims in rows:
        variables = {**dims, **selected}
        totals, detail = occupancy(buffers, limits, variables)
        status = []
        for space, used in totals.items():
            if used > limits[space]:
                status.append(f"{space} OVER {used}>{limits[space]}")
                failed.append(f"{label}: {space} {used} > limit {limits[space]}")
            else:
                status.append(f"{space} {used}/{limits[space]}")
        lines.append(f"  {label}: {'; '.join(status)} ({', '.join(detail)})")
    transfers = doc.get("transfers") or []
    declared = [t for t in transfers if isinstance(t, dict) and t.get("api")]
    lines.append(f"transfers declared: {len(declared)}/{len(transfers)} entries carry a DSL api")
    if len(declared) != len(transfers):
        failed.append("every transfer entry must declare a DSL api")
    lines.append("RESULT: " + ("FAIL" if failed else "PASS"))
    report = work / "design/capacity/report.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    LOGGER.info("%s", "\n".join(lines))
    for item in failed:
        ERROR_LOGGER.error("capacity: %s", item)
    return 1 if failed else 0


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    ERROR_LOGGER.addHandler(logging.StreamHandler(sys.stderr))
    ERROR_LOGGER.propagate = False
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument(
        "--check", action="store_true", required=True,
        help="evaluate the selected config and write report.txt",
    )
    args = parser.parse_args()
    work = args.work_dir.resolve()
    try:
        doc = load_input(work)
        return check(work, doc)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as error:
        ERROR_LOGGER.error("design-capacity: %s", error)
        return 1


if __name__ == "__main__":
    sys.exit(main())
