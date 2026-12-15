# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Lower one tile to an ordered action DAG and a concrete UB allocation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cached_property
from math import lcm

from .graph import DTYPE_BYTES, MathGraph, Specialized
from .operations import PIPES, allocation_bytes
from .profile import Device, Primitive


class InvalidPlan(ValueError):
    pass


@dataclass(frozen=True)
class Action:
    key: Primitive
    pipe: str
    depends_on: tuple[int, ...]
    value: str = ""
    ub_destination: str | None = None


@dataclass(frozen=True)
class Tile:
    actions: tuple[Action, ...]
    ub_bytes: int
    local_bytes: dict[str, int] | None = None
    independent_io_queues: bool = False

    @cached_property
    def entry_pipes(self):
        return {action.pipe for action in self.actions if not action.depends_on}

    @cached_property
    def completion_pipes(self):
        depended_on = {dep for action in self.actions for dep in action.depends_on}
        return {
            action.pipe
            for index, action in enumerate(self.actions)
            if index not in depended_on
        }


class UBAllocator:
    def __init__(self, alignment: int):
        self.alignment = alignment
        self.live = {}
        self.peak = 0

    def allocate(self, name: str, size: int):
        size = allocation_bytes(size, self.alignment)
        offset = 0
        for start, end in sorted(self.live.values()):
            if start - offset >= size:
                break
            offset = end
        self.live[name] = (offset, offset + size)
        self.peak = max(self.peak, offset + size)

    def release(self, name: str):
        del self.live[name]


def storage_schedule(case, graph, policies):
    """Materialize extra pure producers immediately before their later consumers."""
    producers = {node.name: node for node in case.nodes}
    consumed = {arg for node in case.nodes for arg in node.inputs}
    for name, policy in policies.items():
        if name not in producers or not isinstance(policy, str):
            raise InvalidPlan(
                "storage policies require graph results and named policies"
            )
        if policy.startswith("reuse:"):
            source = policy[6:]
            if (
                source not in producers[name].inputs
                or case.types[name] != case.types[source]
                or producers[name].op
                not in {"Abs", "Adds", "Muls", "Add", "Mul", "Sub"}
            ):
                raise InvalidPlan(f"{name}: unsupported in-place operand")
        elif (
            policy not in {"keep", "spill", "recompute"}
            or name not in consumed
            or name in graph.outputs
        ):
            raise InvalidPlan(
                f"{name}: expected a storage policy on an intermediate result"
            )
    types = dict(case.types)
    scheduled, seen = [], set()

    def inputs_for(node):
        inputs = {}
        for name in dict.fromkeys(node.inputs):
            value = name
            if policies.get(name) == "recompute" and name in seen:
                producer = producers[name]
                args = inputs_for(producer)
                value = f"{name}#recompute{len(scheduled)}"
                while value in types:
                    value += "#"
                types[value] = types[name]
                scheduled.append(replace(producer, name=value, inputs=args))
            seen.add(name)
            inputs[name] = value
        return tuple(inputs[name] for name in node.inputs)

    for node in case.nodes:
        args = inputs_for(node)
        scheduled.append(replace(node, inputs=args))
    return replace(case, types=types, nodes=tuple(scheduled))


def _supports_unary_lowering(spill, graph, fp32_scratch_buffers):
    if spill or len(graph.inputs) != 1 or len(graph.outputs) != 1:
        return False
    return not (
        type(fp32_scratch_buffers) is not int or fp32_scratch_buffers not in (1, 2)
    )


def _supports_float_scratch(spill, fp32_scratch_buffers, graph, case):
    if (
        spill
        or type(fp32_scratch_buffers) is not int
        or fp32_scratch_buffers not in (1, 2)
    ):
        return False
    if len(graph.inputs) != 1 or len(graph.outputs) != 1:
        return False
    return not any((spec.dtype != "float32" for spec in case.types.values()))


def _has_cast_boundaries(nodes, case, dtype):
    if len(nodes) < 3 or nodes[0].op != "Cast" or nodes[-1].op != "Cast":
        return False
    return not (
        case.types[nodes[0].name].dtype != "float32"
        or case.types[nodes[-1].name].dtype != dtype
    )


