# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Evaluate tile, buffer, spill and core choices using only cached durations."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from itertools import product
from math import fsum, gcd, isfinite, lcm
from typing import TYPE_CHECKING, Iterable, Protocol

from .graph import DTYPE_BYTES, Case, MathGraph, Specialized, Unsupported, specialize
from .lowering import InvalidPlan, Tile, lower
from .matmul import DenseMatmulModel
from .operations import PLAN_PIPES, TRANSFERS
from .pointwise import PointwiseModel
from .profile import Cost, Device, Primitive, Profile
from .resources import gm_traffic, partition_workloads, phase_resources, task_starts
from .scoring import official_score, validate_anchors

if TYPE_CHECKING:
    from .plan import OperatorPlan, PlanVariant


def __getattr__(name):
    # Older callers import the partition helper from cost_model.evaluate.
    if name == "workloads":
        return partition_workloads
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


REUSE = Primitive("Sync", path="slot_reuse")


@dataclass(frozen=True)
class CostUse:
    primitive: Primitive
    count: int
    cost: Cost


@dataclass(frozen=True)
class CaseEstimate:
    name: str
    status: str
    time_ns: float | None = None
    breakdown_ns: dict[str, float | None] | None = None
    pipe_busy_ns: dict[str, float] | None = None
    peak_ub_bytes: int | None = None
    used_cores: int | None = None
    costs: tuple[CostUse, ...] = ()
    coverage: dict[str, int] | None = None
    reasons: tuple[str, ...] = ()
    device_time_ns: float | None = None
    sync_work_ns: float | None = None
    tail_start_element: int | None = None
    tail_rollback_elements: int = 0
    tail_recomputed_elements: int = 0
    gm_traffic_bytes: dict[str, int] | None = None
    overlap_range_ns: tuple[float, float] | None = None
    dominant_pipes: tuple[str, ...] = ()
    peak_local_memory_bytes: dict[str, int] | None = None
    raw_time_ns: float | None = None
    reference_time_scale: float = 1.0
    execution_ns: float | None = None
    startup_ns: float | None = None
    phase_resources: tuple[dict, ...] = ()
    physical_lower_bound_ns: float | None = None
    timing_scope: str = "execution"
    analytic_time_ns: float | None = (
        None  # Uncorrected time when a task calibration was applied.
    )
    timing_source: str = "analytic"


@dataclass(frozen=True)
class Variant:
    tile_elements: int
    buffers: int
    spill: bool
    core_limit: int
    cases: tuple[CaseEstimate, ...]
    score_ns: float | None
    overlap_score_range_ns: tuple[float, float] | None = None
    storage: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Evaluation:
    device_id: str
    status: str
    variants: tuple[Variant | PlanVariant, ...]
    reasons: tuple[str, ...]
    criterion: str = "weighted mean of on-device case makespans (ns)"
    profile_fingerprint: str = ""
    soc_family: str = ""
    modeled_soc: str | None = None
    ranking_metric: str = "latency"


class PlanCostModel(Protocol):
    """Price comparable operator plans and return variants ordered best first."""

    @property
    def profile(self) -> Profile:
        """Return the active calibration profile."""

    def evaluate_plans(
        self,
        plans: Iterable[OperatorPlan],
        *,
        device_id: str | None = None,
        case_scales: dict[str, float] | None = None,
        score_anchors: dict[str, tuple[float, float]] | None = None,
    ) -> Evaluation:
        """Estimate the cost of the supplied workload."""


@dataclass(frozen=True)
class Scheduled:
    time_ns: float
    busy_ns: dict[str, float]


@dataclass(frozen=True)
class GroupSchedule:
    runs: tuple[tuple[Tile, int], ...]
    slots: int
    cores: int


@dataclass(frozen=True)
class PhaseSchedule:
    core_type: str
    active_cores: int
    groups: tuple[GroupSchedule, ...]
    launch_blocks: int | None = None
    includes_task_start: bool = False
    irregular_gm_access: bool = False


def _boundary_syncs(current, previous):
    for dst in sorted(current.entry_pipes):
        for src in sorted(previous.completion_pipes):
            if src == dst:
                continue
            yield (dst, Primitive("Sync", path=f"{src}->{dst}"))


def slot_reuse_keys(previous, current, use_generic: bool):
    if current.independent_io_queues:
        return (
            ("MTE2", Primitive("Sync", path="Vector->MTE2")),
            ("Vector", Primitive("Sync", path="MTE3->Vector")),
        )
    last = previous.actions[-1].key
    if last.op == "ScalarControl" and last.path == "barrier_all":
        return ()
    dst = current.actions[0].pipe
    if use_generic:
        return ((dst, REUSE),)
    # Every entry pipe of the new tile needs the relevant handoffs.
    return tuple(_boundary_syncs(current, previous))


def schedule_device(tiles, buffers: int, costs: dict[Primitive, Cost]) -> Scheduled:
    return schedule_runs(((tile, 1) for tile in tiles), buffers, costs)


def _schedule_tile_actions(tile, start, durations, ready, slots, issue_ticks, busy):
    ends = []
    for action in tile.actions:
        dep_end = max((ends[dep] for dep in action.depends_on), default=start)
        duration = durations[action.key]
        issued = max(start, dep_end, ready.get(action.pipe, 0))
        fence = action.key.op == "ScalarControl" and action.key.path == "barrier_all"
        if fence:
            issued = max(issued, max(slots), max(ends, default=0))
        finish = issued + duration
        interval = issue_ticks.get(action.key, duration)
        ready[action.pipe] = issued + interval
        if fence:
            for pipe in PLAN_PIPES:
                ready[pipe] = max(finish, ready.get(pipe, 0))
        busy[action.pipe] += interval
        ends.append(finish)
    return ends


