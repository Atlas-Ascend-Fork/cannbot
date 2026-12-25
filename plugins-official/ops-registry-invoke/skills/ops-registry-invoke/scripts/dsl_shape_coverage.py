#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Report distinct input geometries in an ACLNN TTK suite, independently of test IDs."""

import argparse
import ast
import json
import math
from collections import Counter
from pathlib import Path

from dsl_common import attributes, emit, read_cases


def _tuple(value):
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"expected a sequence, got {value!r}")
    return tuple(value)


def _shape(value):
    """Keep scalars, absent optional inputs and TensorList nesting distinct."""
    if value is None:
        return None
    dims = _tuple(value)
    if all(type(d) is int and d >= 0 for d in dims):
        return dims
    if all(item is None or isinstance(item, (tuple, list)) for item in dims):
        return tuple(_shape(item) for item in dims)
    raise ValueError(f"expected concrete tensor dimensions, got {value!r}")


def _tensor_slots(row):
    shapes = _tuple(ast.literal_eval(row["tensor_view_shapes"]))

    def indexes(name):
        raw = ast.literal_eval(row.get(name) or "()")
        # The OpKit template uses a scalar for one output index.
        values = (raw,) if type(raw) is int else _tuple(raw)
        if any(type(i) is not int or not 0 <= i < len(shapes) for i in values):
            raise ValueError(f"invalid {name}: {values}")
        return set(values)

    outputs = indexes("output_tensor_indexes")
    if not outputs:
        raise ValueError("missing output_tensor_indexes")
    inplace = indexes("output_inplace_indexes")
    if not inplace <= outputs:
        raise ValueError("in-place slots must be outputs")
    return shapes, outputs, inplace


def _input_views(row):
    shapes, outputs, inplace = _tensor_slots(row)
    pure_outputs = outputs - inplace
    return [(i, _shape(s)) for i, s in enumerate(shapes) if i not in pure_outputs]


def _empty_strides(dims):
    strides = []
    for start in range(1, len(dims) + 1):
        strides.append(math.prod(max(extent, 1) for extent in dims[start:]))
    return tuple(strides)


def _check_empty_layout(row, shapes, slot, dims):
    # ACL defaults include zero extents. TTK passes those defaults
    # even with explicit strides when view and storage shapes match.
    field_keys = (
        "tensor_view_strides",
        "tensor_view_offsets",
        "tensor_storage_shapes",
    )
    fields = [ast.literal_eval(row.get(key) or "()") for key in field_keys]
    if any(len(_tuple(values)) != len(shapes) for values in fields):
        raise ValueError(
            f"slot {slot} needs explicit strides, offsets and storage shapes"
        )
    strides, offset, storage = (values[slot] for values in fields)
    expected = _empty_strides(dims)
    valid_offset = type(offset) is int and offset == 0
    valid_strides = _tuple(strides) == expected and all(
        type(step) is int for step in strides
    )
    valid_storage = (
        bool(storage)
        and _tuple(storage) != dims
        and all(type(size) is int and size >= 0 for size in storage)
    )
    if not (valid_offset and valid_strides and valid_storage):
        raise ValueError(
            f"slot {slot} needs strides {expected}, zero offset and a distinct storage shape"
        )


def _collect_empty_outputs(name, row, hits):
    shapes, outputs, _ = _tensor_slots(row)
    for slot in hits:
        if slot not in outputs:
            raise ValueError(f"slot {slot} is not an output")
        dims = _shape(shapes[slot])
        if dims is None or 0 not in dims[1:]:
            continue
        _check_empty_layout(row, shapes, slot, dims)
        hits[slot].append(name)


def compact_empty_outputs(path, slots):
    """Check outputs whose contract requires strides based on max(extent, 1)."""
    hits = {slot: [] for slot in slots}
    for name, row in read_cases(path).items():
        try:
            _collect_empty_outputs(name, row, hits)
        except (KeyError, ValueError, TypeError, SyntaxError, IndexError) as exc:
            raise ValueError(f"{path}: {name}: {exc}") from exc
    return hits


def _input_shapes(row):
    inputs = tuple(shape for _, shape in _input_views(row))
    distribution = _tuple(ast.literal_eval(row.get("tensor_list_distribution") or "()"))
    if any(type(n) is not int for n in distribution):
        raise ValueError("invalid tensor_list_distribution")
    return inputs, distribution


def _compact_offset_layout(row, slot, shape, offset):
    storage = _tuple(ast.literal_eval(row.get("tensor_storage_shapes") or "()"))
    strides = _tuple(ast.literal_eval(row.get("tensor_view_strides") or "()"))
    missing_storage = not storage or storage[slot] is None
    missing_strides = not strides or strides[slot] is None
    if missing_storage or missing_strides:
        return False
    dims, steps = _tuple(storage[slot]), _tuple(strides[slot])
    return (
        all(type(size) is int and size > 0 for size in dims)
        and math.prod(dims) >= offset + math.prod(shape)
        and all(type(step) is int for step in steps)
        and steps == tuple(math.prod(shape[idx:]) for idx in range(1, len(shape) + 1))
    )


def _offset_view(row, slot, shape):
    """A compact slice whose offset survives the ACLNN adapter's contiguous shortcut."""
    if shape is None or not all(type(d) is int and d > 0 for d in shape):
        return False
    offsets = _tuple(ast.literal_eval(row.get("tensor_view_offsets") or "()"))
    if not offsets or offsets[slot] is None or offsets[slot] == 0:
        return False
    offset = offsets[slot]
    if type(offset) is not int or offset < 0:
        raise ValueError(f"invalid offset {offset!r} at slot {slot}")
    return _compact_offset_layout(row, slot, shape, offset)