def _verify_fixed_exp_chain(spill, graph, fp32_scratch_buffers, case):
    if not _supports_unary_lowering(spill, graph, fp32_scratch_buffers):
        raise InvalidPlan(
            "exp_fixed requires one input/output, no spill and one or two FP32 scratch buffers"
        )
    source = next(iter(graph.inputs))
    dtype = case.types[source].dtype
    half = dtype in {"float16", "bfloat16"}
    if dtype not in {"float32", "float16", "bfloat16"} or (
        half and fp32_scratch_buffers != 2
    ):
        raise InvalidPlan(
            "exp_fixed half/BF16 requires two FP32 scratch buffers per slot"
        )
    nodes = case.nodes
    promoted = half and nodes[0].op == "Cast"
    if promoted:
        if not _has_cast_boundaries(nodes, case, dtype):
            raise InvalidPlan("exp_fixed requires FP32 promotion and a final cast back")
        arithmetic = nodes[1:-1]
    else:
        arithmetic = nodes
    if (
        not arithmetic
        or arithmetic[-1].op != "Exp"
        or any(n.op not in {"Adds", "Muls"} for n in arithmetic[:-1])
    ):
        raise InvalidPlan("exp_fixed requires a scalar affine chain followed by Exp")
    for node in nodes:
        if node.inputs != (source,):
            raise InvalidPlan("exp_fixed requires a linear unary graph")
        if node in arithmetic and case.types[node.name].dtype != (
            "float32" if promoted else dtype
        ):
            raise InvalidPlan(
                "exp_fixed arithmetic dtype differs from the selected graph"
            )
        source = node.name
    if graph.outputs != (source,):
        raise InvalidPlan("exp_fixed requires its final node as output")
    return nodes


def _emit_fixed_exp(
    graph, memory, size, fp32_scratch_buffers, elements, add, nodes, actions
):
    source = next(iter(graph.inputs))
    memory.allocate("input", size(source))
    memory.allocate("output", size(source))
    for index in range(fp32_scratch_buffers):
        memory.allocate(f"scratch{index}", 4 * elements)
    deps = (add("GM->UB", source, (), destination="input"),)
    for index, node in enumerate(nodes):
        destination = (
            "output"
            if index == len(nodes) - 1
            else f"scratch{index % fp32_scratch_buffers}"
        )
        deps = (add(node.op, node.name, deps, source, destination),)
        source = node.name
    add("UB->GM", source, deps)
    return Tile(tuple(actions), memory.peak)


def _verify_fp32_scratch_chain(spill, fp32_scratch_buffers, graph, case):
    if not _supports_float_scratch(spill, fp32_scratch_buffers, graph, case):
        raise InvalidPlan(
            "fixed scratch supports one FP32 input/output without GM spills"
        )
    source = next(iter(graph.inputs))
    for node in case.nodes[:-1]:
        if node.inputs != (source,) or node.op not in {"Adds", "Muls"}:
            raise InvalidPlan(
                "fixed scratch requires a linear FP32 Adds/Muls chain before Exp"
            )
        source = node.name
    final = case.nodes[-1]
    if final.op != "Exp" or final.inputs != (source,) or graph.outputs != (final.name,):
        raise InvalidPlan("fixed scratch requires a single final Exp")
    return final


def _emit_fp32_chain(
    graph, fp32_scratch_buffers, memory, size, add, case, final, actions
):
    source = next(iter(graph.inputs))
    for buffer in (
        "input",
        "output",
        *(f"scratch{i}" for i in range(fp32_scratch_buffers)),
    ):
        memory.allocate(buffer, size(source))
    deps = (add("GM->UB", source, (), destination="input"),)
    for index, node in enumerate(case.nodes[:-1]):
        # Single scratch uses complete aliasing for the scalar passes.
        # Each vector repeat reads and writes the same disjoint lanes.
        destination = f"scratch{index % fp32_scratch_buffers}"
        deps = (add(node.op, node.name, deps, source, destination),)
        source = node.name
    result = add(final.op, final.name, deps, source, "output")
    add("UB->GM", final.name, (result,))
    return Tile(tuple(actions), memory.peak)


