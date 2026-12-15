# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Device execution plan shared by generated kernels of different operator families."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import groupby
from math import isfinite

from .evaluate import (
    CaseEstimate,
    GroupSchedule,
    PhaseSchedule,
    estimate,
    estimate_device,
)
from .graph import DTYPE_BYTES, Case, MathGraph, Unsupported, specialize
from .lowering import Action, InvalidPlan, Tile
from .matmul import DenseMatmul
from .operations import (
    CORE_PIPES,
    ELEMENTWISE,
    LOCAL_ALIGNMENT,
    PIPES,
    TRANSFERS,
    allocation_bytes,
    local_alignment,
    transfer_alignment,
)
from .profile import Device, Primitive, Profile


@dataclass(frozen=True)
class Buffer:
    name: str
    dtype: str
    elements: int
    space: str = "UB"
    shape: tuple[int, ...] = ()


@dataclass(frozen=True)
class Slice:
    buffer: str
    offset: int
    elements: int


@dataclass(frozen=True)
class Step:
    id: str
    primitive: Primitive
    reads: tuple[Slice, ...] = ()
    writes: tuple[Slice, ...] = ()
    after: tuple[str, ...] = ()
    pipe: str | None = None
    gm_offset_bytes: int = 0
    parameters: dict[str, str | int | float | bool] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkGroup:
    allocations: tuple[Buffer, ...]
    steps: tuple[Step, ...]
    tiles_per_core: int = 1
    cores: int = 1
    slots: int = 1
    tail_steps: tuple[Step, ...] = ()
    independent_io_queues: bool = False


@dataclass(frozen=True)
class Phase:
    groups: tuple[WorkGroup, ...]
    core_type: str = "Vector"
    launch_blocks: int | None = None
    includes_task_start: bool = False
    dense_matmul: DenseMatmul | None = None


@dataclass(frozen=True)
class CasePlan:
    name: str
    phases: tuple[Phase, ...]
    weight: float = 1.0
    unsupported_reason: str | None = None
    dense_matmul: DenseMatmul | None = None


@dataclass(frozen=True)
class GraphPlan:
    name: str
    graph: MathGraph
    case: Case
    tile_elements: int
    slots: int = 1
    core_limit: int = 1
    spill: bool = False
    tail_policy: str = "aligned"
    fp32_scratch_buffers: int | None = None
    min_elements_per_core: int | None = None
    buffer_policy: str = "graph_liveness"
    storage: dict[str, str] = field(default_factory=dict)

    @property
    def weight(self):
        return self.case.weight


@dataclass(frozen=True)
class PlanVariant:
    name: str
    cases: tuple[CaseEstimate, ...]
    score_ns: float | None
    overlap_score_range_ns: tuple[float, float] | None = None
    predicted_official_score: float | None = None
    official_score_range: tuple[float, float] | None = None


@dataclass(frozen=True)
class OperatorPlan:
    name: str
    cases: tuple[CasePlan | GraphPlan, ...]


def _covers(regions, lo, hi):
    for start, stop in sorted(regions):
        if start > lo:
            break
        lo = max(lo, stop)
        if lo >= hi:
            return True
    return False


def _has_valid_tile_counts(group):
    if type(group.tiles_per_core) is not int or group.tiles_per_core <= 0:
        return False
    return not (type(group.slots) is not int or group.slots not in (1, 2))


def _is_new_typed_buffer(buf, buffers):
    if buf.name in buffers or buf.dtype not in DTYPE_BYTES:
        return False
    return not (type(buf.elements) is not int or buf.elements <= 0)


def _invalid_matrix_shape(buf):
    if not buf.shape:
        return False
    return (
        len(buf.shape) != 2
        or any((type(dim) is not int or dim <= 0 for dim in buf.shape))
        or buf.shape[0] * buf.shape[1] != buf.elements
    )


def _is_valid_span(buf, span):
    if buf is None:
        return False
    if type(span.offset) is not int or type(span.elements) is not int:
        return False
    if span.offset < 0 or span.elements <= 0:
        return False
    return not span.offset + span.elements > buf.elements