def _collect_offsets(name, row, hits):
    for index, (slot, shape) in enumerate(_input_views(row)):
        if index in hits and _offset_view(row, slot, shape):
            hits[index].append(name)


def offset_cases(path, inputs):
    """Map requested input indexes to tests with an explicit nonzero offset."""
    if not inputs or min(inputs) < 0:
        raise ValueError("expected nonnegative input indexes")
    hits = {idx: [] for idx in inputs}
    for name, row in read_cases(path).items():
        try:
            _collect_offsets(name, row, hits)
        except (KeyError, ValueError, TypeError, SyntaxError, IndexError) as exc:
            raise ValueError(f"{path}: {name}: {exc}") from exc
    return hits


def _load(path, api=None):
    rows = read_cases(path)
    if api is None:
        api = next(iter(rows.values())).get("api_name")
    shapes = {}
    for name, row in rows.items():
        if not api or row.get("api_name") != api:
            raise ValueError(f"{path}: inconsistent api_name for {name}")
        try:
            shapes[name] = _input_shapes(row)
        except (SyntaxError, KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path}: {name}: {exc}") from exc
    return api, shapes


def coverage(cases, against=()):
    api, shapes = _load(cases)
    counts = Counter(shapes.values())
    result = {
        "api_name": api,
        "cases": len(shapes),
        "distinct_input_shapes": len(counts),
        "largest_group": max(counts.values()),
    }
    if against:
        seen = set()
        for src in against:
            _, reference = _load(src, api)
            seen.update(reference.values())
        result["new_input_shapes"] = len(counts.keys() - seen)
        new_ids = [name for name, key in shapes.items() if key not in seen]
        result["new_case_ids"] = new_ids
    return result


def _collect_axis(row, attribute, input_index, seen):
    shape = _input_shapes(row)[0][input_index]
    if shape is None or not all(type(dim) is int for dim in shape):
        raise ValueError("expected an ordinary tensor input")
    rank = len(shape)
    if rank not in seen:
        return
    axis = ast.literal_eval(attributes(row)[attribute])
    if type(axis) is not int or not -rank <= axis < rank:
        raise ValueError(f"invalid scalar {attribute}: {axis!r}")
    if all(shape) and shape[axis] > 1:
        seen[rank].add(axis % rank)


def reduction_axes(paths, attribute, ranks, input_index=0):
    """Return observed nontrivial scalar-axis reductions, normalized by input rank."""
    if input_index < 0 or not ranks or min(ranks) < 1:
        raise ValueError("expected a nonnegative input index and positive ranks")
    seen = {rank: set() for rank in ranks}
    for path in paths:
        for name, row in read_cases(path).items():
            try:
                _collect_axis(row, attribute, input_index, seen)
            except (KeyError, ValueError, TypeError, SyntaxError, IndexError) as exc:
                raise ValueError(f"{path}: {name}: {exc}") from exc
    return {rank: sorted(values) for rank, values in seen.items()}


def _check_coverage(args, result, parser):
    for index, hits in result.get("offset_cases", {}).items():
        if not hits:
            parser.error(f"no compact nonzero-offset case for input {index}")
    if args.min_cases is not None and result["cases"] < args.min_cases:
        parser.error(
            f"expected at least {args.min_cases} executable cases, observed {result['cases']}"
        )
    for rank, axes in result.get("reduction_axes", {}).items():
        if len(axes) != rank:
            parser.error(f"incomplete axis coverage for rank {rank}: observed {axes}")
    if args.require_variation and result["distinct_input_shapes"] < 2:
        parser.error("only one distinct input shape")
    if args.against and not result["new_input_shapes"]:
        parser.error("no new input shape beyond the reference suites")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--min-cases", type=int)
    parser.add_argument("--require-variation", action="store_true")
    parser.add_argument("--against", nargs="+", type=Path)
    parser.add_argument("--axis-attr")
    parser.add_argument("--offset-inputs", type=int, nargs="+")
    parser.add_argument(
        "--compact-empty-outputs",
        type=int,
        nargs="+",
        help="absolute tensor slots requiring max(dim,1) output strides",
    )
    parser.add_argument("--axis-ranks", type=int, nargs="+")
    parser.add_argument("--axis-input", type=int, default=0)
    args = parser.parse_args(argv)
    if args.min_cases is not None and args.min_cases <= 0:
        parser.error("--min-cases must be positive")
    if bool(args.axis_attr) != bool(args.axis_ranks) or (
        args.axis_input and not args.axis_attr
    ):
        parser.error("specify --axis-attr with --axis-ranks")
    try:
        result = coverage(args.cases, args.against)
        if args.offset_inputs:
            result["offset_cases"] = offset_cases(args.cases, args.offset_inputs)
        if args.compact_empty_outputs:
            result["compact_empty_outputs"] = compact_empty_outputs(
                args.cases, args.compact_empty_outputs
            )
        if args.axis_attr:
            result["reduction_axes"] = reduction_axes(
                [args.cases, *(args.against or [])],
                args.axis_attr,
                args.axis_ranks,
                args.axis_input,
            )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    emit(json.dumps(result, ensure_ascii=False))
    _check_coverage(args, result, parser)


if __name__ == "__main__":
    main()
