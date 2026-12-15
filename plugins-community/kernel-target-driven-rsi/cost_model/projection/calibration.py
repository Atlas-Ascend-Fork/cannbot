# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Read platform rates and validate the optional warm DMA calibration."""

import json
import re
from math import isfinite
from pathlib import Path

from ..initialize import read_platform
from ..profile import file_digest

SOURCE = "Ascend910B1"
TARGET = "Ascend310P3"
DMA_RATES = {"GM->UB": "ddr_read_rate", "UB->GM": "ub_to_ddr_rate"}
WARM_DMA_SERVICE = (
    Path(__file__).resolve().parents[1] / "calibrations" / "ascend310p3_warm_dma_16k.json"
)


def _positive(section, key):
    value = section.getfloat(key)
    if value is None or not isfinite(value) or value <= 0:
        raise ValueError(f"{section.name}.{key} must be finite and positive")
    return value


def _blend_rate(ddr_rate, l2_rate, hit_fraction):
    """Weight service time per byte; both rates are in bytes per cycle."""
    return 1.0 / ((1.0 - hit_fraction) / ddr_rate + hit_fraction / l2_rate)


def _check_measurement(value):
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError("expected finite positive DMA service measurements")


def read_dma_service(path, alignment):
    """Load measured service times for one aligned transfer size."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    schema = data.get("schema") if isinstance(data, dict) else None
    if schema != "310p3-warm-dma-service-v1" or data.get("soc") != TARGET:
        raise ValueError("expected Ascend310P3 warm DMA service calibration")
    size = data.get("transfer_bytes")
    paths = data.get("paths")
    capture = data.get("capture_sha256")
    if type(size) is not int or size <= 0:
        raise ValueError("invalid transfer size")
    if size % alignment or size % 4:
        raise ValueError("transfer size must align to DMA blocks and FP32 elements")
    if not isinstance(capture, str) or not re.fullmatch(r"[a-f0-9]{64}", capture):
        raise ValueError("invalid capture digest")
    if not isinstance(paths, dict) or set(paths) != set(DMA_RATES):
        raise ValueError("invalid DMA paths")
    _check_measurement(data.get("mixed_2r1w_bytes_per_ns"))
    for service in paths.values():
        if not isinstance(service, dict):
            raise ValueError("expected an object for DMA path service")
        _check_measurement(service.get("fenced_pipe_ns"))
        _check_measurement(service.get("stream_interval_ns"))
    return data


def platform_rates(donor, platform_dir, vector_scale, l2_hit_rate):
    """Build the projection metadata from both CANN platform descriptions."""
    source_path = platform_dir / f"{SOURCE}.ini"
    target_path = platform_dir / f"{TARGET}.ini"
    source_cfg = read_platform(source_path, SOURCE)
    target_cfg = read_platform(target_path, TARGET)
    target_ghz = _positive(target_cfg["AICoreSpec"], "cube_freq") / 1000
    source_rates = source_cfg["AICoreMemoryRates"]
    target_rates = target_cfg["AICoreMemoryRates"]
    path_rates = {}
    for direction, key in DMA_RATES.items():
        path_rates[direction] = [_positive(source_rates, key), _positive(target_rates, key)]
    provenance = {
        "method": "single-aicore-cold-ddr-v1",
        "source_soc": SOURCE,
        "source_profile_target": donor.device.soc,
        "target_soc": TARGET,
        "source_profile_fingerprint": donor.fingerprint,
        "source_ini_sha256": file_digest(source_path),
        "target_ini_sha256": file_digest(target_path),
        "timing_scope": "kernel body, one AI Core, contiguous cold-DDR transfers",
        "clock_ghz": target_ghz,
        "vector_cycle_scale": vector_scale,
        "dma_bytes_per_cycle": path_rates,
        "shared_ddr_bytes_per_cycle": _positive(target_rates, "ddr_rate"),
    }
    if l2_hit_rate > 0:
        _apply_l2_rates(provenance, target_rates, l2_hit_rate)
    return provenance


def _apply_l2_rates(provenance, target_rates, l2_hit_rate):
    l2_rates = {
        "GM->UB": _positive(target_rates, "l2_read_rate"),
        "UB->GM": min(
            _positive(target_rates, "ub_to_l2_rate"),
            _positive(target_rates, "l2_write_rate"),
        ),
    }
    l2_shared = _positive(target_rates, "l2_rate")
    ddr_rates = {}
    effective_rates = {}
    for direction, rates in provenance["dma_bytes_per_cycle"].items():
        source, ddr = rates
        ddr_rates[direction] = ddr
        l2 = l2_rates.get(direction)
        if l2 is None:
            raise ValueError(f"missing L2 rate for {direction}")
        effective_rates[direction] = [source, _blend_rate(ddr, l2, l2_hit_rate)]
    provenance["method"] = "single-aicore-ddr-l2-v1"
    provenance["timing_scope"] = (
        "kernel body, one AI Core, assumed L2-served fraction of read and write bytes"
    )
    provenance["l2_hit_rate"] = l2_hit_rate
    provenance["target_l2_bytes_per_cycle"] = l2_rates
    provenance["target_ddr_bytes_per_cycle"] = ddr_rates
    provenance["shared_l2_bytes_per_cycle"] = l2_shared
    provenance["shared_effective_bytes_per_cycle"] = _blend_rate(
        provenance["shared_ddr_bytes_per_cycle"], l2_shared, l2_hit_rate
    )
    provenance["dma_bytes_per_cycle"] = effective_rates