def _matches_operand_layout(
    buffer, space, bitcast, signed_index, dtype, span, elements, alignment
):
    if buffer.space != space:
        return False
    if not bitcast and not signed_index and buffer.dtype != dtype:
        return False
    return not (
        not bitcast
        and span.elements != elements
        or span.offset * DTYPE_BYTES[buffer.dtype] % alignment
    )


def _invalid_external_signature(key, signature_pipe, pipe, signature):
    if not key.external:
        return False
    return bool(
        signature_pipe != pipe or (key.op.startswith("Ascend:") and (not signature))
    )


def _is_pipe_only_step(src, core_type, step):
    if src not in CORE_PIPES[core_type]:
        return False
    return not (step.reads or step.writes or step.gm_offset_bytes)


def _is_single_vector_launch(core_type, key, device, group, step):
    if core_type != "Vector" or key.elements > device.vector_cores:
        return False
    if len(group.steps) != 1 or group.cores != 1:
        return False
    if group.slots != 1 or group.tiles_per_core != 1:
        return False
    if step.reads or step.writes or step.gm_offset_bytes:
        return False
    return not group.allocations


def _matches_transfer_layout(step, local_spans, src, dst, key, alignment, gm_alignment):
    if len(step.reads) != (local_spans if src != "GM" else 0) or len(step.writes) != (
        local_spans if dst != "GM" else 0
    ):
        return False
    if key.alignment_bytes != alignment or (
        not key.dma_blocks and key.elements * DTYPE_BYTES[key.dtype] % alignment
    ):
        return False
    if type(step.gm_offset_bytes) is not int or step.gm_offset_bytes < 0:
        return False
    return not (
        step.gm_offset_bytes % gm_alignment
        or ("GM" not in (src, dst) and step.gm_offset_bytes)
    )


