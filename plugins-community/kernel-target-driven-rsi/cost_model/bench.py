# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Offline adapters for CANN Bench case manifests."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from math import isfinite, log, prod
from pathlib import Path

from cost_model import (
    Buffer,
    Case,
    CasePlan,
    CostModel,
    MathGraph,
    Node,
    OperatorPlan,
    Phase,
    Primitive,
    Profile,
    Slice,
    Step,
    TensorType,
    WorkGroup,
)
from cost_model.cli_output import write_json_line
from cost_model.graph import DTYPE_BYTES


def exp_workload(
    name, shape, dtype, attrs, *, omit_unit_scale=True, omit_zero_shift=False
):
    if set(attrs) - {"base", "scale", "shift"}:
        raise ValueError(f"{name}: unknown Exp attributes {attrs}")
    base, scale, shift = (
        attrs.get(key, default)
        for key, default in (("base", -1), ("scale", 1), ("shift", 0))
    )
    if any(
        type(v) not in (int, float) or not isfinite(v) for v in (base, scale, shift)
    ):
        raise ValueError(f"{name}: Exp requires finite numeric attributes")
    src = TensorType(tuple(shape), dtype)
    compute = TensorType(
        src.shape, "float32" if dtype in {"float16", "bfloat16"} else dtype
    )
    nodes = []
    value = "x"

    def add(label, op, result=compute, **attributes):
        nonlocal value
        nodes.append(Node(label, op, (value,), result, attrs=attributes))
        value = label

    if src != compute:
        add("promoted", "Cast")
    if not omit_unit_scale or scale != 1:
        add("scaled", "Muls", scalar=scale)
    # Retain the affine addition even for +0 where signed zero matters
    # to the subsequent multiplication by log(base).
    if not omit_zero_shift or shift != 0:
        add("shifted", "Adds", scalar=shift)
    if base > 0:
        add("based", "Muls", scalar=log(base))
    add("exp", "Exp")
    if src != compute:
        add("result", "Cast", src)
    return MathGraph({"x": src}, tuple(nodes), (value,)), Case(name)


def _is_axis_permutation(perm, rank, attrs):
    if (
        not isinstance(perm, list)
        or any((type(axis) is not int for axis in perm))
        or sorted(perm) != list(range(rank))
    ):
        return False
    return set(attrs) == {"perm"} and bool(rank)


def _supports_transpose_tile(rank, shape, perm, dtype):
    if rank != 2 or any((dim % 16 for dim in shape)):
        return False
    return not (perm != [1, 0] or dtype not in {"float16", "bfloat16"})


def transpose_tile(shape, dtype, attrs, device):
    perm = attrs.get("perm")
    rank = len(shape)
    if not _is_axis_permutation(perm, rank, attrs):
        return "invalid dense transpose permutation"
    stride = DTYPE_BYTES[dtype]
    # If a trailing suffix stays contiguous, a permutation only changes
    # the global offset of each segment.
    suffix = rank
    while suffix and perm[suffix - 1] == suffix - 1:
        suffix -= 1
    elements = prod(shape[suffix:])
    dma = device.dma_alignment_bytes
    if elements * stride % dma == 0 and elements * stride <= device.ub_bytes:
        read = Primitive.tile("GM->UB", dtype, dtype, elements, dma)
        write = Primitive.tile("UB->GM", dtype, dtype, elements, dma)
        span = (Slice("x", 0, elements),)
        return (
            prod(shape[:suffix]),
            (Buffer("x", dtype, elements),),
            (Step("read", read, writes=span), Step("write", write, reads=span)),
        )
    if not _supports_transpose_tile(rank, shape, perm, dtype):
        return "transpose requires a DMA-aligned contiguous suffix or aligned 2D 16-bit 16x16 blocks"
    read = Primitive.tile("GM->UB", dtype, dtype, 16, dma)
    moved = Primitive.tile("Transpose16", dtype, dtype, 256, device.ub_alignment_bytes)
    write = Primitive.tile("UB->GM", dtype, dtype, 16, dma)
    steps = [
        Step(
            f"read{row}",
            read,
            writes=(Slice("x", 16 * row, 16),),
            gm_offset_bytes=row * shape[1] * stride,
        )
        for row in range(16)
    ]
    steps.append(Step("transpose", moved, (Slice("x", 0, 256),), (Slice("y", 0, 256),)))
    steps.extend(
        Step(
            f"write{row}",
            write,
            reads=(Slice("y", 16 * row, 16),),
            gm_offset_bytes=row * shape[0] * stride,
        )
        for row in range(16)
    )
    return (
        prod(shape) // 256,
        (Buffer("x", dtype, 256), Buffer("y", dtype, 256)),
        tuple(steps),
    )


