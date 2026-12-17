# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Map complete operations to exclusive core intervals without slicing services."""

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction

from .owner_contract import core_windows, owner_of
from .physical_lanes import intervals
from .segment_tiling import SegmentTiling
from .timebase import json_number
from .trace import CORE


@dataclass(frozen=True)
class Span:
    start: Fraction
    end: Fraction
    ops: tuple
    task: str
    owner: str
    observed: bool = True


def _instance_spans(model, task, instance, window, notes):
    """Whole tasks take precedence over inferred per-operation envelopes."""
    task_id, ops, owner = task["id"], task["ops"], owner_of(task)
    if not instance:
        for op in ops:
            notes[op].add(f"{task_id} 有未展开的核内时间")
        if len(ops) == 1 or (task.get("fused") and window.confirmed):
            yield Span(window.start, window.end, tuple(ops), task_id, owner, False)
        return

    events = [model.events[e["id"]] for e in instance["events"]]
    if any(e["invalid_attribution"] for e in events):
        for op in ops:
            notes[op].add(f"{instance['id']} 含错误的运算归属，仅保留核内记录")
        return
    if len(ops) == 1 or task.get("fused"):
        yield Span(window.start, window.end, tuple(ops), task_id, owner)
        return

    # A positive-duration service with shared or absent attribution prevents
    # recovery of independent boundaries for the affected operations.
    attributed = defaultdict(list)
    shared = set()
    for event in events:
        assigned = event["operations"]
        if event["start"] >= event["end"]:
            continue
        if len(assigned) == 1:
            attributed[assigned[0]].append(event)
        elif event["record"]["kind"] == "service":
            shared.update(assigned or ops)
    for op in shared:
        notes[op].add(f"{instance['id']} 含共享或未归属的服务，无法确定独立任务")
    for op, group in attributed.items():
        if op in shared:
            continue
        if not any(
            e["record"]["kind"] == "service" and e["engine"] in ("MAD", "VF", "VECTOR")
            for e in group
        ):
            notes[op].add(f"{instance['id']} 缺少独立计算事件，仅保留核内关联")
            continue
        yield Span(
            min(e["start"] for e in group),
            max(e["end"] for e in group),
            (op,),
            task_id,
            owner,
        )


def _overlap_groups(spans):
    """Group intersecting envelopes. Adjacent half-open tasks remain distinct."""
    group = []
    right = None
    for span in sorted(spans, key=lambda s: (s.start, s.end, s.task, s.ops)):
        if span.start >= span.end:
            continue
        if group and span.start >= right:
            yield group
            group = []
        right = max(right, span.end) if group else span.end
        group.append(span)
    if group:
        yield group


def _note_overlaps(group, notes, core):
    for span in group:
        for op in span.ops:
            notes[op].add(f"{span.task} 在 {core} 的整运算区间重叠，仅保留核内关联")


def _collect_spans(model, notes):
    by_core = defaultdict(list)
    for task in model.tasks.values():
        if not task["ops"]:
            continue
        by_id = {i["id"]: i for i in task.get("instances", [])}
        for core, window in core_windows(model, task).items():
            by_core[core].extend(
                _instance_spans(model, task, by_id.get(window.instance), window, notes)
            )
    return by_core


def _group_spans(by_core, notes):
    grouped = defaultdict(dict)
    for core, spans in by_core.items():
        unit = core[:3] if CORE.fullmatch(core) else core
        for group in _overlap_groups(spans):
            # Overlapping tiles of one operation may share an owner. Different
            # operations have no exclusive envelope, even with the same owner.
            if len({(s.owner, s.ops) for s in group}) > 1:
                _note_overlaps(group, notes, core)

                continue
            first = group[0]
            end = max(s.end for s in group)
            observed = all(s.observed for s in group)
            key = first.ops, first.owner, unit, first.start, end, observed
            grouped[key][core] = {s.task for s in group}
    return grouped


def _link_fusion(ops, result, sid):
    for op in ops:
        result[op].setdefault("fused_segment_ids", []).append(sid)


def _project_groups(grouped, model, result, tiling, instances):
    for (ops, owner, unit, start, end, observed), members in sorted(grouped.items()):
        if unit in ("AIC", "AIV"):
            ranges = intervals(int(core[3:]) for core in members)
        else:
            ranges = [(0, 1)]
        for lo, hi in ranges:
            cores = (
                [f"{unit}{n}" for n in range(lo, hi)]
                if unit in ("AIC", "AIV")
                else [unit]
            )
            keys = sorted(
                set.union(*(members[c] for c in cores)),
                key=lambda k: (model.bounds[k][0], k),
            )
            segment = dict(
                owner=owner,
                tasks=keys,
                representative=cores[0] if observed and unit in ("AIC", "AIV") else "",
                unit=unit,
                first=lo,
                end_exclusive=hi,
                start=json_number(start),
                end=json_number(end),
            )
            if len(ops) == 1:
                op = ops[0]
                segments = result[op]["segments"]
                segment["segment_id"] = f"{op}@{len(segments) + 1}"
                segment["tiling"] = tiling.resolve(op, cores, members, start, end)
                segments.append(segment)
            else:
                # A fusion is counted once. Link each member by ID without
                # assigning the shared duration to any individual operation.
                sid = f"fusion/{keys[0]}/{unit}/{lo}"
                segment["segment_id"] = sid
                segment["tiling_by_op"] = {
                    op: tiling.resolve(op, cores, members, start, end) for op in ops
                }
                _link_fusion(ops, result, sid)

            instances.append(dict(segment, op_ids=list(ops)))


def project_tasks(model):
    """Return the independent op index and one timeline of exclusive reservations."""
    instances = []
    result = {
        row["op"]: dict(operation_id=row["op"], segments=[], coverage_notes=[])
        for row in model.plan["dag"]
    }
    notes = defaultdict(set)
    tiling = SegmentTiling(model)
    by_core = _collect_spans(model, notes)

    grouped = _group_spans(by_core, notes)

    _project_groups(grouped, model, result, tiling, instances)

    for op, entry in result.items():
        if not entry["segments"] and not entry.get("fused_segment_ids"):
            notes[op].add("缺少可独立显示的执行区间")
        entry["coverage_notes"] = sorted(notes[op])
    instances.sort(key=lambda s: (s["start"], s["unit"], s["first"], s["segment_id"]))
    return result, instances


def operation_tasks(model):
    """Compatibility index of independently timed operations."""
    return project_tasks(model)[0]


def view_coverage(analysis):
    """Fraction of modelled core-time represented by exclusive L2 intervals.

    Count each reservation once, including when it contains several operations.
    Coarse-only records have no measured core, and contribute to neither term.
    This is coverage of the display, never inferred activity or throughput.
    """
    index = analysis["operation_tasks"]
    single = {op for op, row in index.items() if row["segments"]}
    fused = {op for op, row in index.items() if row.get("fused_segment_ids")}
    coverage = analysis["coverage"]
    duration = analysis["window"][1] - analysis["window"][0]
    total = duration * len(coverage["event_cores"])
    shown = sum(
        (s["end"] - s["start"]) * (s["end_exclusive"] - s["first"])
        for s in analysis["task_instances"]
        if s["representative"]
    )
    return dict(
        operation_count=len(index),
        mapped_operation_count=len(single | fused),
        independent_operation_count=len(single),
        fused_operation_count=len(fused),
        unmapped_operations=sorted(index.keys() - single - fused),
        modelled_cores=coverage["counts"],
        capacity=coverage["capacity"],
        unused_units=coverage.get("unused_units", []),
        core_time_coverage=round(float(shown / total), 9) if total else None,
    )