class _RunScheduler:
    def __init__(self, buffers, costs):
        self.buffers = buffers
        self.costs = costs
        self.durations, self.issue_ticks, self.ticks_per_ns = _cost_ticks(self.costs)
        self.ready = {}
        self.slots = [0] * self.buffers
        self.inputs_free = [0] * self.buffers
        self.previous_tiles = [None] * self.buffers
        self.busy = Counter()
        self.cursor = 0

    def schedule(self, runs):
        for tile, count in runs:
            if not count:
                continue
            self._run(tile, count)
        end = max(self.slots)
        return Scheduled(
            end / self.ticks_per_ns,
            {
                pipe: (at - max(0, self.ready[pipe] - end)) / self.ticks_per_ns
                for pipe, at in self.busy.items()
            },
        )

    def _run(self, tile, count):
        seen = {}
        index = 0
        while index < count:
            if all(old is tile for old in self.previous_tiles):
                skipped = self._skip_repeated(seen, count, index)
                if skipped:
                    index += skipped
                    continue
            self._schedule_one(tile)
            index += 1

    def _skip_repeated(self, seen, count, index):
        independent = self.previous_tiles[0].independent_io_queues
        base = min(self.inputs_free if independent else self.slots)
        state = (
            self.cursor,
            tuple(at - base for at in self.slots),
            tuple(at - base for at in self.inputs_free) if independent else (),
            tuple(
                sorted((pipe, max(base, at) - base) for pipe, at in self.ready.items())
            ),
        )
        old = seen.get(state)
        if old:
            old_index, old_base, old_busy = old
            cycles = (count - index) // (index - old_index)
            if cycles:
                delta = cycles * (base - old_base)
                self.slots = [at + delta for at in self.slots]
                if independent:
                    self.inputs_free = [at + delta for at in self.inputs_free]
                self.ready = {
                    pipe: max(base, at) + delta for pipe, at in self.ready.items()
                }
                for pipe in self.busy:
                    self.busy[pipe] += cycles * (self.busy[pipe] - old_busy[pipe])
                seen.clear()
                return cycles * (index - old_index)
        else:
            seen[state] = (index, base, self.busy.copy())
        return 0

    def _schedule_one(self, tile):
        slot = self.cursor
        start = self.inputs_free[slot] if tile.independent_io_queues else self.slots[slot]
        previous = self.previous_tiles[slot]
        if previous is not None:
            for pipe, key in slot_reuse_keys(previous, tile, REUSE in self.costs):
                reuse = self.durations[key]
                released = self.slots[slot] if tile.independent_io_queues and pipe == "Vector" else start
                self.ready[pipe] = max(released, self.ready.get(pipe, 0)) + reuse
                self.busy[pipe] += reuse
        ends = _schedule_tile_actions(
            tile,
            start,
            self.durations,
            self.ready,
            self.slots,
            self.issue_ticks,
            self.busy,
        )
        self.slots[slot] = max(ends)
        if tile.independent_io_queues:
            # Input UB is free once reads and vector consumers have retired.
            # Output UB still belongs to MTE3 until the full slot completes.
            self.inputs_free[slot] = max(
                end for action, end in zip(tile.actions, ends) if action.pipe != "MTE3"
            )
        self.previous_tiles[slot] = tile
        self.cursor = (self.cursor + 1) % self.buffers


def schedule_runs(runs, buffers: int, costs: dict[Primitive, Cost]) -> Scheduled:
    # A power-of-two tick makes arithmetic exact for the cached floats.
    # Repeating relative states can then be skipped without a tolerance.
    return _RunScheduler(buffers, costs).schedule(runs)