@dataclass(frozen=True)
class _StepOperands:
    step: Step
    buffers: dict
    alignments: dict
    device: Device

    def validate(self, core_type, group):
        key = self.step.primitive
        if key.op == "ScalarControl":
            self._scalar_control()
        elif key.op == "Sync":
            self._sync(core_type)
        elif key.op in {"Rendezvous", "SyncAll"}:
            self._barrier(core_type, group)
        elif key.op in TRANSFERS:
            self._transfer()
        elif key.external:
            self._external()
        elif key.op == "MMAD":
            self._mmad()
        else:
            self._vector()

    def region(self, span):
        buf = self.buffers.get(span.buffer)
        if not _is_valid_span(buf, span):
            raise InvalidPlan(f"invalid local slice {span}")
        return span.offset, span.offset + span.elements

    def operand(self, span, space, dtype, elements, alignment):
        self.region(span)
        buffer = self.buffers[span.buffer]
        view = self.step.parameters.get("bitcast")
        signed_index = (
            self.step.primitive.op == "Cast"
            and self.step.primitive.dtype == "int32"
            and self.step.primitive.out_dtype == "float32"
            and view == "int32"
            and buffer.dtype == "uint32"
            and dtype == "int32"
            and type(self.step.parameters.get("max_index")) is int
            and 0 <= self.step.parameters["max_index"] <= 2**24
        )
        bitcast = (
            self.step.primitive.op
            in {"VBRCB", "VCOPY", "VREDUCE", "VGATHER", "VGATHERB"}
            and (
                view == buffer.dtype
                or view == dtype
                or (self.step.primitive.op == "VREDUCE" and view == "packed-pairs")
            )
            and DTYPE_BYTES[buffer.dtype] * span.elements
            == DTYPE_BYTES[dtype] * elements
            and (buffer.dtype.startswith("uint") or dtype.startswith("uint"))
        )
        if not _matches_operand_layout(
            buffer, space, bitcast, signed_index, dtype, span, elements, alignment
        ):
            raise InvalidPlan(
                f"{self.step.id}: {space} operand dtype, extent or address differs from signature"
            )

    def matrix_operand(self, span, space, dtype, shape, alignment):
        self.operand(span, space, dtype, shape[0] * shape[1], alignment)
        if span.offset or tuple(self.buffers[span.buffer].shape) != shape:
            raise InvalidPlan(
                f"{self.step.id}: {space} matrix shape or offset differs from signature"
            )

    def _scalar_control(self):
        step = self.step
        if step.reads or step.writes or step.gm_offset_bytes:
            raise InvalidPlan(
                f"{step.id}: scalar control uses ordering dependencies without tensor operands"
            )

    def _sync(self, core_type):
        step = self.step
        key = self.step.primitive
        src = key.path.split("->", 1)[0]
        if not _is_pipe_only_step(src, core_type, step):
            raise InvalidPlan(
                f"{step.id}: explicit flag pair requires two local pipes and no operands"
            )

    def _barrier(self, core_type, group):
        step = self.step
        key = self.step.primitive
        device = self.device
        if not _is_single_vector_launch(core_type, key, device, group, step):
            raise InvalidPlan(
                f"{step.id}: barrier requires an isolated phase with valid Vector participants"
            )

    def _transfer(self):
        step = self.step
        key = self.step.primitive
        device = self.device
        src, dst = key.op.split("->")
        alignment = transfer_alignment(key.op, device.dma_alignment_bytes)
        gm_alignment = alignment
        if (
            key.op in {"GM->UB", "UB->GM"}
            and step.parameters.get("gm_alignment") == "element"
        ):
            gm_alignment = DTYPE_BYTES[key.dtype]
        if key.dma_blocks:
            gm_alignment = DTYPE_BYTES[key.dtype]
            if (
                type(step.gm_offset_bytes) is not int
                or step.gm_offset_bytes % alignment != key.gm_offset_mod_bytes
            ):
                raise InvalidPlan(f"{step.id}: GM offset differs from DMA descriptor")
        local_spans = key.dma_blocks if key.local_gap_bytes else 1
        if not _matches_transfer_layout(
            step, local_spans, src, dst, key, alignment, gm_alignment
        ):
            raise InvalidPlan(
                f"{step.id}: DMA dtype, size or address violates device constraints"
            )
        for space, spans in ((src, step.reads), (dst, step.writes)):
            self._validate_transfer_spans(spans, space, alignment)

    def _external(self):
        step = self.step
        key = self.step.primitive
        for span in (*step.reads, *step.writes):
            self.region(span)
            buffer = self.buffers[span.buffer]
            if (
                self.alignments[buffer.space] % key.alignment_bytes
                or span.offset * DTYPE_BYTES[buffer.dtype] % key.alignment_bytes
            ):
                raise InvalidPlan(
                    f"{step.id}: external local address violates calibrated alignment"
                )

    def _mmad(self):
        step = self.step
        key = self.step.primitive
        m, k, n = key.dimensions
        accumulate = key.path.endswith("/accumulate")
        if (
            len(step.reads) != 2 + accumulate
            or len(step.writes) != 1
            or key.alignment_bytes != LOCAL_ALIGNMENT["L0A"]
        ):
            raise InvalidPlan(f"{step.id}: MMAD requires L0A, L0B and one L0C output")
        self.matrix_operand(
            step.reads[0], "L0A", key.dtype, (m, k), LOCAL_ALIGNMENT["L0A"]
        )
        self.matrix_operand(
            step.reads[1], "L0B", key.dtype, (k, n), LOCAL_ALIGNMENT["L0B"]
        )
        self.matrix_operand(
            step.writes[0], "L0C", key.out_dtype, (m, n), LOCAL_ALIGNMENT["L0C"]
        )
        if accumulate and step.reads[2] != step.writes[0]:
            raise InvalidPlan(f"{step.id}: MMAD must accumulate into its L0C input")

    def _vector(self):
        step = self.step
        key = self.step.primitive
        device = self.device
        inputs, output = key.vector_operands
        if len(step.reads) != len(inputs) or len(step.writes) != 1:
            raise InvalidPlan(f"{step.id}: incorrect UB operand count")
        if key.alignment_bytes != device.ub_alignment_bytes:
            raise InvalidPlan(
                f"{step.id}: vector alignment differs from profile signature"
            )
        if (
            key.op in {"VGATHER", "VGATHERB"}
            and key.dtype == "uint16"
            and key.elements * 2 > 2**17
        ):
            raise InvalidPlan(
                f"{step.id}: UB offset exceeds 16-bit gather address range"
            )
        for span, (dtype, elements) in zip(step.reads, inputs, strict=True):
            self.operand(span, "UB", dtype, elements, key.alignment_bytes)
        self.operand(step.writes[0], "UB", *output, key.alignment_bytes)

    def _validate_transfer_spans(self, spans, space, alignment):
        step = self.step
        key = step.primitive
        for i, span in enumerate(spans):
            if key.dimensions:
                self.matrix_operand(span, space, key.dtype, key.dimensions, alignment)
            elif key.local_gap_bytes:
                block = key.elements // key.dma_blocks
                pitch = block + key.local_gap_bytes // DTYPE_BYTES[key.dtype]
                if (
                    span.buffer != spans[0].buffer
                    or span.offset != spans[0].offset + i * pitch
                ):
                    raise InvalidPlan(
                        f"{step.id}: local slices differ from DMA descriptor pitch"
                    )
                self.operand(span, space, key.dtype, block, alignment)
            else:
                self.operand(span, space, key.dtype, key.elements, alignment)


