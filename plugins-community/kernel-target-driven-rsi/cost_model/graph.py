# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Typed, shape-specialized elementwise graphs."""

from __future__ import annotations

from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from math import isfinite, prod
from numbers import Real
from typing import Mapping

from .operations import BITWISE_OPS, ELEMENTWISE as ARITY, FLOAT_OPS, SCALAR_OPS

DTYPE_BYTES = {
    "float16": 2,
    "bfloat16": 2,
    "float32": 4,
    "int8": 1,
    "uint8": 1,
    "int16": 2,
    "int32": 4,
    "int64": 8,
    "uint16": 2,
    "uint32": 4,
    "float64": 8,
    "bool": 1,
}
FLOATS = {"float16", "bfloat16", "float32"}


class Unsupported(ValueError):
    """A graph or case lies outside the supported elementwise subset."""


@dataclass(frozen=True)
class TensorType:
    shape: tuple[int | str, ...]
    dtype: str


@dataclass(frozen=True)
class Node:
    name: str
    op: str
    inputs: tuple[str, ...]
    result: TensorType
    after: tuple[str, ...] = ()
    attrs: Mapping[str, str | float] = field(default_factory=dict)


@dataclass(frozen=True)
class MathGraph:
    inputs: Mapping[str, TensorType]
    nodes: tuple[Node, ...]
    outputs: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    name: str
    dimensions: Mapping[str, int] = field(default_factory=dict)
    dtypes: Mapping[str, str] = field(default_factory=dict)
    attrs: Mapping[str, Mapping[str, str | float]] = field(default_factory=dict)
    weight: float = 1.0
    gm_alignment_bytes: int | None = None


@dataclass(frozen=True)
class Specialized:
    nodes: tuple[Node, ...]
    types: dict[str, TensorType]
    elements: int


def _is_scalar_attribute(attrs, scalar):
    if set(attrs) != {"scalar"}:
        return False
    return (
        isinstance(scalar, Real)
        and (not isinstance(scalar, bool))
        and bool(isfinite(scalar))
    )


def _order_graph_nodes(graph, types, case):
    nodes = {}
    for node in graph.nodes:
        if node.name in types or node.name in nodes:
            raise Unsupported(f"duplicate value {node.name!r}")
        if node.op not in ARITY:
            raise Unsupported(f"{node.name}: operation {node.op!r} is unsupported")
        if len(node.inputs) != ARITY[node.op]:
            raise Unsupported(f"{node.name}: {node.op} expects {ARITY[node.op]} inputs")
        nodes[node.name] = node
    if not nodes or not graph.outputs or len(set(graph.outputs)) != len(graph.outputs):
        raise Unsupported("a graph needs operations and distinct outputs")
    all_values = set(types) | nodes.keys()
    if set(graph.outputs) - all_values or set(case.attrs) - nodes.keys():
        raise Unsupported("unknown output or case attribute target")
    sorter = TopologicalSorter()
    for node in graph.nodes:
        if set(node.inputs) - all_values or set(node.after) - nodes.keys():
            raise Unsupported(f"{node.name}: unknown data or ordering dependency")
        sorter.add(
            node.name, *(name for name in (*node.inputs, *node.after) if name in nodes)
        )
    try:
        order = tuple(sorter.static_order())
    except CycleError as exc:
        raise Unsupported("cyclic graph dependencies") from exc

    return nodes, order


def _specialize_tensor_types(graph, case, types):
    for name, spec in (
        *graph.inputs.items(),
        *((n.name, n.result) for n in graph.nodes),
    ):
        shape = tuple(
            case.dimensions.get(dim) if isinstance(dim, str) else dim
            for dim in spec.shape
        )
        dtype = case.dtypes.get(spec.dtype, spec.dtype)
        if (
            any(type(dim) is not int or dim <= 0 for dim in shape)
            or dtype not in DTYPE_BYTES
        ):
            raise Unsupported(
                f"{name}: unresolved or unsupported type {shape}, {dtype}"
            )
        types[name] = TensorType(shape, dtype)


def _specialize_operators(order, nodes, types, case):
    specialized = []
    for name in order:
        node = nodes.get(name)
        if node is None:
            raise Unsupported(f"missing graph node {name!r}")
        args = tuple(types[value] for value in node.inputs)
        out = types[name]
        attrs = {**node.attrs, **case.attrs.get(name, {})}
        if node.op == "Cast":
            if set(attrs) - {"rounding"} or attrs.get("rounding", "native") != "native":
                raise Unsupported(f"{name}: unsupported Cast attributes {attrs}")
        elif node.op in SCALAR_OPS:
            scalar = attrs.get("scalar")
            if not _is_scalar_attribute(attrs, scalar):
                raise Unsupported(
                    f"{name}: {node.op} expects a finite scalar attribute"
                )
        elif attrs:
            raise Unsupported(f"{name}: unsupported {node.op} attributes {attrs}")
        if any(arg.shape != out.shape for arg in args):
            raise Unsupported(f"{name}: broadcasting or reshaping is unsupported")
        if node.op != "Cast" and any(arg.dtype != out.dtype for arg in args):
            raise Unsupported(f"{name}: use explicit Cast for mixed dtypes")
        if node.op in FLOAT_OPS and out.dtype not in FLOATS:
            raise Unsupported(f"{name}: {node.op} needs a floating dtype")
        if node.op in BITWISE_OPS and out.dtype not in {"int16", "int32"}:
            raise Unsupported(f"{name}: {node.op} needs a supported integer dtype")
        specialized.append(node)

    return specialized


def specialize(graph: MathGraph, case: Case) -> Specialized:
    types = dict(graph.inputs)
    nodes, order = _order_graph_nodes(graph, types, case)
    _specialize_tensor_types(graph, case, types)
    specialized = _specialize_operators(order, nodes, types, case)
    active = {
        *graph.outputs,
        *nodes,
        *(value for node in graph.nodes for value in node.inputs),
    }
    shapes = {types[name].shape for name in active}
    if len(shapes) != 1:
        raise Unsupported("one common active tensor shape is required")
    if not isfinite(case.weight) or case.weight <= 0:
        raise Unsupported("case weight must be finite and positive")
    return Specialized(tuple(specialized), types, prod(shapes.pop()))