class _TileLowerer:
    def __init__(self, graph, case, device, elements):
        self.graph = graph
        self.case = case
        self.device = device
        self.elements = elements
        self.memory = UBAllocator(
            lcm(self.device.ub_alignment_bytes, self.device.dma_alignment_bytes)
        )
        self.actions = []
        self.barrier = ()
        self.outputs = set(self.graph.outputs)
        self.last_use = {
            arg: index
            for index, node in enumerate(self.case.nodes)
            for arg in node.inputs
        }
        self.spilled = set()

    def size(self, name):
        return DTYPE_BYTES[self.case.types[name].dtype] * self.elements

    def add(self, op, name, deps, source=None, destination=None):
        dtype = self.case.types[source or name].dtype
        out_dtype = self.case.types[name].dtype
        pipe = PIPES[op]
        alignment = self.device.ub_alignment_bytes
        if op in {"GM->UB", "UB->GM"}:
            alignment = self.device.dma_alignment_bytes
            if self.size(name) % alignment:
                raise InvalidPlan(
                    f"{name}: transfer size {self.size(name)} B violates {alignment} B DMA alignment"
                )
        key = Primitive.tile(op, dtype, out_dtype, self.elements, alignment)
        waits = []
        for dep in dict.fromkeys(deps):
            upstream = self.actions[dep].pipe
            if upstream != pipe:
                waits.append(len(self.actions))
                self.actions.append(
                    Action(Primitive("Sync", path=f"{upstream}->{pipe}"), pipe, (dep,))
                )
            else:
                waits.append(dep)
        self.actions.append(Action(key, pipe, tuple(waits), name, destination))
        return len(self.actions) - 1

    def lower_nodes(self, storage, spill):
        original_inputs = (
            {node.name: node.inputs for node in self.graph.nodes} if storage else {}
        )
        for index, node in enumerate(self.case.nodes):
            self._lower_node(node, index, storage, original_inputs, spill)
        # Permit graph outputs that alias inputs by materializing them in the same
        # output convention as computed results.
        for name in self.graph.outputs:
            if name in self.graph.inputs:
                self.memory.allocate(name, self.size(name))
                read = self.add("GM->UB", name, self.barrier)
                self.barrier = (self.add("UB->GM", name, (read,)),)
                self.memory.release(name)
        return Tile(tuple(self.actions), self.memory.peak)

    def _lower_node(self, node, index, storage, original_inputs, spill):
        # Each phase starts after the preceding phase, so released UB addresses
        # are safe to reuse even when producer and consumer have different pipes.
        deps = self.barrier
        inputs = tuple(dict.fromkeys(node.inputs))
        for name in inputs:
            if name not in self.memory.live:
                self.memory.allocate(name, self.size(name))
                deps = (self.add("GM->UB", name, deps),)
        policy = storage.get(node.name, "keep")
        if policy.startswith("reuse:"):
            name = node.inputs[original_inputs[node.name].index(policy[6:])]
            if (
                name not in inputs
                or self.last_use[name] != index
                or name in self.graph.outputs
            ):
                raise InvalidPlan(
                    f"{node.name}: reused operand must be at its last use"
                )
            self.memory.live[node.name] = self.memory.live.pop(name)
        else:
            self.memory.allocate(node.name, self.size(node.name))
        result = self.add(node.op, node.name, deps, node.inputs[0])
        keep = node.name in self.last_use
        if (spill or policy == "spill") and keep:
            self.spilled.add(node.name)
        if node.name in self.outputs or node.name in self.spilled:
            result = self.add("UB->GM", node.name, (result,))
        self.barrier = (result,)
        for name in inputs:
            if name in self.memory.live and (
                self.last_use[name] == index or name in self.spilled
            ):
                self.memory.release(name)
        if not keep or node.name in self.spilled:
            self.memory.release(node.name)


def lower(
    graph: MathGraph,
    case: Specialized,
    device: Device,
    elements: int,
    spill: bool,
    fp32_scratch_buffers: int | None = None,
    buffer_policy: str = "graph_liveness",
    storage=None,
) -> Tile:
    if storage is not None and not isinstance(storage, dict):
        raise InvalidPlan("storage must map result names to policies")
    storage = storage or {}
    case = _apply_storage_overrides(
        storage, spill, fp32_scratch_buffers, buffer_policy, case, graph
    )
    lowerer = _TileLowerer(graph, case, device, elements)
    if not isinstance(buffer_policy, str) or buffer_policy not in {
        "graph_liveness",
        "exp_fixed",
    }:
        raise InvalidPlan(f"unknown buffer policy {buffer_policy!r}")
    if buffer_policy == "exp_fixed":
        nodes = _verify_fixed_exp_chain(spill, graph, fp32_scratch_buffers, case)
        return _emit_fixed_exp(
            graph,
            lowerer.memory,
            lowerer.size,
            fp32_scratch_buffers,
            elements,
            lowerer.add,
            nodes,
            lowerer.actions,
        )

    if fp32_scratch_buffers is not None:
        final = _verify_fp32_scratch_chain(spill, fp32_scratch_buffers, graph, case)
        return _emit_fp32_chain(
            graph,
            fp32_scratch_buffers,
            lowerer.memory,
            lowerer.size,
            lowerer.add,
            case,
            final,
            lowerer.actions,
        )

    return lowerer.lower_nodes(storage, spill)


def _apply_storage_overrides(
    storage, spill, fp32_scratch_buffers, buffer_policy, case, graph
):
    if storage:
        if (
            spill
            or fp32_scratch_buffers is not None
            or buffer_policy != "graph_liveness"
        ):
            raise InvalidPlan(
                "per-result storage requires graph_liveness and no global spill"
            )
        case = storage_schedule(case, graph, storage)
    return case