def _dma_allocations(steps, op):
    buffers = set()
    for step in steps:
        if step.primitive.op == op:
            buffers.update(span.buffer for span in (*step.reads, *step.writes))
    return buffers


def _check_io_queues(group, actions):
    if not isinstance(group.independent_io_queues, bool):
        raise InvalidPlan("independent_io_queues must be boolean")
    if not group.independent_io_queues:
        return
    stages = tuple(pipe for pipe, _ in groupby(action.pipe for action in actions))
    if stages != ("MTE2", "Vector", "MTE3"):
        raise InvalidPlan("independent IO queues require consecutive load, vector and store stages")
    inputs = _dma_allocations(group.steps, "GM->UB")
    outputs = _dma_allocations(group.steps, "UB->GM")
    disjoint = inputs and outputs and inputs.isdisjoint(outputs)
    if not disjoint or any(
        step.primitive.op not in ("GM->UB", "UB->GM") and step.primitive.op not in ELEMENTWISE
        for step in group.steps
    ):
        raise InvalidPlan("independent IO queues require disjoint input/output allocations and pointwise steps")


def lower_group(
    group: WorkGroup, device: Device, core_type: str, *, pipelined_series=frozenset()
) -> Tile:
    if not group.steps:
        raise InvalidPlan("a work group requires device actions")
    if not _has_valid_tile_counts(group):
        raise InvalidPlan("positive tiles_per_core and one or two slots are required")
    buffers, alignments, occupancy = _allocate_group_buffers(device, group, core_type)

    actions = []
    steps = {}
    # Ranges are indexed by local allocation. All reads and writes of a range
    # conflict with preceding writes, and writes also conflict with reads.
    prior = {name: [] for name in buffers}
    written = {name: [] for name in buffers}

    for step in group.steps:
        key = step.primitive
        pipe = _resolve_step_pipe(step, core_type, steps)

        dependencies = {steps.get(ref) for ref in step.after}
        operands = _StepOperands(step, buffers, alignments, device)
        operands.validate(core_type, group)
        touched = _record_buffer_accesses(
            step, operands.region, written, dependencies, prior
        )

        waits = _insert_pipe_waits(dependencies, actions, pipelined_series, pipe, key)
        index = len(actions)
        actions.append(Action(key, pipe, tuple(waits), step.id))
        steps[step.id] = index
        for name, lo, hi, write in touched:
            prior[name].append((lo, hi, write, index))
            if write:
                written[name].append((lo, hi))
    _check_io_queues(group, actions)
    return Tile(tuple(actions), occupancy.pop("UB", 0), dict(occupancy), group.independent_io_queues)


def _insert_pipe_waits(dependencies, actions, pipelined_series, pipe, key):
    upstream_deps = {}
    for dep in sorted(dependencies):
        upstream_deps.setdefault(actions[dep].pipe, []).append(dep)
    waits = []
    for upstream, deps in upstream_deps.items():
        # Earlier pipelined instructions may retire after the last one.
        deps = [
            d for d in deps[:-1] if actions[d].key.series in pipelined_series
        ] + deps[-1:]
        if upstream != pipe and not (
            key.op == "ScalarControl"
            or all(actions[d].key.op == "ScalarControl" for d in deps)
        ):
            waits.append(len(actions))
            actions.append(
                Action(Primitive("Sync", path=f"{upstream}->{pipe}"), pipe, tuple(deps))
            )
        else:
            waits.extend(deps)
    return waits


