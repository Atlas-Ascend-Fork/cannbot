# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Account for device-wide resources shared by the core groups of one phase."""

from collections import Counter

from .graph import DTYPE_BYTES
from .operations import ELEMENTWISE, PAYLOAD_TRANSFERS, TRANSFERS
from .profile import Primitive


def partition_workloads(full: int, tail: int, cores: int) -> Counter:
    """Count equal workloads for contiguous partitions, with the tail on the last core."""
    base, extra = divmod(full, cores)
    groups = Counter({(base + 1, 0): extra, (base, 0): cores - extra})
    if tail:
        groups[(base, 0)] -= 1
        groups[(base, tail)] = 1
    return +groups


def gm_traffic(counts):
    traffic = Counter()
    for key, count in counts.items():
        path = PAYLOAD_TRANSFERS.get(key.op, key.op)
        if path in TRANSFERS and "GM" in path.split("->"):
            traffic[path] += key.elements * DTYPE_BYTES[key.dtype] * count
    return traffic


def _has_sequential_cast_pipeline(repetitions, phase, actions):
    if repetitions > 1 and phase.groups[0].slots != 1:
        return False
    if len(actions) != 6 or tuple((a.key.op for a in actions)) != (
        "GM->UB",
        "Sync",
        "Cast",
        "Cast",
        "Sync",
        "UB->GM",
    ):
        return False
    return not any((a.depends_on != (i - 1,) for i, a in enumerate(actions[1:], 1)))


def _cast_chain(phase):
    """Read the serial data path before aggregation discards instruction order."""
    if len(phase.groups) != 1 or len(phase.groups[0].runs) != 1:
        return None
    tile, repetitions = phase.groups[0].runs[0]
    actions = tile.actions
    if not _has_sequential_cast_pipeline(repetitions, phase, actions):
        return None
    # Lowering validates initialized, typed operands. With a single load and
    # distinct types, each equal-sized input has exactly one possible producer.
    load, first, second, store = (actions[i].key for i in (0, 2, 3, 5))
    path = (load.dtype, first.out_dtype, store.dtype)
    if (
        len(set(path)) != 3
        or (first.dtype, second.dtype, second.out_dtype) != path
        or any(k.elements != load.elements for k in (first, second, store))
    ):
        return None
    return path


def _unary_chain_stages(phase):
    """Count serial, same-type vector instructions between a single load and store."""
    if len(phase.groups) != 1 or len(phase.groups[0].runs) != 1:
        return 0
    tile, repeats = phase.groups[0].runs[0]
    actions = tile.actions
    max_stages = 3 if repeats == 1 else 8
    if (repeats > 1 and phase.groups[0].slots != 1) or not 2 <= len(
        actions
    ) - 4 <= max_stages:
        return 0
    load, read_wait = actions[:2]
    write_wait, store = actions[-2:]
    if (load.key.op, read_wait.key.op, write_wait.key.op, store.key.op) != (
        "GM->UB",
        "Sync",
        "Sync",
        "UB->GM",
    ) or any(a.depends_on != (i - 1,) for i, a in enumerate(actions[1:], 1)):
        return 0
    stages = actions[2:-2]
    if any(
        ELEMENTWISE.get(a.key.op) != 1
        or a.key.op == "Cast"
        or a.key.dtype != load.key.dtype
        or a.key.out_dtype != load.key.dtype
        or a.key.elements != load.key.elements
        for a in stages
    ):
        return 0
    return len(stages)


def phase_resources(profile, phase, counts):
    traffic = gm_traffic(counts)
    reads = sum(size for path, size in traffic.items() if path.startswith("GM->"))
    writes = sum(traffic.values()) - reads
    gm_mode = "gm_mixed" if reads and writes else "gm_write" if writes else "gm_read"
    work = {
        gm_mode: reads + writes,
        "gm_bytes_ceiling": reads + writes,
        "vector_elements_ceiling": sum(
            key.elements * n for key, n in counts.items() if key.op in ELEMENTWISE
        ),
        "cube_macs_ceiling": sum(
            key.elements * n for key, n in counts.items() if key.op == "MMAD"
        ),
    }
    limits = {}
    for resource, units in work.items():
        if resource == gm_mode and any(key.cache_regime for key in counts):
            # Generic bandwidth measurements have no cache residency label.
            continue
        rate = profile.resource_rates.get(
            (phase.core_type, phase.active_cores, resource)
        )
        if units and rate:
            limits[resource] = {
                "ns": units / rate.units_per_ns,
                "units": units,
                "units_per_ns": rate.units_per_ns,
                "source": rate.source,
            }
    chain = _cast_chain(phase)
    unary_stages = _unary_chain_stages(phase)
    ceilings = [
        limit["ns"] for key, limit in limits.items() if key.endswith("_ceiling")
    ]
    return {
        "core_type": phase.core_type,
        "active_cores": phase.active_cores,
        "gm_read_bytes": reads,
        "gm_write_bytes": writes,
        "gm_bandwidth_ns": limits.get(gm_mode, {}).get("ns"),
        "physical_lower_bound_ns": max(ceilings, default=None),
        "rates_used": limits,
        **({"cast_chain": chain} if chain else {}),
        **({"unary_chain_stages": unary_stages} if unary_stages else {}),
        **({"irregular_gm_access": True} if phase.irregular_gm_access else {}),
    }


def task_starts(phases):
    """A launch can span phases. An explicit block count begins a new launch."""
    starts = Counter()
    index = 0
    while index < len(phases):
        first = phases[index]
        index += 1
        if first.includes_task_start:
            continue
        end = index
        while (
            end < len(phases)
            and phases[end].launch_blocks is None
            and not phases[end].includes_task_start
        ):
            end += 1
        launch = phases[index - 1: end]
        if first.launch_blocks is None and len(launch) > 1:
            return (
                starts,
                "declare launch_blocks on the first phase of each modeled task",
            )
        if any(p.core_type != first.core_type for p in launch):
            return (
                starts,
                "mixed core types require explicit calibrated launch boundaries",
            )
        active = max(p.active_cores for p in launch)
        blocks = first.launch_blocks or active
        if active > blocks:
            return starts, "a phase uses more cores than the declared launch_blocks"
        starts[Primitive("TaskStart", path=first.core_type, elements=blocks)] += 1
        index = end
    return starts, None
