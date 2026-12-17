# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Physical core reservations, distinct from per-engine service occupancy."""

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction

from .trace import CORE


@dataclass(frozen=True)
class CoreWindow:
    start: Fraction
    end: Fraction
    instance: str = ""
    confirmed: bool = True


def owner_of(task):
    return task.get("owner", task["id"])


def strict_ownership(plan):
    contract = plan.get("schedule_contract")
    return (
        isinstance(contract, dict)
        and type(contract.get("version")) is int
        and contract["version"] == 1
    )


def core_windows(model, task):
    """Resolve observed instance intervals and preserve nominal unknown members."""
    start, end = model.bounds[task["id"]]
    instances = {i["core"]: i["id"] for i in task.get("instances", [])}
    windows = {}
    for core in model.members(task):
        if core in instances:
            instance = instances[core]
            windows[core] = CoreWindow(*model.bounds[instance], instance)
        else:
            windows[core] = CoreWindow(
                start, end, confirmed=not instances and bool(CORE.fullmatch(core))
            )
    return windows


def owner_intervals(model):
    """Index continuous known holds by physical core and whole owner."""
    intervals = defaultdict(list)
    for task in model.tasks.values():
        owner = owner_of(task)
        for core, window in core_windows(model, task).items():
            if window.confirmed and window.start < window.end:
                span = window.start, window.end
                intervals[owner, core].append(span)
                intervals[owner, None].append(span)
    merged = {}
    for scope, spans in intervals.items():
        continuous = []
        for left, right in sorted(spans):
            if continuous and continuous[-1][1] >= left:
                continuous[-1] = continuous[-1][0], max(continuous[-1][1], right)
            else:
                continuous.append((left, right))
        merged[scope] = continuous
    return merged


def _reserve_cores(model, emit, record_at, by_core, strict):
    for key, task in model.tasks.items():
        owner = owner_of(task)
        if not isinstance(owner, str) or not owner.strip():
            emit(
                "owner.invalid_id",
                "error",
                f"{key}.owner 必须是非空字符串",
                objects={"task": key},
                location=f"{record_at[key]}.owner",
                repair="为该任务指定稳定的核持有关系，或省略 owner。",
            )
            continue
        windows = core_windows(model, task)
        unknown = []
        for core, span in windows.items():
            if not span.confirmed:
                unknown.append(core)
            elif span.start < span.end:
                by_core[core].append(
                    (span.start, span.end, owner, key, span.instance, task.get("tile"))
                )
        if strict and unknown:
            emit(
                "owner.coverage_unknown",
                "warning",
                f"{key} 有未查实的物理核持有范围",
                objects={"task": key, "owner": owner},
                location=f"{record_at[key]}.instances",
                witness={"unconfirmed_members": unknown, "tile": task.get("tile")},
                repair="展开相应参与核的实例，或明确标注当前只验收的物理范围。",
            )


def _report_overlap(record_at, previous, current, emit, strict, core):
    start, end, owner, task = current[:4]
    other = previous[2]

    holders = [
        {
            "owner": r[2],
            "task": r[3],
            "instance": r[4] or None,
            "tile": r[5],
            "location": record_at[r[3]],
            "window": [r[0], r[1]],
        }
        for r in (previous, current)
    ]
    emit(
        "owner.core_overlap",
        "error" if strict else "warning",
        f"{core} 上 {previous[3]} 和 {task} 的不同 owner 持有区间重叠",
        objects={
            "core": core,
            "tasks": [previous[3], task],
            "owners": [other, owner],
        },
        location=record_at[task],
        witness={
            "overlap": [start, min(previous[1], end)],
            "holders": holders,
        },
        repair="按物理核修订分派或 release/acquire 边界。只有实际仍为同一持有者时才共用 owner。",
    )


def _check_reservations(reservations, core, record_at, emit, strict):
    active = {}
    reported = set()
    for current in sorted(reservations, key=lambda r: (r[0], r[1], r[2], r[3])):
        start, end, owner = current[:3]
        for other, previous in list(active.items()):
            if previous[1] <= start:
                del active[other]
                continue
            if other == owner:
                continue
            pair = tuple(sorted((owner, other)))
            if pair in reported:
                continue
            reported.add(pair)
            _report_overlap(record_at, previous, current, emit, strict, core)

        if owner not in active or end > active[owner][1]:
            active[owner] = current


def validate_owners(model, emit, *, strict):
    """Test owner exclusivity on each known physical core's half-open interval."""
    by_core = defaultdict(list)
    record_at = {key: f"tasks[{index}]" for index, key in enumerate(model.tasks)}
    _reserve_cores(model, emit, record_at, by_core, strict)

    for core, reservations in by_core.items():
        _check_reservations(reservations, core, record_at, emit, strict)