def _record_buffer_accesses(step, region, written, dependencies, prior):
    touched = []
    for is_write, spans in ((False, step.reads), (True, step.writes)):
        for span in spans:
            lo, hi = region(span)
            if not is_write and not _covers(written[span.buffer], lo, hi):
                raise InvalidPlan(f"{step.id}: reads uninitialized local slice {span}")
            dependencies.update(
                index
                for a, b, write, index in prior[span.buffer]
                if a < hi and lo < b and (is_write or write)
            )
            touched.append((span.buffer, lo, hi, is_write))
    return touched


def _resolve_step_pipe(step, core_type, steps):
    key = step.primitive
    signature_pipe, _, signature = key.path.partition("/")
    pipe = (step.pipe or signature_pipe) if key.external else PIPES.get(key.op)
    if key.op == "Sync" and key.path != "slot_reuse":
        _, pipe = key.path.split("->")
    if key.op in {"Rendezvous", "SyncAll"}:
        pipe = "Scalar"
    if pipe is None or (step.pipe is not None and step.pipe != pipe):
        raise Unsupported(
            f"{step.id}: unsupported operation or execution pipe for {key.op}"
        )
    if _invalid_external_signature(key, signature_pipe, pipe, signature):
        raise InvalidPlan(
            f"{step.id}: external signature must include its pipe and operation parameters"
        )
    if pipe not in CORE_PIPES[core_type]:
        raise InvalidPlan(f"{step.id}: {pipe} cannot run on a {core_type} core")
    if not step.id or step.id in steps or any(dep not in steps for dep in step.after):
        raise InvalidPlan(
            f"{step.id}: duplicate ID or dependency must refer to an earlier step"
        )
    return pipe


def _allocate_group_buffers(device, group, core_type):
    buffers = {}
    occupancy = Counter()
    limits = {**device.local_memory_bytes, "UB": device.ub_bytes}
    alignments = {
        space: local_alignment(
            space, device.ub_alignment_bytes, device.dma_alignment_bytes
        )
        for space in limits
    }
    for buf in group.allocations:
        if not _is_new_typed_buffer(buf, buffers):
            raise InvalidPlan(f"invalid or duplicate local allocation {buf.name!r}")
        if (buf.space == "UB") != (core_type == "Vector"):
            raise InvalidPlan(
                f"{buf.name}: {buf.space} is unavailable on a {core_type} core"
            )
        if buf.space not in limits:
            raise Unsupported(
                f"{buf.name}: device profile has no {buf.space} memory limit"
            )
        if _invalid_matrix_shape(buf):
            raise InvalidPlan(f"{buf.name}: matrix shape differs from its allocation")
        buffers[buf.name] = buf
        size = buf.elements * DTYPE_BYTES[buf.dtype]
        occupancy[buf.space] += allocation_bytes(size, alignments[buf.space])
    for space, size in occupancy.items():
        if space == "UB":
            continue
        limit = limits.get(space)
        if limit is None:
            raise InvalidPlan(f"missing device limit for {space}")
        if size * group.slots > limit:
            raise InvalidPlan(
                f"{space} peak {size * group.slots} B exceeds device limit {limit} B"
            )
    return buffers, alignments, occupancy


def plans_require_task_start(plans, profile):
    for plan in plans:
        for case in plan.cases:
            if isinstance(case, CasePlan) and _requires_task_start(case, profile):
                return True
    return False


def _requires_task_start(case, profile):
    return any(
        phase.launch_blocks is not None or includes_task_start(phase, profile)
        for phase in case.phases
    )


