# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Analytical cost model for Ascend C operators in the CRC campaign harness.

Calculates memory traffic (GM), vector and transcendental unit work, buffer
footprints (UB), and execution time bounds [T_lower, T_upper] prior to building.
Maps bounded times to CANN Bench score predictions using official hardware anchors.
"""

from dataclasses import dataclass, field
import math
from typing import Any, Sequence

DTYPE_BYTES: dict[str, int] = {
    "float32": 4,
    "fp32": 4,
    "float16": 2,
    "fp16": 2,
    "bfloat16": 2,
    "bf16": 2,
    "int32": 4,
    "int16": 2,
    "int8": 1,
    "uint8": 1,
    "bool": 1,
}


@dataclass(frozen=True)
class PlatformParams:
    """Hardware platform facts and calibrated throughput parameters."""

    soc: str = "ascend910b"
    cann_version: str = "9.1.0"
    ub_capacity_bytes: int = 196608  # 192 KiB safe limit (80% of 256 KiB)
    platform_ub_bytes: int = 262144  # 256 KiB physical UB
    aiv_cores: int = 24  # Vector AI Cores on device
    effective_bandwidth_bytes_per_us: float = 800000.0  # ~800 GB/s HBM bandwidth
    effective_vector_work_per_us: float = 10000000.0  # 10M vector ops/us
    effective_special_work_per_us: float = 2500000.0  # 2.5M transcendental ops/us
    launch_overhead_us: float = 2.5  # Kernel launch dispatch latency
    descriptor_cost_us: float = 0.05  # DMA descriptor & queue transfer cost
    sync_cost_us: float = 0.05  # Pipe barrier / event synchronization cost
    source: str = "platform_default"

    def to_parameter_records(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "ub_bytes",
                "value": self.ub_capacity_bytes,
                "unit": "bytes",
                "source": self.source,
            },
            {
                "name": "platform_ub_bytes",
                "value": self.platform_ub_bytes,
                "unit": "bytes",
                "source": self.source,
            },
            {
                "name": "aiv_cores",
                "value": self.aiv_cores,
                "unit": "cores",
                "source": self.source,
            },
            {
                "name": "effective_bandwidth_bytes_per_us",
                "value": self.effective_bandwidth_bytes_per_us,
                "unit": "bytes/us",
                "source": self.source,
            },
            {
                "name": "effective_vector_work_per_us",
                "value": self.effective_vector_work_per_us,
                "unit": "ops/us",
                "source": self.source,
            },
            {
                "name": "effective_special_work_per_us",
                "value": self.effective_special_work_per_us,
                "unit": "ops/us",
                "source": self.source,
            },
            {
                "name": "launch_overhead_us",
                "value": self.launch_overhead_us,
                "unit": "us",
                "source": self.source,
            },
        ]


@dataclass(frozen=True)
class NormalizedCase:
    """Normalized case record with shape, dtype, and optional benchmark anchors."""

    case_id: str
    total_elements: int
    dtype: str
    dtype_bytes: int
    shape: list[int]
    rank: int
    attrs: dict[str, Any] = field(default_factory=dict)
    baseline_perf_us: float | None = None
    t_hw_us: float | None = None


@dataclass(frozen=True)
class BufferSpec:
    """Specification of an on-chip Unified Buffer (UB) allocation."""

    name: str
    elements: int
    element_bytes: int
    slots: int = 1  # 1 for single buffering, 2 for ping-pong double buffering


@dataclass(frozen=True)
class ArchitecturePlan:
    """Candidate initial operator architecture for evaluation."""

    name: str
    tile_size: int
    buffering: str  # 'single' or 'ping_pong'
    in_queue_depth: int
    out_queue_depth: int
    work_buffers: tuple[BufferSpec, ...]
    core_allocation: str = "saturate_aiv"
    tail_strategy: str = "data_copy_pad_aligned"
    algorithm: str = "direct_fp32_compute"

    def buffers_for_dtype(self, dtype_bytes: int) -> list[BufferSpec]:
        """Generate complete buffer list for a given input/output dtype size."""
        return [
            BufferSpec("inQueue", self.tile_size, dtype_bytes, self.in_queue_depth),
            BufferSpec("outQueue", self.tile_size, dtype_bytes, self.out_queue_depth),
            *self.work_buffers,
        ]


@dataclass(frozen=True)
class CaseCostPrediction:
    """Detailed cost model predictions for a single case under an architecture."""

    case_id: str
    time_us_low: float
    time_us_high: float
    dominant_terms: list[str]
    uncertainties: list[str]
    score_status: str  # 'estimated' or 'unavailable'
    predicted_score_low: float | None = None
    predicted_score_high: float | None = None
    active_cores: int = 1
    tiles_per_core: int = 1
    gm_bytes: int = 0
    peak_ub_bytes: int = 0
    fits_ub: bool = True


def get_default_platform_params(
    soc: str = "ascend910b", cann_version: str = "9.1.0", device_name: str | None = None
) -> PlatformParams:
    """Return default platform parameters for Ascend 910B."""
    return PlatformParams(soc=soc, cann_version=cann_version, source="platform_default")


def check_ub_budget(
    buffers: Sequence[BufferSpec], capacity_bytes: int, overhead_bytes: int = 0
) -> dict[str, Any]:
    """Validate that planned buffers fit within the safe UB capacity.

    Ascend C enforces 32-byte alignment per memory block and queue slot.
    """
    if type(capacity_bytes) is not int or capacity_bytes <= 0:
        raise ValueError("capacity_bytes must be a positive integer")
    total = 0
    buffer_breakdown = []
    for buf in buffers:
        if buf.elements <= 0 or buf.element_bytes <= 0 or buf.slots <= 0:
            raise ValueError(f"invalid buffer spec: {buf}")
        raw_size = buf.elements * buf.element_bytes
        aligned_slot_bytes = ((raw_size + 31) // 32) * 32
        total_buf_bytes = aligned_slot_bytes * buf.slots
        total += total_buf_bytes
        buffer_breakdown.append(
            {
                "name": buf.name,
                "elements": buf.elements,
                "element_bytes": buf.element_bytes,
                "slots": buf.slots,
                "slot_bytes_aligned": aligned_slot_bytes,
                "total_bytes": total_buf_bytes,
            }
        )
    total += overhead_bytes
    return {
        "peak_bytes": total,
        "capacity_bytes": capacity_bytes,
        "fits": total <= capacity_bytes,
        "utilization_ratio": round(total / capacity_bytes, 4),
        "buffers": buffer_breakdown,
    }


def normalize_case(
    spec: dict[str, Any], case_id: str, perf_metadata: dict[str, Any] | None = None
) -> NormalizedCase:
    """Convert raw task case spec into a NormalizedCase instance."""
    input_shape = spec.get("input_shape")
    if isinstance(input_shape, list) and input_shape:
        shape = input_shape[0] if isinstance(input_shape[0], list) else input_shape
    elif "shape" in spec:
        shape = spec["shape"]
    else:
        shape = [1]
    if not shape or not all(isinstance(d, int) and d > 0 for d in shape):
        shape = [1]

    total_elements = math.prod(shape)
    input_dtype = spec.get("dtype")
    if isinstance(input_dtype, list) and input_dtype:
        dtype_str = str(input_dtype[0]).lower()
    else:
        dtype_str = str(spec.get("dtype", "float32")).lower()

    dtype_bytes = DTYPE_BYTES.get(dtype_str, 4)
    attrs = spec.get("attrs") or {}

    baseline_us = None
    hw_us = None
    if perf_metadata:
        case_perf = perf_metadata.get(case_id) or {}
        b = case_perf.get("baseline_perf_us")
        h = case_perf.get("t_hw_us")
        if isinstance(b, (int, float)) and math.isfinite(b) and b > 0:
            baseline_us = float(b)
        if isinstance(h, (int, float)) and math.isfinite(h) and h > 0:
            hw_us = float(h)

    return NormalizedCase(
        case_id=case_id,
        total_elements=total_elements,
        dtype=dtype_str,
        dtype_bytes=dtype_bytes,
        shape=list(shape),
        rank=len(shape),
        attrs=attrs,
        baseline_perf_us=baseline_us,
        t_hw_us=hw_us,
    )


def calculate_work_traffic(
    case: NormalizedCase, arch: ArchitecturePlan, platform: PlatformParams
) -> dict[str, Any]:
    """Calculate exact memory traffic, vector work, and queue scheduling counts."""
    n = case.total_elements
    # Host tiling: BlockDim = saturate up to AIV cores
    block_factor = ((n + platform.aiv_cores - 1) // platform.aiv_cores + 31) // 32 * 32
    active_cores = min(
        platform.aiv_cores, max(1, (n + block_factor - 1) // block_factor)
    )
    elements_per_core = (n + active_cores - 1) // active_cores
    tiles_per_core = max(1, (elements_per_core + arch.tile_size - 1) // arch.tile_size)

    # GM Traffic: 1 read + 1 write of N elements
    gm_read_bytes = n * case.dtype_bytes
    gm_write_bytes = n * case.dtype_bytes
    total_gm_bytes = gm_read_bytes + gm_write_bytes

    # Operation counts per element:
    # Basic Exp operator involves: Cast (if fp16/bf16) + Muls + Adds + (optional Muls) + Exp + Cast
    is_fp32 = case.dtype in ("float32", "fp32")
    vector_ops_per_element = 3.0 if is_fp32 else 5.0
    special_ops_per_element = (
        1.0  # Exp intrinsic is 1 special transcendental op per element
    )

    total_vector_work = n * vector_ops_per_element
    total_special_work = n * special_ops_per_element

    # Check UB footprint
    buffers = arch.buffers_for_dtype(case.dtype_bytes)
    ub_check = check_ub_budget(buffers, platform.ub_capacity_bytes)

    return {
        "active_cores": active_cores,
        "elements_per_core": elements_per_core,
        "tiles_per_core": tiles_per_core,
        "total_gm_bytes": total_gm_bytes,
        "gm_read_bytes": gm_read_bytes,
        "gm_write_bytes": gm_write_bytes,
        "total_vector_work": total_vector_work,
        "total_special_work": total_special_work,
        "ub_check": ub_check,
    }


def _estimate_score_interval(case, t_lower, t_upper):
    score_status = "unavailable"
    score_low = None
    score_high = None

    if case.baseline_perf_us is not None and case.t_hw_us is not None:
        b = case.baseline_perf_us
        h = case.t_hw_us
        b_prime = b if b > 0 else max(10.0 * h, 10.0)

        denom_low = t_lower + b_prime - 2.0 * h
        denom_high = t_upper + b_prime - 2.0 * h

        if denom_low > 0 and denom_high > 0:
            p_high = (b_prime - h) / denom_low  # lower time gives higher score
            p_low = (b_prime - h) / denom_high  # upper time gives lower score
            score_low = round(float(p_low), 6)
            score_high = round(float(p_high), 6)
            score_status = "estimated"
    return score_status, score_low, score_high


def _dominant_work_terms(t_mem, t_vec, t_special, platform):
    term_times = [
        ("gm_bandwidth", t_mem),
        ("vector_compute", t_vec),
        ("special_transcendental", t_special),
        ("launch_overhead", platform.launch_overhead_us),
    ]
    term_times.sort(key=lambda item: -item[1])
    dominant_terms = [
        item[0] for item in term_times if item[1] >= 0.2 * max(t_mem, t_vec, t_special)
    ]
    return dominant_terms


def estimate_case_time(
    case: NormalizedCase, arch: ArchitecturePlan, platform: PlatformParams
) -> CaseCostPrediction:
    """Compute analytical time bounds [T_lower, T_upper] and predicted score."""
    traffic = calculate_work_traffic(case, arch, platform)
    ub_check = traffic["ub_check"]

    if not ub_check["fits"]:
        return CaseCostPrediction(
            case_id=case.case_id,
            time_us_low=float("inf"),
            time_us_high=float("inf"),
            dominant_terms=["ub_capacity_exceeded"],
            uncertainties=["ub_overflow"],
            score_status="unavailable",
            active_cores=traffic["active_cores"],
            tiles_per_core=traffic["tiles_per_core"],
            gm_bytes=traffic["total_gm_bytes"],
            peak_ub_bytes=ub_check["peak_bytes"],
            fits_ub=False,
        )

    # Core execution stages (in microseconds)
    t_mem = traffic["total_gm_bytes"] / platform.effective_bandwidth_bytes_per_us
    t_vec = traffic["total_vector_work"] / platform.effective_vector_work_per_us
    t_special = traffic["total_special_work"] / platform.effective_special_work_per_us

    k = traffic["tiles_per_core"]
    t_fixed = (
        platform.launch_overhead_us
        + k * platform.descriptor_cost_us
        + platform.sync_cost_us
    )

    # Lower bound: perfect overlap of MTE and VEC pipes
    t_lower = platform.launch_overhead_us + max(t_mem, t_vec, t_special)
    # Upper bound: completely serialized pipeline with no overlap
    t_upper = t_fixed + t_mem + t_vec + t_special

    # Identify dominant terms
    dominant_terms = _dominant_work_terms(t_mem, t_vec, t_special, platform)

    uncertainties = ["pipeline_overlap_efficiency", "l2_cache_residency"]
    if k == 1:
        uncertainties.append("small_shape_launch_dominance")

    score_status, score_low, score_high = _estimate_score_interval(
        case, t_lower, t_upper
    )

    return CaseCostPrediction(
        case_id=case.case_id,
        time_us_low=round(float(t_lower), 3),
        time_us_high=round(float(t_upper), 3),
        dominant_terms=dominant_terms,
        uncertainties=uncertainties,
        score_status=score_status,
        predicted_score_low=score_low,
        predicted_score_high=score_high,
        active_cores=traffic["active_cores"],
        tiles_per_core=traffic["tiles_per_core"],
        gm_bytes=traffic["total_gm_bytes"],
        peak_ub_bytes=ub_check["peak_bytes"],
        fits_ub=True,
    )


def predict_campaign_score(
    predictions: Sequence[CaseCostPrediction],
) -> tuple[float, float] | None:
    """Aggregate per-case predictions into overall CANN Bench score bounds [S_low, S_high].

    Formula: S = 50 + (50 / n) * sum(p_i)
    """
    if not predictions:
        return None
    if any(
        p.score_status != "estimated"
        or p.predicted_score_low is None
        or p.predicted_score_high is None
        for p in predictions
    ):
        return None
    n = len(predictions)
    sum_low = sum(p.predicted_score_low for p in predictions)
    sum_high = sum(p.predicted_score_high for p in predictions)
    score_low = 50.0 + (50.0 / n) * sum_low
    score_high = 50.0 + (50.0 / n) * sum_high
    return round(score_low, 4), round(score_high, 4)
