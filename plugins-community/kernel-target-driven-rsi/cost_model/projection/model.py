# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Project measured vector and transfer costs onto one Ascend310P3 AI Core."""

from collections import defaultdict
from math import isfinite

from ..initialize import read_device
from ..operations import ELEMENTWISE, PAYLOAD_TRANSFERS, TRANSFERS
from ..plan import CasePlan
from ..profile import Primitive, Profile, Record, ResourceRate, digest
from .calibration import DMA_RATES, SOURCE, TARGET, WARM_DMA_SERVICE, platform_rates, read_dma_service

PIPES = {"MTE2", "Vector", "MTE3"}


def _dma_cycles(record, neighbour, ratio, target_rate, pipelined):
    """Estimate a size-independent intercept, scaling only the remaining cycles."""
    cycles = record.original_cycles
    elements = record.key.elements
    slope = (cycles - neighbour.original_cycles) / (elements - neighbour.key.elements)
    if slope < 0:
        raise ValueError(f"non-monotone source DMA cycles for {record.key}")
    setup = max(0.0, cycles - slope * elements)
    if pipelined:
        interval = 4 * elements / target_rate
        return setup + interval, interval
    payload = (cycles - setup) * ratio
    return setup + max(payload, 4 * elements / target_rate), None


def _single_vector_phase(phase):
    single_core = len(phase.groups) == 1 and phase.groups[0].cores == 1
    kernel_only = phase.launch_blocks is None and not phase.includes_task_start
    return phase.core_type == "Vector" and single_core and kernel_only


def _check_dma_steps(group, prefix, elements, alignment):
    for step in (*group.steps, *group.tail_steps):
        key = step.primitive
        if key.op not in TRANSFERS and key.op not in PAYLOAD_TRANSFERS:
            continue
        if key.op not in DMA_RATES or key != Primitive.tile(
            key.op, "float32", "float32", elements, alignment
        ):
            raise ValueError(
                f"{prefix}/{step.id}: warm 310P3 projection requires "
                f"contiguous FP32 GM/UB transfers of {elements} elements"
            )


def check_projection_plans(plans, *, dma_elements=None, alignment=32):
    """Reject plans outside the single-core timing and transfer assumptions."""
    for plan in plans:
        if not plan.cases:
            raise ValueError("310P3 projection requires an explicit execution plan")
        for case in plan.cases:
            phases = case.phases if isinstance(case, CasePlan) else None
            if not phases or not all(map(_single_vector_phase, phases)):
                raise ValueError(
                    "310P3 projection requires explicit single-core Vector phases "
                    "on AI Core, with kernel-body timing"
                )
            if dma_elements is None:
                continue
            for phase in phases:
                _check_dma_steps(phase.groups[0], f"{plan.name}/{case.name}", dma_elements, alignment)


def project_310p3_campaign(donor, platform_dir, plans):
    """Use the bundled 16 KiB warm DMA measurements for campaign ranking."""
    return project_310p3(
        donor, platform_dir, plans, dma_overlap=True, l2_hit_rate=1.0,
        dma_service=WARM_DMA_SERVICE,
    )


def _projection_label(provenance, dma_overlap, l2_hit_rate, service):
    if dma_overlap:
        provenance.update(method="single-aicore-pipelined-dma-v1", l2_hit_rate=l2_hit_rate,
                          dma_latency="donor intercept + target bytes/rate",
                          dma_issue_interval="target bytes/rate")
    if service is not None:
        provenance.update(method="single-aicore-warm-dma-service-v1", dma_service=service,
                          dma_latency="maximum of fenced target pipe service and issue interval",
                          dma_issue_interval="maximum of target streaming interval and nominal bytes/rate",
                          timing_scope="kernel body, one AI Core, warm DMA controls at exact transfer size")
    source_label = f"msKPP {SOURCE} projected to {TARGET} / {provenance['method']}"
    if l2_hit_rate > 0:
        source_label += f" / L2 fraction {l2_hit_rate}"
    return source_label


def _has_source_cycles(record: Record) -> bool:
    cycles = record.original_cycles
    measured = record.ns is not None and record.source.startswith("msKPP ")
    valid_cycles = isinstance(cycles, int) and not isinstance(cycles, bool) and cycles > 0
    return record.modeled_soc == SOURCE and measured and valid_cycles


def _project_records(donor: Profile, alignment, vector_scale, target_ghz, source_label):
    records = []
    dma = defaultdict(list)
    for key, record in donor.records.items():
        if not _has_source_cycles(record):
            continue
        if key.op == "Sync" and set(key.path.split("->")) <= PIPES:
            scale = 1.0
        elif (key.op in DMA_RATES or key.op in ELEMENTWISE) and key == Primitive.tile(
            key.op, "float32", "float32", key.elements, alignment
        ):
            if key.op in DMA_RATES:
                dma[key.op].append(record)
                continue
            scale = vector_scale
        else:
            continue
        records.append(
            Record(
                key, record.original_cycles * scale / target_ghz, source_label,
                original_cycles=record.original_cycles, modeled_soc=SOURCE,
            )
        )
    return records, dma