def includes_task_start(phase, profile):
    if phase.includes_task_start:
        return True
    # Legacy operator_plan exports stored full msprof task durations.
    if len(phase.groups) != 1:
        return False
    group = phase.groups[0]
    if len(group.steps) != 1 or group.tiles_per_core != 1 or group.tail_steps:
        return False
    key = group.steps[0].primitive
    record = profile.records.get(key)
    return bool(
        key.external
        and record
        and record.source == "msprof device kernel duration median"
    )


def _rendezvous_steps(phase):
    items = []
    for group in phase.groups:
        for step in (*group.steps, *group.tail_steps):
            if step.primitive.op not in {"Rendezvous", "SyncAll"}:
                continue
            items.append(step)
    return items


def _has_valid_graph_tiling(case, profile):
    if type(case.tile_elements) is not int or case.tile_elements <= 0:
        return False
    if (
        type(case.core_limit) is not int
        or not 0 < case.core_limit <= profile.device.vector_cores
    ):
        return False
    if type(case.slots) is not int or case.slots not in (1, 2):
        return False
    return isinstance(case.spill, bool) and isinstance(case.buffer_policy, str)


def _invalid_task_start_phase(phase):
    if not phase.includes_task_start:
        return False
    if len(phase.groups) != 1 or len(phase.groups[0].steps) != 1:
        return True
    if not phase.groups[0].steps[0].primitive.external or phase.groups[0].tail_steps:
        return True
    return phase.groups[0].tiles_per_core != 1


def _estimate_graph_case(case, profile, task_duration):
    if case.case.name != case.name:
        raise ValueError(f"{case.name}: graph Case identity mismatch")
    if not _has_valid_graph_tiling(case, profile):
        return CaseEstimate(
            case.name,
            "rejected",
            reasons=("invalid tile, slot, core, or spill setting",),
        )
    try:
        specialized = specialize(case.graph, case.case)
    except Unsupported as exc:
        return CaseEstimate(case.name, "unsupported", reasons=(str(exc),))
    return estimate(
        profile,
        case.graph,
        specialized,
        case.case,
        case.tile_elements,
        case.slots,
        case.spill,
        case.core_limit,
        tail_policy=case.tail_policy,
        fp32_scratch_buffers=case.fp32_scratch_buffers,
        min_elements_per_core=case.min_elements_per_core,
        buffer_policy=case.buffer_policy,
        storage=case.storage,
        task_duration=task_duration,
    )


def _phase_core_counts(phase, case, profile):
    if (
        phase.dense_matmul is not None
        and replace(phase, dense_matmul=None)
        != phase.dense_matmul.plan(case.name).phases[0]
    ):
        raise InvalidPlan("explicit phase differs from dense matmul schedule")
    if phase.core_type not in {"Vector", "Cube"}:
        raise Unsupported(f"unsupported core type {phase.core_type!r}")
    limit = (
        profile.device.vector_cores
        if phase.core_type == "Vector"
        else profile.device.cube_cores
    )
    if not phase.groups or any(
        type(g.cores) is not int or g.cores <= 0 for g in phase.groups
    ):
        raise InvalidPlan("a phase requires groups with positive core counts")
    used = sum(group.cores for group in phase.groups)
    barriers = _rendezvous_steps(phase)
    if barriers:
        if len(phase.groups) != 1 or phase.groups[0].tail_steps:
            raise InvalidPlan("cross-core barrier must be the only group in its phase")
        used = max(used, *(step.primitive.elements for step in barriers))
    return used, limit


def _validate_launch(used, limit, phase):
    if used > limit:
        raise InvalidPlan(
            f"{phase.core_type} core count {used} exceeds device limit {limit}"
        )
    if phase.launch_blocks is not None and (
        type(phase.launch_blocks) is not int or not used <= phase.launch_blocks <= limit
    ):
        raise InvalidPlan(
            "launch_blocks must cover active cores within the device limit"
        )
    if not isinstance(phase.includes_task_start, bool):
        raise InvalidPlan("includes_task_start must be boolean")
    if _invalid_task_start_phase(phase):
        raise InvalidPlan("a whole-task duration requires one opaque action per core")


