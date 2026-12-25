#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Check that an ACLNN negative and its passing control isolate one input."""

import ast
import re

from dsl_common import ATTRIBUTE_COLUMNS, attributes, read_cases

SLOTS = {
    "tensor_view_shapes",
    "tensor_dtypes",
    "tensor_formats",
    "tensor_view_strides",
    "tensor_view_offsets",
    "tensor_storage_shapes",
    "scalar_dtypes",
    "scalar_data_ranges",
    "input_data_ranges",
}
# These columns do not affect the arguments submitted to the Host.
METADATA = {"testcase_name", "remark", "absolute_precision", "precision_tolerances"}


SEQUENCE = (ast.List, ast.Tuple)
RANGES = {
    "tensor_view_shapes",
    "tensor_view_strides",
    "tensor_storage_shapes",
    "input_data_ranges",
    "scalar_data_ranges",
}


def distribution(slots, scalar, scalar_count):
    """Infer grouping from explicit declarations, before TTK can broadcast fields."""
    key = "scalar_dtypes" if scalar else "tensor_view_shapes"
    if key not in slots:
        raise ValueError(f"missing explicit {key}")
    if scalar and scalar_count is not None and len(slots[key]) != scalar_count:
        raise ValueError(f"expected {scalar_count} explicit scalar slots")
    counts = []
    for value in slots[key]:
        grouped = isinstance(value, SEQUENCE) and (
            scalar or any(isinstance(item, SEQUENCE) for item in value.elts)
        )
        counts.append(len(value.elts) if grouped else 0)
    return counts


def _list_members(key, label, value, width):
    if not isinstance(value, SEQUENCE) or len(value.elts) != width:
        raise ValueError(f"{label}: expected {width} explicit list members")
    for member, leaf in enumerate(value.elts):
        if key in RANGES and not (
            isinstance(leaf, SEQUENCE)
            or (isinstance(leaf, ast.Constant) and leaf.value is None)
        ):
            raise ValueError(f"{label}: ambiguous list broadcast")
        yield f"{label}[{member}]", ast.dump(leaf)


def slot_fields(slots, scalar_count):
    for key, values in slots.items():
        widths = distribution(slots, key.startswith("scalar_"), scalar_count)
        if len(values) != len(widths):
            raise ValueError(f"{key}: expected {len(widths)} explicit slots")
        for idx, (value, width) in enumerate(zip(values, widths)):
            label = f"{key}[{idx}]"
            if not width:
                yield label, ast.dump(value)
                continue
            yield from _list_members(key, label, value, width)


def fields(row, scalar_count=None):
    result = {f"attributes.{k}": ast.dump(v) for k, v in attributes(row).items()}
    slots = {}
    for key, raw in row.items():
        if key in METADATA or not (raw or "").strip():
            continue
        raw = raw.strip()
        if key in ATTRIBUTE_COLUMNS:
            continue
        if key not in SLOTS:
            result[key] = raw
            continue
        expr = ast.parse(raw, mode="eval").body
        if not isinstance(expr, SEQUENCE):
            raise ValueError(f"expected explicit slot list for {key}")
        if expr.elts:
            slots[key] = expr.elts
    result.update(slot_fields(slots, scalar_count))
    return result


def _check_changes(name, control, factor, before, after):
    changed = set()
    for key in before.keys() | after.keys():
        if before.get(key) != after.get(key):
            changed.add(key)
    allowed = {factor}
    slot = re.fullmatch(r"(\w+)(\[\d+\](?:\[\d+\])?)", factor)
    if slot and slot[1] in SLOTS:
        if slot[1] in {
            "tensor_view_shapes",
            "tensor_view_strides",
            "tensor_view_offsets",
        }:
            allowed.add(f"tensor_storage_shapes{slot[2]}")
    elif not re.fullmatch(r"attributes\.\w+", factor):
        raise ValueError(f"{name}: unsupported invalid_factor {factor!r}")
    if slot and (factor not in before or factor not in after):
        raise ValueError(f"{name}: explicit {factor} required in both rows")
    if factor not in changed or changed - allowed:
        raise ValueError(
            f"{name} vs {control}: expected only {factor}, got {sorted(changed)}"
        )


def _scalar_count(declaration):
    count = declaration.get("scalar_count") or ""
    if not count.isdecimal() or int(count) < 1:
        raise ValueError("scalar factor requires the API scalar_count")
    return int(count)


def verify_pairs(negative, controls, factors):
    if negative.keys() != factors.keys():
        raise ValueError("factor IDs differ from negative cases")
    for name, row in negative.items():
        control = factors[name].get("control_id")
        if control not in controls:
            raise ValueError(f"{name}: missing passing control {control}")
        factor = factors[name].get("invalid_factor") or ""
        try:
            scalar_count = None
            if factor.startswith("scalar_"):
                scalar_count = _scalar_count(factors[name])
            before = fields(controls[control], scalar_count)
            after = fields(row, scalar_count)
        except (ValueError, SyntaxError) as exc:
            raise ValueError(f"{name}: {exc}") from exc
        _check_changes(name, control, factor, before, after)


def verify_binding(factors, guards):
    if factors.keys() != guards.keys():
        raise ValueError("frozen factors and rejection map IDs differ")
    for name, factor in factors.items():
        keys = ["invalid_factor", "control_id"]
        if (factor.get("invalid_factor") or "").startswith("scalar_"):
            keys.append("scalar_count")
        for key in keys:
            if not factor.get(key) or factor[key] != guards[name].get(key):
                raise ValueError(f"{name}: frozen {key} changed")


def load_controls(paths):
    controls = {}
    for path in paths:
        rows = read_cases(path)
        if controls.keys() & rows.keys():
            raise ValueError(f"{path}: ambiguous positive IDs")
        controls.update(rows)
    return controls