def _transpose_case(name, shape, dtype, attrs, device, slots, core_limit):
    tile = transpose_tile(shape, dtype, attrs, device)
    if isinstance(tile, str):
        return CasePlan(name, (), unsupported_reason=tile)
    total, allocations, steps = tile
    cores = min(total, core_limit)
    base, extra = divmod(total, cores)
    groups = tuple(
        WorkGroup(allocations, tuple(steps), tiles, active, slots)
        for tiles, active in ((base + 1, extra), (base, cores - extra))
        if active
    )
    return CasePlan(name, (Phase(groups),))


def transpose_plans(cases, device):
    """Tile dense permutations using contiguous segments or vector blocks."""
    plans = []
    for slots in (1, 2):
        for core_limit in sorted({1, device.vector_cores}):
            result = [_transpose_case(*row, device, slots, core_limit) for row in cases]
            plans.append(
                OperatorPlan(
                    f"transpose/{slots}-slots/{core_limit}-cores", tuple(result)
                )
            )
    return plans


def read_cases(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = {"operator", "case_id", "input_shape", "dtype", "attrs"}
        if not reader.fieldnames or not fields <= set(reader.fieldnames):
            raise ValueError("CANN Bench cases.csv lacks required fields")
        return tuple(
            (
                row["operator"],
                row["case_id"],
                json.loads(row["input_shape"]),
                json.loads(row["dtype"]),
                json.loads(row["attrs"]),
            )
            for row in reader
        )


def _supports_unary_case(name, shapes, dtypes, attrs):
    if not name or len(shapes) != 1 or len(dtypes) != 1:
        return False
    if not isinstance(shapes[0], list) or any(
        (type(dim) is not int or dim <= 0 for dim in shapes[0])
    ):
        return False
    return dtypes[0] in DTYPE_BYTES and isinstance(attrs, dict)


def evaluate_cases(model, rows, device_id=None):
    rows = tuple(rows)
    operators = {op for op, *_ in rows}
    if len(operators) != 1:
        raise ValueError("cases.csv must contain exactly one operator")
    operator = operators.pop()
    if operator.casefold() not in {"exp", "transpose"}:
        cases = tuple(
            CasePlan(
                name,
                (),
                unsupported_reason=f"{operator} requires an explicit device-execution-plan handoff",
            )
            for _, name, *_ in rows
        )
        return model.evaluate_plans(
            (OperatorPlan(operator, cases),), device_id=device_id
        )

    parsed = []
    for _, name, shapes, dtypes, attrs in rows:
        if not _supports_unary_case(name, shapes, dtypes, attrs):
            raise ValueError(
                f"{name}: expected one typed dense tensor and an attributes object"
            )
        parsed.append((name, shapes[0], dtypes[0], attrs))
    if operator.casefold() == "exp":
        return model.evaluate_cases(
            (exp_workload(*row) for row in parsed), device_id=device_id
        )
    return model.evaluate_plans(
        transpose_plans(parsed, model.profile.device), device_id=device_id
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    from cost_model.cli import (
        add_measurement_options,
        evaluation_document,
        pointwise_option,
    )

    add_measurement_options(parser)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--device")
    parser.add_argument("--tiles", type=int, nargs="+", default=(256, 1024, 4096))
    parser.add_argument(
        "--cores", type=int, nargs="+", help="core limits for automatic graph search"
    )
    args = parser.parse_args()
    try:
        from cost_model.residual import ResidualModel

        model = CostModel(
            Profile.load(args.profile),
            args.tiles,
            core_limits=args.cores,
            residual_model=ResidualModel.load(args.residual_model),
            pointwise_model=pointwise_option(args),
        )
        result = evaluate_cases(model, read_cases(args.cases), args.device)
        document = evaluation_document(result, args)
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        parser.exit(2, f"evaluation failed: {exc}\n")
    write_json_line(document, sys.stdout, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