def _schedule_work_group(group, profile, phase, groups):
    if group.independent_io_queues and group.tail_steps:
        # A different tail may reassign an old output allocation as an input.
        old_outputs = _dma_allocations(group.steps, "UB->GM")
        new_inputs = _dma_allocations(group.tail_steps, "GM->UB")
        if old_outputs & new_inputs:
            raise InvalidPlan("independent IO queue roles cannot alias across the tail")
    tile = lower_group(
        group,
        profile.device,
        phase.core_type,
        pipelined_series=profile.pipelined_series,
    )
    runs = [(tile, group.tiles_per_core)]
    if group.tail_steps:
        tail = replace(group, steps=group.tail_steps, tiles_per_core=1, tail_steps=())
        runs.append(
            (
                lower_group(
                    tail,
                    profile.device,
                    phase.core_type,
                    pipelined_series=profile.pipelined_series,
                ),
                1,
            )
        )
    groups.append(GroupSchedule(tuple(runs), group.slots, group.cores))
    return tile


def _group_access_notes(group, extra_reasons, irregular_gm_access):
    steps = (*group.steps, *group.tail_steps)
    if any(
        step.parameters.get("gm_alignment") == "element"
        and not step.primitive.dma_blocks
        for step in steps
    ):
        irregular_gm_access = True
        extra_reasons.add(
            "block DMA uses cached length timing without GM address-offset calibration"
        )
    if any(step.parameters.get("overlap") == "same-core-recompute" for step in steps):
        irregular_gm_access = True
        extra_reasons.add("overlapping output blocks are recomputed by the same core")
    return irregular_gm_access


@dataclass
class _CaseResources:
    peak: int = 0
    cores: int = 0
    local_peaks: dict = field(default_factory=dict)
    extra_reasons: set = field(default_factory=set)

    def schedule_phase(self, phase, case, profile):
        used, limit = _phase_core_counts(phase, case, profile)
        self.cores = max(self.cores, used)
        _validate_launch(used, limit, phase)
        groups = []
        irregular_gm_access = False
        for group in phase.groups:
            tile = _schedule_work_group(group, profile, phase, groups)
            irregular_gm_access = _group_access_notes(
                group, self.extra_reasons, irregular_gm_access
            )
            self.peak = max(self.peak, group.slots * tile.ub_bytes)
            for space, size in tile.local_bytes.items():
                self.local_peaks[space] = max(
                    self.local_peaks.get(space, 0), group.slots * size
                )
        if self.peak > profile.device.ub_bytes:
            raise InvalidPlan(
                f"UB peak {self.peak} B exceeds device limit {profile.device.ub_bytes} B"
            )
        return PhaseSchedule(
            phase.core_type,
            used,
            tuple(groups),
            phase.launch_blocks,
            includes_task_start(phase, profile),
            irregular_gm_access,
        )


def estimate_plan_case(
    profile: Profile, case: CasePlan | GraphPlan, *, task_duration=False
) -> CaseEstimate:
    if isinstance(case, GraphPlan):
        return _estimate_graph_case(case, profile, task_duration)
    if not case.name or not isfinite(case.weight) or case.weight <= 0:
        raise ValueError("a case requires a name and a positive finite weight")
    if case.unsupported_reason:
        return CaseEstimate(
            case.name, "unsupported", reasons=(case.unsupported_reason,)
        )
    if (
        case.dense_matmul is not None
        and case.phases != case.dense_matmul.plan(case.name).phases
    ):
        return CaseEstimate(
            case.name,
            "rejected",
            reasons=("explicit phases differ from dense matmul schedule",),
        )
    if not case.phases:
        raise ValueError(f"{case.name}: a plan requires phases")
    resources = _CaseResources()
    try:
        schedules = [
            resources.schedule_phase(phase, case, profile) for phase in case.phases
        ]
    except (InvalidPlan, Unsupported) as exc:
        status = "unsupported" if isinstance(exc, Unsupported) else "rejected"
        return CaseEstimate(
            case.name,
            status,
            peak_ub_bytes=resources.peak,
            used_cores=resources.cores,
            reasons=(str(exc),),
        )

    return estimate_device(
        profile,
        case.name,
        schedules,
        resources.peak,
        resources.cores,
        resources.extra_reasons,
        local_peaks=resources.local_peaks or None,
        task_duration=task_duration,
    )