def _cost_ticks(costs):
    ratios = {key: float(cost.ns).as_integer_ratio() for key, cost in costs.items()}
    intervals = {
        key: float(cost.issue_interval_ns).as_integer_ratio()
        for key, cost in costs.items()
        if cost.issue_interval_ns is not None
    }
    ticks_per_ns = max(denom for _, denom in (*ratios.values(), *intervals.values()))
    durations = {
        key: num * (ticks_per_ns // denom) for key, (num, denom) in ratios.items()
    }
    issue_ticks = {
        key: num * (ticks_per_ns // denom) for key, (num, denom) in intervals.items()
    }
    return durations, issue_ticks, ticks_per_ns


def _warm_reuse_slots(warmup, previous, tile, use_generic, counts, group, cursor):
    for _ in range(warmup):
        if previous[cursor] is not None:
            for _, key in slot_reuse_keys(previous[cursor], tile, use_generic):
                counts[key] += 1
        previous[cursor] = tile
        cursor = (cursor + 1) % group.slots
    return cursor


def per_core_actions(group, use_generic):
    counts = Counter()
    previous = [None] * group.slots
    cursor = 0
    for tile, repetitions in group.runs:
        for action in tile.actions:
            counts[action.key] += repetitions
        warmup = min(group.slots, repetitions)
        cursor = _warm_reuse_slots(
            warmup, previous, tile, use_generic, counts, group, cursor
        )
        if repetitions > warmup:
            for _, key in slot_reuse_keys(tile, tile, use_generic):
                counts[key] += repetitions - warmup
            cursor = (cursor + repetitions - warmup) % group.slots
    return counts


def _validate_dma_alignment(alignment, device, tail_policy):
    if (
        type(alignment) is not int
        or alignment <= 0
        or alignment % device.dma_alignment_bytes
    ):
        raise InvalidPlan(
            f"GM base alignment must be a multiple of {device.dma_alignment_bytes} B"
        )
    if tail_policy not in {"aligned", "rollback"}:
        raise InvalidPlan(f"unknown tail policy {tail_policy!r}")


def _rollback_quantum(spill, storage, device, graph, specialized, full, size):
    if spill or (isinstance(storage, dict) and "spill" in storage.values()):
        raise InvalidPlan("rollback requires a tile-local graph without GM spills")
    dma = device.dma_alignment_bytes
    gm_values = {*graph.inputs, *graph.outputs}
    quantum = lcm(
        *(
            dma // gcd(dma, DTYPE_BYTES[specialized.types[name].dtype])
            for name in gm_values
        )
    )
    if full and size % quantum:
        raise InvalidPlan(
            f"full tiles must consist of whole {quantum}-element DMA blocks"
        )
    return quantum


def _limit_active_cores(min_elements_per_core, size, full, cores):
    if min_elements_per_core is not None:
        if type(min_elements_per_core) is not int or min_elements_per_core <= 0:
            raise InvalidPlan("minimum elements per core must be a positive integer")
        tiles_per_min = (min_elements_per_core + size - 1) // size
        cores = min(cores, max(1, full // tiles_per_min))
    return cores


def _rollback_tail(quantum, elements, full, tail, cores):
    remainder = tail % quantum
    if not remainder:
        return ((tail,) if tail else ()), 0, cores
    if elements < quantum:
        raise InvalidPlan("tensor is shorter than one in-bounds rollback DMA block")
    suffix = tuple(n for n in (tail - remainder, quantum) if n)
    # The last core owns the preceding block when the aligned prefix is empty.
    if len(suffix) == 1:
        cores = min(cores, max(1, full))
    return suffix, quantum, cores


@dataclass(frozen=True)
class _TileLowering:
    graph: MathGraph
    case: Specialized
    device: Device
    spill: bool
    scratch_buffers: int | None
    buffer_policy: str
    storage: dict | None

    def allocate(self, size, full, suffix, buffers):
        sizes = ({size} if full else set()) | set(suffix)
        tiles = {n: self._lower(n) for n in sizes}
        peak = buffers * max(tile.ub_bytes for tile in tiles.values())
        if self.buffer_policy == "exp_fixed" or self.scratch_buffers is not None:
            # InitBuffer reserves the configured tile even for a short tensor.
            peak = buffers * self._lower(size).ub_bytes
        return tiles, peak

    def tail_layout(self, policy, full, size, tail, cores):
        if policy != "rollback":
            return ((tail,) if tail else ()), 0, cores
        quantum = _rollback_quantum(
            self.spill, self.storage, self.device, self.graph, self.case, full, size
        )
        return _rollback_tail(quantum, self.case.elements, full, tail, cores)

    def _lower(self, elements):
        return lower(
            self.graph,
            self.case,
            self.device,
            elements,
            self.spill,
            self.scratch_buffers,
            self.buffer_policy,
            self.storage,
        )


def _tiling_uncertainties(rollback, fp32_scratch_buffers):
    reasons = []
    if rollback:
        reasons.append(
            "rollback DMA uses cached block-length timing; GM address offset sensitivity is uncalibrated"
        )
    if fp32_scratch_buffers == 1:
        reasons.append(
            "in-place Adds/Muls reuse cached instruction timing without UB alias calibration"
        )
    return reasons


def _apply_rollback(rollback, result, specialized, tail):
    if rollback:
        return replace(
            result,
            tail_start_element=specialized.elements - rollback,
            tail_rollback_elements=rollback,
            tail_recomputed_elements=rollback - tail % rollback,
        )
    return result


def _reject_ub_overflow(case, peak, cores, device):
    return CaseEstimate(
        case.name,
        "rejected",
        peak_ub_bytes=peak,
        used_cores=cores,
        reasons=(f"UB peak {peak} B exceeds device limit {device.ub_bytes} B",),
    )


def estimate(
    profile,
    graph,
    specialized,
    case,
    size,
    buffers,
    spill,
    core_limit,
    *,
    tail_policy="aligned",
    fp32_scratch_buffers=None,
    min_elements_per_core=None,
    buffer_policy="graph_liveness",
    storage=None,
    task_duration=False,
):
    device = profile.device
    full, tail = divmod(specialized.elements, size)
    lowering = _TileLowering(
        graph, specialized, device, spill, fp32_scratch_buffers, buffer_policy, storage
    )
    cores = min(core_limit, full + bool(tail))
    alignment = (
        case.gm_alignment_bytes
        if case.gm_alignment_bytes is not None
        else device.dma_alignment_bytes
    )
    try:
        _validate_dma_alignment(alignment, device, tail_policy)
        suffix, rollback, cores = lowering.tail_layout(
            tail_policy, full, size, tail, cores
        )
        cores = _limit_active_cores(min_elements_per_core, size, full, cores)

        tiles, peak = lowering.allocate(size, full, suffix, buffers)
        if peak > device.ub_bytes:
            return _reject_ub_overflow(case, peak, cores, device)
    except InvalidPlan as exc:
        return CaseEstimate(
            case.name, "rejected", used_cores=cores, reasons=(str(exc),)
        )

    schedules = _workload_schedules(full, tail, cores, tiles, size, suffix, buffers)
    reasons = _tiling_uncertainties(rollback, fp32_scratch_buffers)
    result = estimate_device(
        profile,
        case.name,
        (PhaseSchedule("Vector", cores, tuple(schedules)),),
        peak,
        cores,
        reasons,
        task_duration=task_duration,
    )
    return _apply_rollback(rollback, result, specialized, tail)


def _workload_schedules(full, tail, cores, tiles, size, suffix, buffers):
    groups = partition_workloads(full, tail, cores)
    schedules = []
    for (count, remainder), multiplicity in groups.items():
        runs = ([(tiles[size], count)] if count else []) + (
            [(tiles[n], 1) for n in suffix] if remainder else []
        )
        schedules.append(GroupSchedule(tuple(runs), buffers, multiplicity))
    return schedules


def _modeled_socs(uses, device):
    values = set()
    for use in uses:
        for record in use.cost.records:
            if not (
                record.ns is not None
                and record.modeled_soc
                and (record.modeled_soc != device.soc)
            ):
                continue
            values.add(record.modeled_soc)
    return values


def _phase_schedule_details(action_costs, phase, data, reasons):
    groups = [schedule_runs(g.runs, g.slots, action_costs) for g in phase.groups]
    slowest = max(range(len(groups)), key=lambda i: groups[i].time_ns)
    critical = groups[slowest]
    gm_ns = data["gm_bandwidth_ns"] or 0
    elapsed = max(critical.time_ns, gm_ns)
    data.update(
        critical_group=slowest,
        scheduled_ns=critical.time_ns,
        execution_ns=elapsed,
        groups=[
            {
                "cores": group.cores,
                "tiles_per_core": sum(n for _, n in group.runs),
                "scheduled_ns": result.time_ns,
            }
            for group, result in zip(phase.groups, groups, strict=True)
        ],
    )
    bound = data["physical_lower_bound_ns"]
    if bound is not None and elapsed < bound:
        reasons.add(
            f"{phase.core_type} phase estimate {elapsed:g} ns below physical lower bound {bound:g} ns"
        )
    return critical, elapsed, gm_ns, groups


def _serial_phase_bound(action_costs, per_core):
    serial_groups = [
        fsum(
            n * max(action_costs[key].ns, action_costs[key].issue_interval_ns or 0)
            for key, n in single.items()
        )
        for single in per_core
    ]
    return serial_groups


def _record_dominant_pipes(critical, gm_ns, dominant):
    max_busy = max(critical.busy_ns.values())
    if gm_ns > critical.time_ns:
        dominant.add("GM")
    else:
        dominant.update(
            pipe for pipe, duration in critical.busy_ns.items() if duration == max_busy
        )


def _phase_timings(schedules, resources, group_counts, action_costs, reasons, dominant):
    execution_ns, perfect_overlap, serial = 0.0, 0.0, 0.0
    busy = Counter()
    for phase, data, per_core in zip(schedules, resources, group_counts, strict=True):
        critical, elapsed, gm_ns, groups = _phase_schedule_details(
            action_costs, phase, data, reasons
        )
        execution_ns += elapsed
        busy.update(critical.busy_ns)
        # Range for this plan's fixed action counts and cached costs.
        # Each phase can have a different limiting core in each scenario.
        perfect_overlap += max(
            gm_ns, *(max(group.busy_ns.values()) for group in groups)
        )
        serial_groups = _serial_phase_bound(action_costs, per_core)
        serial += max(gm_ns, max(serial_groups))
        _record_dominant_pipes(critical, gm_ns, dominant)
    pipes = dict(busy)
    return execution_ns, pipes, perfect_overlap, serial


@dataclass
class _DeviceTiming:
    time_ns: float | None
    execution_ns: float | None
    pipes: dict | None
    overlap_range: tuple | None
    dominant: set


def _describe_bandwidth_limits(resources, reasons):
    for data in resources:
        if (
            data["active_cores"] > 1
            and data["gm_read_bytes"] + data["gm_write_bytes"] > 0
            and data["gm_bandwidth_ns"] is None
        ):
            reasons.add(
                "shared GM bandwidth and cross-core contention are uncalibrated"
            )


def _device_timing(
    schedules, resources, group_counts, costs, reasons, startup_ns, fully_covered
):
    time_ns, pipes, overlap_range = None, None, None
    execution_ns = None
    dominant = set()
    action_costs = {key: cost for key, cost in costs.items() if key.op != "TaskStart"}
    _describe_bandwidth_limits(resources, reasons)
    if all(cost.ns is not None for cost in action_costs.values()):
        execution_ns, pipes, perfect_overlap, serial = _phase_timings(
            schedules, resources, group_counts, action_costs, reasons, dominant
        )
        if fully_covered:
            overhead = startup_ns or 0
            time_ns = execution_ns + overhead
            overlap_range = (
                min(perfect_overlap, execution_ns) + overhead,
                max(serial, execution_ns) + overhead,
            )
    return _DeviceTiming(time_ns, execution_ns, pipes, overlap_range, dominant)


def _uses_task_timing(profile, schedules, task_duration):
    return (
        task_duration
        or profile.has_task_start
        or any(
            phase.launch_blocks is not None or phase.includes_task_start
            for phase in schedules
        )
    )


def estimate_device(
    profile,
    name,
    schedules,
    peak,
    cores,
    extra_reasons=(),
    *,
    local_peaks=None,
    task_duration=False,
):
    """Sum sequential phases, taking the slowest core and shared GM in each."""
    task_duration = _uses_task_timing(profile, schedules, task_duration)
    starts, topology_gap = (
        task_starts(schedules) if task_duration else (Counter(), None)
    )
    counts, uses, costs, resources, group_counts = _collect_phase_costs(
        starts, schedules, profile
    )
    breakdown, reasons, coverage, traffic = _primitive_cost_breakdown(
        counts, extra_reasons, topology_gap, uses
    )

    startup_ns = breakdown.get("TaskStart")
    timing = _device_timing(
        schedules,
        resources,
        group_counts,
        costs,
        reasons,
        startup_ns,
        not coverage["missing"] and not topology_gap,
    )
    _describe_calibration_limits(uses, profile.device, reasons)
    bounds = [
        data["physical_lower_bound_ns"]
        for data in resources
        if data["physical_lower_bound_ns"] is not None
    ]
    return CaseEstimate(
        name,
        "incomplete" if timing.time_ns is None else "estimated",
        timing.time_ns,
        breakdown,
        timing.pipes,
        peak,
        cores,
        uses,
        coverage,
        tuple(sorted(reasons)),
        device_time_ns=timing.time_ns,
        sync_work_ns=breakdown["sync"],
        gm_traffic_bytes={**traffic, "total": sum(traffic.values())},
        overlap_range_ns=timing.overlap_range,
        dominant_pipes=tuple(sorted(timing.dominant)),
        peak_local_memory_bytes=local_peaks,
        execution_ns=timing.execution_ns,
        startup_ns=startup_ns,
        phase_resources=tuple(resources),
        physical_lower_bound_ns=fsum(bounds) if bounds else None,
        timing_scope="task_duration" if task_duration else "execution",
    )


def _primitive_cost_breakdown(counts, extra_reasons, topology_gap, uses):
    coverage = dict.fromkeys(("exact", "interpolated", "missing"), 0)
    traffic = {"GM->UB": 0, "UB->GM": 0, **gm_traffic(counts)}
    breakdown = dict.fromkeys(("GM->UB", "compute", "UB->GM", "sync"), 0.0)
    reasons = set(extra_reasons)
    if topology_gap:
        reasons.add(topology_gap)
    for use in uses:
        cost = use.cost
        key = use.primitive
        coverage[cost.kind] += use.count
        category = (
            key.op
            if key.op in TRANSFERS or key.op == "TaskStart"
            else "sync"
            if key.op in {"Sync", "Rendezvous", "SyncAll"}
            else "scalar_control"
            if key.op == "ScalarControl"
            else "compute"
        )
        breakdown.setdefault(category, 0.0)
        if cost.reason:
            reasons.add(f"{use.primitive}: {cost.reason}")
        if cost.ns is None:
            breakdown[category] = None
        elif breakdown[category] is not None:
            breakdown[category] += cost.ns * use.count
    return breakdown, reasons, coverage, traffic


def _describe_transfer_calibration(uses, reasons):
    if any(
        use.primitive.op == "Sync" and record.original_cycles is not None
        for use in uses
        for record in use.cost.records
    ):
        reasons.add(
            "msKPP flag-pair costs describe scheduler timing without hardware calibration"
        )
    if any(
        "fake" in record.source.lower() for use in uses for record in use.cost.records
    ):
        reasons.add("fake profile costs are synthetic")
    elif any(
        record.original_cycles is not None
        for use in uses
        for record in use.cost.records
    ):
        reasons.add("isolated msKPP estimates have no workload-level error calibration")
    if any(
        use.primitive.op == "MMAD" and record.original_cycles is not None
        for use in uses
        for record in use.cost.records
    ):
        reasons.add(
            "msKPP uses the same MMAD timing model for initialization and accumulation"
        )


def _describe_vector_calibration(uses, reasons):
    if any(
        use.primitive.op in {"VMRGSORT", "VREDUCE"}
        and record.original_cycles is not None
        for use in uses
        for record in use.cost.records
    ):
        reasons.add(
            "msKPP models merge or extraction by input extent without descriptor, mask or value sensitivity"
        )
    if any(
        use.primitive.op in {"VGATHER", "VGATHERB"}
        and record.original_cycles is not None
        for use in uses
        for record in use.cost.records
    ):
        reasons.add(
            "msKPP models UB gather by extent without offset pattern sensitivity"
        )
    if any(use.primitive.op == "Rendezvous" for use in uses):
        reasons.add(
            "the msKPP flag rendezvous is a scheduler estimate and does not calibrate hardware SyncAll/FFTS"
        )


def _describe_calibration_limits(uses, device, reasons):
    borrowed = _modeled_socs(uses, device)
    for modeled_soc in sorted(borrowed):
        if device.soc == "Ascend310P3" and modeled_soc == "Ascend910B1":
            reasons.add("cross-SoC projection from Ascend910B1 to Ascend310P3 has unvalidated timing and overlap")
            continue
        reasons.add(
            f"{device.soc_family} family estimate: simulator {modeled_soc} for target {device.soc}"
        )
    _describe_transfer_calibration(uses, reasons)
    _describe_vector_calibration(uses, reasons)


def calibrated_phase_resources(profile, phase, counts):
    """Apply the measured mixed bandwidth only to phases with two read bytes per write byte."""
    stats = phase_resources(profile, phase, counts)
    reads, writes = stats["gm_read_bytes"], stats["gm_write_bytes"]
    if not writes or reads != 2 * writes:
        return stats
    key = (phase.core_type, phase.active_cores, "gm_mixed_2r1w")
    rate = profile.resource_rates.get(key)
    if rate is None or any(primitive.cache_regime for primitive in counts):
        return stats
    duration = (reads + writes) / rate.units_per_ns
    stats["gm_bandwidth_ns"] = duration
    limits = stats["rates_used"]
    limits.pop("gm_mixed", None)
    limits[rate.resource] = {
        "ns": duration,
        "units": reads + writes,
        "units_per_ns": rate.units_per_ns,
        "source": rate.source,
    }
    return stats


def _collect_phase_costs(starts, schedules, profile):
    counts = starts.copy()
    resources = []
    group_counts = []
    for phase in schedules:
        phase_counts = Counter()
        per_core = []
        for group in phase.groups:
            single = per_core_actions(group, REUSE in profile.records)
            per_core.append(single)
            phase_counts.update({key: n * group.cores for key, n in single.items()})
        counts.update(phase_counts)
        group_counts.append(per_core)
        resources.append(calibrated_phase_resources(profile, phase, phase_counts))
    costs = {key: profile.lookup(key) for key in counts}
    uses = tuple(CostUse(key, counts[key], costs[key]) for key in sorted(costs))
    return counts, uses, costs, resources, group_counts


def weighted_mean(values, case_weights):
    weights = tuple(case_weights)
    scale = max(weights)
    relative = [weight / scale for weight in weights]
    total = fsum(relative)
    return fsum(
        value * (weight / total) for value, weight in zip(values, relative, strict=True)
    )


def weighted_score(results, case_weights):
    if any(result.time_ns is None for result in results):
        return None
    return weighted_mean((result.time_ns for result in results), case_weights)


def weighted_overlap_range(results, case_weights):
    if any(result.overlap_range_ns is None for result in results):
        return None
    lower_bounds, upper_bounds = zip(
        *(result.overlap_range_ns for result in results), strict=True
    )
    weights = tuple(case_weights)
    return weighted_mean(lower_bounds, weights), weighted_mean(upper_bounds, weights)


def _case_estimates(
    evaluator, size, buffers, spill, core_limit, workloads, prepared, storage
):
    for (graph, case), item in zip(workloads, prepared, strict=True):
        yield (
            item
            if isinstance(item, CaseEstimate)
            else estimate(
                evaluator.profile,
                graph,
                item,
                case,
                size,
                buffers,
                spill,
                core_limit,
                storage=storage,
            )
        )


def _crosses_unfused_boundary(i, boundaries):
    if i and (not boundaries[i]):
        return True
    return i + 1 < len(boundaries) and (not boundaries[i + 1])


def _validate_plan_weights(plan, cases):
    by_name = {case.name: case for case in plan.cases}
    if (
        len(by_name) != len(plan.cases)
        or {name: case.weight for name, case in by_name.items()} != cases
    ):
        raise ValueError(
            f"{plan.name}: compare plans with identical case IDs and weights"
        )
    return by_name


def _predict_official_range(score_anchors, ranked_results):
    predicted_score = score_range = None
    if score_anchors is not None:
        predicted_score = official_score(
            {c.name: c.time_ns for c in ranked_results}, score_anchors
        )
        if all(c.overlap_range_ns is not None for c in ranked_results):
            low = official_score(
                {c.name: c.overlap_range_ns[1] for c in ranked_results},
                score_anchors,
            )
            high = official_score(
                {c.name: c.overlap_range_ns[0] for c in ranked_results},
                score_anchors,
            )
            if low is not None and high is not None:
                score_range = (low, high)
    return predicted_score, score_range


class CostModel:
    def __init__(
        self,
        profile: Profile,
        tile_sizes=(256, 1024, 4096),
        *,
        core_limits=None,
        residual_model=None,
        pointwise_model=...,
        matmul_model=...,
    ):
        self.profile = profile
        self.matmul_model = (
            DenseMatmulModel.default(profile) if matmul_model is ... else matmul_model
        )
        self.residual_model = residual_model
        self.pointwise_model = (
            PointwiseModel.default(profile)
            if pointwise_model is ...
            else pointwise_model
        )
        self.tile_sizes = tuple(sorted(set(tile_sizes)))
        if not self.tile_sizes or any(
            type(n) is not int or n <= 0 for n in self.tile_sizes
        ):
            raise ValueError("tile sizes must be positive integers")
        limit = profile.device.vector_cores
        if core_limits is None:
            # Include calibrated interior points in automatic graph search.
            core_limits = {
                1,
                limit,
                *(
                    key.elements
                    for key in profile.records
                    if key.op == "TaskStart" and key.path == "Vector"
                ),
                *(
                    cores
                    for kind, cores, _ in profile.resource_rates
                    if kind == "Vector"
                ),
            }
        self.core_limits = tuple(sorted(set(core_limits)))
        if not self.core_limits or any(
            type(n) is not int or not 1 <= n <= limit for n in self.core_limits
        ):
            raise ValueError("core limits must be positive and fit the device")

    @staticmethod
    def _prepare_workloads(workloads):
        prepared = []
        for graph, case in workloads:
            try:
                prepared.append(specialize(graph, case))
            except Unsupported as exc:
                prepared.append(
                    CaseEstimate(case.name, "unsupported", reasons=(str(exc),))
                )
        return prepared

    @staticmethod
    def _storage_strategies(workloads):
        def has_intermediate(graph):
            node_names = {node.name for node in graph.nodes}
            return any(arg in node_names for node in graph.nodes for arg in node.inputs)

        can_spill = any(has_intermediate(graph) for graph, _ in workloads)
        strategies = [(False, {})]
        if can_spill:
            strategies.append((True, {}))
        # Try one change per shared fan-out tensor. Explicit plans can combine choices.
        shared = None
        for graph, _ in workloads:
            uses = Counter(arg for n in graph.nodes for arg in set(n.inputs))
            choices = set()
            for node in graph.nodes:
                if uses[node.name] < 2 or node.name in graph.outputs:
                    continue
                choices.update((node.name, p) for p in ("spill", "recompute"))
                if node.op in {"Abs", "Adds", "Muls", "Add", "Mul", "Sub"}:
                    choices.update(
                        (node.name, "reuse:" + arg)
                        for arg in node.inputs
                        if uses[arg] == 1
                    )
            shared = choices if shared is None else shared & choices
        strategies.extend((False, {key: value}) for key, value in sorted(shared))
        return strategies

    @staticmethod
    def _rank_plan_results(case_scales, results):
        ranked_results = tuple(
            replace(
                result,
                raw_time_ns=result.time_ns,
                reference_time_scale=case_scales[result.name],
                reasons=(
                    *result.reasons,
                    "reference-scaled prediction below physical lower bound",
                )
                if result.time_ns is not None
                and result.physical_lower_bound_ns is not None
                and result.time_ns * case_scales[result.name]
                < result.physical_lower_bound_ns
                else result.reasons,
                time_ns=result.time_ns * case_scales[result.name]
                if result.time_ns is not None
                else None,
                device_time_ns=result.device_time_ns * case_scales[result.name]
                if result.device_time_ns is not None
                else None,
                overlap_range_ns=tuple(
                    value * case_scales[result.name]
                    for value in result.overlap_range_ns
                )
                if result.overlap_range_ns is not None
                else None,
            )
            for result in results
        )
        return ranked_results

    @staticmethod
    def _validate_plan_cases(plans, score_anchors, case_scales):
        if not plans or len({plan.name for plan in plans}) != len(plans):
            raise ValueError("provide at least one named plan with distinct plan names")
        cases = {case.name: case.weight for case in plans[0].cases}
        if not cases:
            raise ValueError("provide at least one case")
        if score_anchors is not None:
            validate_anchors(score_anchors, cases)
        if case_scales is not None:
            if set(case_scales) != set(cases) or any(
                not isfinite(value) or value <= 0 for value in case_scales.values()
            ):
                raise ValueError(
                    "case scales must cover all plans with positive finite factors"
                )
        return cases

    def evaluate(
        self,
        math_graph: MathGraph,
        cases: Iterable[Case],
        *,
        device_id: str | None = None,
    ) -> Evaluation:
        return self.evaluate_cases(
            ((math_graph, case) for case in cases), device_id=device_id
        )

    def evaluate_cases(
        self,
        workloads: Iterable[tuple[MathGraph, Case]],
        *,
        device_id: str | None = None,
    ) -> Evaluation:
        device = self._device(device_id)
        workloads = tuple(workloads)
        cases = tuple(case for _, case in workloads)
        if not cases or len({case.name for case in cases}) != len(cases):
            raise ValueError("provide at least one case, with distinct case names")
        prepared = self._prepare_workloads(workloads)

        strategies = self._storage_strategies(workloads)
        variants = []
        combinations = product(self.tile_sizes, (1, 2), strategies, self.core_limits)
        for size, buffers, (spill, storage), core_limit in combinations:
            results = tuple(
                _case_estimates(
                    self,
                    size,
                    buffers,
                    spill,
                    core_limit,
                    workloads,
                    prepared,
                    storage,
                )
            )
            results = self._calibrate(results)
            weights = tuple(case.weight for case in cases)
            variants.append(
                Variant(
                    size,
                    buffers,
                    spill,
                    core_limit,
                    results,
                    weighted_score(results, weights),
                    weighted_overlap_range(results, weights),
                    storage,
                )
            )
        return self._rank(device, variants)

    def evaluate_plans(
        self,
        plans: Iterable[OperatorPlan],
        *,
        device_id: str | None = None,
        case_scales: dict[str, float] | None = None,
        score_anchors=None,
    ) -> Evaluation:
        from .plan import PlanVariant, plans_require_task_start

        device = self._device(device_id)
        plans = tuple(plans)
        cases = self._validate_plan_cases(plans, score_anchors, case_scales)
        variants = []
        # All comparable candidates must target the same timing boundary.
        task_duration = self.profile.has_task_start or plans_require_task_start(
            plans, self.profile
        )
        for plan in plans:
            by_name = _validate_plan_weights(plan, cases)
            results = tuple(
                self._estimate_plan(by_name[name], task_duration) for name in cases
            )
            ranked_results = results
            if case_scales is not None:
                ranked_results = self._rank_plan_results(case_scales, results)
            predicted_score, score_range = _predict_official_range(
                score_anchors, ranked_results
            )
            variants.append(
                PlanVariant(
                    plan.name,
                    ranked_results,
                    weighted_score(ranked_results, cases.values()),
                    weighted_overlap_range(ranked_results, cases.values()),
                    predicted_score,
                    score_range,
                )
            )
        evaluation = self._rank(device, variants, official=score_anchors is not None)
        if score_anchors is not None:
            return replace(
                evaluation,
                criterion="maximize predicted CANN Bench official score (Eq. 3/4)",
                ranking_metric="official_score",
            )
        if case_scales is not None:
            return replace(
                evaluation,
                criterion="weighted mean of case makespans scaled by reference timings (ns)",
            )
        return evaluation

    def _calibrate(self, results):
        for model in (self.residual_model, self.pointwise_model):
            if model is not None:
                results = tuple(model.apply(self.profile, case) for case in results)
        return results

    def _estimate_plan(self, case, task_duration):
        from .plan import CasePlan, estimate_plan_case

        def single(plan, raw_estimate):
            (calibrated,) = self._calibrate((raw_estimate,))
            if (
                self.matmul_model is not None
                and isinstance(plan, CasePlan)
                and len(plan.phases) == 1
            ):
                spec = plan.dense_matmul or plan.phases[0].dense_matmul
                if spec is not None:
                    return self.matmul_model.apply(self.profile, spec, calibrated)
            return calibrated

        result = estimate_plan_case(self.profile, case, task_duration=task_duration)
        if (
            self.residual_model is None
            and self.pointwise_model is None
            and self.matmul_model is None
        ):
            return result
        if not isinstance(case, CasePlan) or len(case.phases) <= 1:
            return single(case, result)
        if result.status != "estimated" or result.timing_scope != "task_duration":
            return result

        # Only an entire kernel launch can use a whole-task calibration.
        corrections, resources = self._correct_phase_estimates(case, result, single)
        if not corrections:
            return result
        total = fsum((result.time_ns, *corrections))
        return replace(
            result,
            time_ns=total,
            device_time_ns=total,
            analytic_time_ns=result.time_ns,
            timing_source="per_launch",
            phase_resources=tuple(resources),
            overlap_range_ns=None,
        )

    def _correct_phase_estimates(self, case, result, single):
        from .plan import CasePlan, estimate_plan_case, includes_task_start

        boundaries = [
            phase.launch_blocks is not None or includes_task_start(phase, self.profile)
            for phase in case.phases
        ]
        corrections = []
        resources = list(result.phase_resources)
        for i, phase in enumerate(case.phases):
            if _crosses_unfused_boundary(i, boundaries):
                continue
            if includes_task_start(phase, self.profile):
                continue
            if (
                self.residual_model is None
                and not (
                    phase.core_type == "Vector" and self.pointwise_model is not None
                )
                and not (
                    phase.dense_matmul is not None and self.matmul_model is not None
                )
            ):
                continue
            plan = CasePlan(case.name, (phase,))
            raw = estimate_plan_case(self.profile, plan, task_duration=True)
            predicted = single(plan, raw)
            if (
                predicted.timing_source != "analytic"
                and predicted.time_ns is not None
                and raw.time_ns is not None
            ):
                corrections.append(predicted.time_ns - raw.time_ns)
                resources[i] = {
                    **predicted.phase_resources[0],
                    "timing_source": predicted.timing_source,
                    "analytic_task_ns": raw.time_ns,
                    "calibrated_task_ns": predicted.time_ns,
                }
        return corrections, resources

    def _device(self, device_id):
        device = self.profile.device
        accepted = {name.casefold() for name in (device.soc, device.soc_family) if name}
        if device_id is not None and device_id.casefold() not in accepted:
            raise ValueError(
                f"requested device {device_id!r} does not match profile SoC {device.soc!r} or its family"
            )
        return device

    def _rank(self, device, variants, *, official=False):
        def objective(candidate):
            value = (
                candidate.predicted_official_score if official else candidate.score_ns
            )
            return float("inf") if value is None else -value if official else value

        variants.sort(key=objective)
        reasons = set()
        feasible = [
            v for v in variants if not any(c.status == "rejected" for c in v.cases)
        ]
        scored = [v for v in feasible if objective(v) != float("inf")]
        if any(c.status == "unsupported" for v in variants for c in v.cases):
            reasons.add("one or more cases have unsupported operations or plans")
        if len(scored) < len(feasible):
            reasons.add(
                "at least one feasible variant lacks complete costs or case support"
            )
        if not scored:
            reasons.add("no variant has a complete time estimate for all cases")
        elif len(scored) > 1 and objective(scored[0]) == objective(scored[1]):
            reasons.add(
                "the highest predicted official scores are tied"
                if official
                else "the lowest scores are tied"
            )
        if any(c.reasons for v in scored for c in v.cases):
            reasons.add(
                "case estimates have uncertainty without calibrated ranking bounds"
            )
        status = "ranking uncertain" if reasons else "ranked"
        return Evaluation(
            device.soc,
            status,
            tuple(variants),
            tuple(sorted(reasons)),
            profile_fingerprint=self.profile.fingerprint,
            soc_family=device.soc_family,
            modeled_soc=self.profile.modeled_soc,
        )