def _dma_records(dma, path_rates, target_ghz, source_label, dma_overlap):
    records = []
    for op, series in dma.items():
        series.sort(key=lambda r: r.key.elements)
        if len(series) < 2:
            continue  # No independent size point to separate startup from payload.
        source_rate, target_rate = path_rates[op]
        for index, record in enumerate(series):
            neighbour = series[index - 1 if index else 1]
            cycles, interval = _dma_cycles(record, neighbour, source_rate / target_rate,
                                          target_rate, dma_overlap)
            records.append(
                Record(
                    record.key, cycles / target_ghz, source_label,
                    original_cycles=record.original_cycles, modeled_soc=SOURCE,
                    issue_interval_ns=None if interval is None else interval / target_ghz,
                )
            )
    return records


def _warm_records(service, path_rates, target_ghz, alignment):
    records = []
    size = service["transfer_bytes"]
    label = f"msprof {TARGET} warm DMA controls / {service['capture_sha256']}"
    for op, timing in service["paths"].items():
        issue = max(timing["stream_interval_ns"], size / (path_rates[op][1] * target_ghz))
        key = Primitive.tile(op, "float32", "float32", size // 4, alignment)
        records.append(Record(key, max(timing["fenced_pipe_ns"], issue), label,
                              issue_interval_ns=issue, modeled_soc=TARGET))
    return records, label


def _resource_rates(provenance, source_label, service, records, alignment):
    target_ghz = provenance["clock_ghz"]
    shared_bytes_per_cycle = provenance.get(
        "shared_effective_bytes_per_cycle", provenance["shared_ddr_bytes_per_cycle"]
    )
    shared_rate = shared_bytes_per_cycle * target_ghz
    rates = [
        ResourceRate("Vector", 1, mode, shared_rate, source_label)
        for mode in ("gm_mixed", "gm_read", "gm_write")
    ]
    if service is not None:
        warm, label = _warm_records(service, provenance["dma_bytes_per_cycle"], target_ghz, alignment)
        records.extend(warm)
        rates.append(ResourceRate("Vector", 1, "gm_mixed_2r1w",
                                  min(shared_rate, service["mixed_2r1w_bytes_per_ns"]), label))
    return rates


def _source_digest(records):
    measured = [record for record in records if record.original_cycles is not None]
    measured.sort(key=lambda record: record.key)
    return digest([[record.key.document(), record.original_cycles] for record in measured])


def project_310p3(donor, platform_dir, plans, *, vector_scale=1.0, l2_hit_rate=0.0,
                  dma_overlap=False, dma_service=None):
    """Return a target profile for these plans plus the assumptions used to build it."""
    if donor.modeled_soc != SOURCE:
        raise ValueError(f"projection requires an effective msKPP model of {SOURCE}")
    if not isfinite(vector_scale) or vector_scale <= 0:
        raise ValueError("projection vector scale must be finite and positive")
    if not isfinite(l2_hit_rate) or not 0 <= l2_hit_rate <= 1:
        raise ValueError("projection L2 hit rate must be a finite byte fraction in [0, 1]")
    device = read_device(TARGET, platform_dir)
    alignment = device.dma_alignment_bytes
    service = None
    if dma_service is not None:
        if not dma_overlap or l2_hit_rate != 1:
            raise ValueError("warm DMA service requires DMA overlap and an L2 fraction of 1")
        service = read_dma_service(dma_service, alignment)
    check_projection_plans(
        plans, dma_elements=service["transfer_bytes"] // 4 if service else None,
        alignment=alignment,
    )
    provenance = platform_rates(donor, platform_dir, vector_scale, l2_hit_rate)
    source_label = _projection_label(provenance, dma_overlap, l2_hit_rate, service)
    target_ghz = provenance["clock_ghz"]
    records, dma = _project_records(
        donor, alignment, vector_scale, target_ghz, source_label
    )
    if service is None:
        records.extend(_dma_records(dma, provenance["dma_bytes_per_cycle"], target_ghz, source_label, dma_overlap))
    if not records:
        raise ValueError("source profile has no supported 910B1 msKPP cycle records")
    rates = _resource_rates(provenance, source_label, service, records, alignment)
    provenance["source_cycles_sha256"] = _source_digest(records)
    profile = Profile(device, records, digest(provenance), SOURCE, resource_rates=rates)
    return profile, provenance
