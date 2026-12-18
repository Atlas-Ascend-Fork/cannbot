# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Portable, validated cost cache. This module has no profiler dependencies."""

from __future__ import annotations

import json
from bisect import bisect_left
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from math import isfinite
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple

from .graph import DTYPE_BYTES
from .operations import (
    CUBE_SPACES,
    CUBE_TILE_MK,
    PAYLOAD_TRANSFERS,
    PLAN_PIPES,
    REDUCTION_APIS,
    TRANSFERS,
    VECTOR_APIS,
    dimension_signature,
    external_operation,
    tile_path,
)

SCHEMA = "cost-model-v1"
CSV_SCHEMA = "mindstudio-kpp-isolated-v1"
SYNC_SCHEMA = "mindstudio-kpp-flag-pair-v1"
RENDEZVOUS_SCHEMA = "mindstudio-kpp-aiv-rendezvous-v1"

# Older bundles named the same formats after the first tested simulator.
# Validate their original identities without changing cache fingerprints.
_LEGACY_SCHEMAS = (
    "mindstudio-kpp-26.1.0-isolated-v1",
    "mindstudio-kpp-26.1.0-flag-pair-v1",
    "mindstudio-kpp-26.1.0-aiv-rendezvous-v1",
)


def _sync_paths():
    values = set()
    for src in PLAN_PIPES:
        for dst in PLAN_PIPES:
            if src == dst:
                continue
            values.add(f"{src}->{dst}")
    return values


SYNC_PATHS = _sync_paths() | {"slot_reuse"}


def digest(value) -> str:
    return sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def file_digest(path: Path) -> str:
    checksum = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(64 * 1024), b""):
            checksum.update(block)
    return checksum.hexdigest()


@dataclass(frozen=True)
class Device:
    soc: str
    ub_bytes: int
    ub_alignment_bytes: int
    dma_alignment_bytes: int
    vector_cores: int
    provenance: str
    soc_family: str = ""
    cube_cores: int = 0
    local_memory_bytes: dict[str, int] = field(default_factory=dict)

    def __post_init__(self):
        limits = (
            self.ub_bytes,
            self.ub_alignment_bytes,
            self.dma_alignment_bytes,
            self.vector_cores,
        )
        if (
            not self.soc
            or not self.provenance
            or any(type(n) is not int or n <= 0 for n in limits)
        ):
            raise ValueError(
                "missing SoC identity, provenance or positive device limits"
            )
        if type(self.cube_cores) is not int or self.cube_cores < 0:
            raise ValueError("invalid Cube core limit")
        if any(
            space not in CUBE_SPACES or type(size) is not int or size <= 0
            for space, size in self.local_memory_bytes.items()
        ):
            raise ValueError("invalid Cube local memory limit")


def _has_valid_gather_layout(primitive):
    if (
        primitive.op not in {"VGATHER", "VGATHERB"}
        or not primitive.ub_stride_bytes
        or primitive.dtype not in DTYPE_BYTES
    ):
        return False
    if (
        primitive.ub_stride_bytes % DTYPE_BYTES[primitive.dtype]
        or primitive.ub_offset_bytes % DTYPE_BYTES[primitive.dtype]
    ):
        return False
    return not (
        primitive.op == "VGATHERB"
        and (primitive.ub_offset_bytes % 32 or primitive.ub_stride_bytes % 32)
        or primitive.ub_offset_bytes
        >= primitive.elements * DTYPE_BYTES[primitive.dtype]
    )


def _has_valid_dma_layout(primitive):
    if (
        primitive.op not in TRANSFERS
        or "GM" not in primitive.op
        or primitive.dtype not in DTYPE_BYTES
    ):
        return False
    if not primitive.dma_blocks or primitive.elements % primitive.dma_blocks:
        return False
    if (
        primitive.gm_offset_mod_bytes >= primitive.alignment_bytes
        or primitive.gm_offset_mod_bytes % DTYPE_BYTES[primitive.dtype]
    ):
        return False
    if (
        primitive.gm_gap_bytes % DTYPE_BYTES[primitive.dtype]
        or primitive.local_gap_bytes % DTYPE_BYTES[primitive.dtype]
    ):
        return False
    return not (
        primitive.local_gap_bytes
        and "UB" not in primitive.op
        or (
            primitive.dma_blocks == 1
            and (primitive.gm_gap_bytes or primitive.local_gap_bytes)
        )
    )


def _is_task_start(primitive):
    if not (primitive.op == "TaskStart" and primitive.path in {"Vector", "Cube"}):
        return False
    if (
        bool(primitive.dtype)
        or bool(primitive.out_dtype)
        or primitive.alignment_bytes != 0
    ):
        return False
    return type(primitive.elements) is int and primitive.elements > 0


def _is_scalar_control(primitive, kind, signature):
    if not (
        primitive.op == "ScalarControl"
        and (
            primitive.path == "barrier_all"
            or (kind in {"address", "loop", "queue"} and signature.strip())
        )
    ):
        return False
    if (primitive.dtype, primitive.out_dtype, primitive.alignment_bytes) != ("", "", 0):
        return False
    if not (type(primitive.elements) is int and primitive.elements > 0):
        return False
    return primitive.path != "barrier_all" or primitive.elements == 1


def _is_core_rendezvous(primitive):
    if not (
        primitive.op == "SyncAll"
        and primitive.path == "aiv/sync-all-mode0"
        or (primitive.op == "Rendezvous" and primitive.path == "aiv/mte3-to-mte2-v1")
    ):
        return False
    if (primitive.dtype, primitive.out_dtype, primitive.alignment_bytes) != ("", "", 0):
        return False
    return type(primitive.elements) is int and primitive.elements >= 2


def _has_typed_extent(primitive):
    if primitive.dtype not in DTYPE_BYTES or primitive.out_dtype not in DTYPE_BYTES:
        return False
    if type(primitive.elements) is not int or primitive.elements <= 0:
        return False
    return not (
        type(primitive.alignment_bytes) is not int or primitive.alignment_bytes <= 0
    )


def _is_aligned_matrix(primitive, dims):
    if not (dims[0] % 16 == 0 and dims[1] % (32 // DTYPE_BYTES[primitive.dtype]) == 0):
        return False
    return not primitive.nd_to_nz or primitive.dtype in {
        "float16",
        "bfloat16",
        "float32",
        "int8",
    }


def _is_tile_operation(primitive):
    if not (
        primitive.path == tile_path(primitive.op)
        and (primitive.op == "Cast" or primitive.dtype == primitive.out_dtype)
    ):
        return False
    return primitive.op != "Transpose16" or primitive.elements == 256


def _is_bit_sort(primitive):
    if not (primitive.op == "VBITSORT" and primitive.path == "UB->UB/pair32-v1"):
        return False
    return (
        primitive.dtype in {"float16", "float32"}
        and primitive.out_dtype == "uint32"
        and (primitive.elements == 32)
    )


def _is_merge_sort(primitive):
    if not (
        primitive.op == "VMRGSORT"
        and primitive.dtype in {"float16", "float32"}
        and (primitive.out_dtype == "uint32")
    ):
        return False
    return bool(
        primitive.dimensions
        and max(primitive.dimensions) < 4096
        and (sum(primitive.dimensions) == primitive.elements)
    )


def _is_vector_copy(primitive):
    if not (primitive.op in {"VECTORDUP", "VCOPY"} and primitive.path == "UB->UB"):
        return False
    return bool(
        primitive.dtype == primitive.out_dtype
        and primitive.dtype in {"uint16", "uint32", "float16", "float32"}
        and (primitive.op != "VCOPY" or primitive.dtype.startswith("uint"))
    )


class PrimitiveSeries(NamedTuple):
    """Sampling dimensions shared by primitive cost records."""

    op: str
    dtype: str
    out_dtype: str
    path: str
    alignment_bytes: int
    dma_blocks: int
    gm_gap_bytes: int
    gm_offset_mod_bytes: int
    local_gap_bytes: int
    cache_regime: str
    ub_stride_bytes: int
    ub_offset_bytes: int


@dataclass(frozen=True, order=True)
class Primitive:
    op: str
    dtype: str = ""
    out_dtype: str = ""
    path: str = ""
    alignment_bytes: int = 0
    elements: int = 0
    # Zero blocks selects the historical extent-only transfer signature.
    dma_blocks: int = 0
    gm_gap_bytes: int = 0
    gm_offset_mod_bytes: int = 0
    local_gap_bytes: int = 0
    cache_regime: str = ""
    ub_stride_bytes: int = 0
    ub_offset_bytes: int = 0

    def __post_init__(self):
        self._validate_memory_geometry()
        if _is_task_start(self):
            return
        kind, _, signature = self.path.partition("/")
        if _is_scalar_control(self, kind, signature):
            return
        is_overhead = (self.op == "Launch" and self.path == "host->device") or (
            self.op == "Sync" and self.path in SYNC_PATHS
        )
        if is_overhead:
            if (self.dtype, self.out_dtype, self.alignment_bytes, self.elements) == (
                "",
                "",
                0,
                0,
            ):
                return
        if _is_core_rendezvous(self):
            return
        if not _has_typed_extent(self):
            raise ValueError(f"invalid primitive {self}")
        if self._is_data_transfer() or self._is_vector_reduction():
            return
        if self._is_sorted_vector_layout() or self._is_gather_or_matmul():
            return
        raise ValueError(f"invalid or unsupported primitive {self}")

    @property
    def dimensions(self):
        if self.op in REDUCTION_APIS or self.op == "VBRCB":
            return dimension_signature(self.path, "UB->UB/", 2)
        if self.op == "VMRGSORT":
            return dimension_signature(self.path, "UB->UB/pairmerge2/", 2)
        if self.op == "VREDUCE":
            for layout in ("pairs-score32", "pairs-score16", "pairs-index32"):
                dims = dimension_signature(self.path, f"UB->UB/{layout}/", 1)
                if dims:
                    return dims
        if self.op in {"VGATHER", "VGATHERB"}:
            return dimension_signature(self.path, "UB->UB/offset-table/", 2)
        if self.op in TRANSFERS and "UB" not in self.op:
            if self.nd_to_nz:
                return dimension_signature(self.path, "GM->L1/ND->NZ/", 2)
            if self.nz_to_nd:
                return dimension_signature(self.path, "L0C->GM/NZ->ND/", 2)
            dims = dimension_signature(self.path, f"{self.op}/NZ/", 2)
            if not dims:
                # Explicit no-layout-change form, e.g. L0C->L1/NZ->NZ/32x512 for
                # the INT8 dequant accumulator move.
                dims = dimension_signature(self.path, f"{self.op}/NZ->NZ/", 2)
            return dims
        if self.op == "MMAD":
            mode = self.path.rsplit("/", 1)[-1]
            if mode in {"init", "accumulate"}:
                return dimension_signature(
                    self.path.removesuffix(f"/{mode}"), "L0A+L0B->L0C/NZ/", 3
                )
        return ()

    @property
    def external(self):
        return external_operation(self.op)

    @property
    def nd_to_nz(self):
        return self.op == "GM->L1" and self.path.startswith("GM->L1/ND->NZ/")

    @property
    def nz_to_nd(self):
        return self.op == "L0C->GM" and self.path.startswith("L0C->GM/NZ->ND/")

    @property
    def vector_operands(self):
        """Return the local (dtype, extent) of each modeled vector operand."""
        src = (self.dtype, self.elements)
        dst = (self.out_dtype, self.elements)
        if self.op in REDUCTION_APIS:
            dst = (self.out_dtype, self.dimensions[0])
        elif self.op == "VBRCB":
            rows, _ = self.dimensions
            src = (self.dtype, rows)
        elif self.op == "VBITSORT":
            return (src, ("uint32", 32)), ("uint32", 64)
        elif self.op == "VMRGSORT":
            return tuple(("uint32", 2 * size) for size in self.dimensions), (
                "uint32",
                2 * self.elements,
            )
        elif self.op == "VREDUCE":
            dst = (self.out_dtype, self.dimensions[0])
        elif self.op == "VECTORDUP":
            return (), dst
        elif self.op in {"VGATHER", "VGATHERB"}:
            _, outputs = self.dimensions
            count = (
                outputs
                if self.op == "VGATHER"
                else outputs * DTYPE_BYTES[self.dtype] // 32
            )
            return (src, ("uint32", count)), (self.out_dtype, outputs)
        return (src,) * (VECTOR_APIS[self.op][1] if self.op in VECTOR_APIS else 1), dst

    @property
    def series(self):
        return PrimitiveSeries(
            self.op,
            self.dtype,
            self.out_dtype,
            self.path,
            self.alignment_bytes,
            self.dma_blocks,
            self.gm_gap_bytes,
            self.gm_offset_mod_bytes,
            self.local_gap_bytes,
            self.cache_regime,
            self.ub_stride_bytes,
            self.ub_offset_bytes,
        )

    @classmethod
    def tile(cls, op, dtype, out_dtype, elements, alignment_bytes):
        return cls(op, dtype, out_dtype, tile_path(op), alignment_bytes, elements)

    def document(self):
        """Preserve the fingerprint of existing extent-only calibrations."""
        data = asdict(self)
        for field_name in ("cache_regime", "ub_stride_bytes", "ub_offset_bytes"):
            if not data[field_name]:
                del data[field_name]
        if not self.dma_blocks:
            for field_name in (
                "dma_blocks",
                "gm_gap_bytes",
                "gm_offset_mod_bytes",
                "local_gap_bytes",
            ):
                del data[field_name]
        return data

    def _is_data_transfer(self):
        if external_operation(self.op) and self.path:
            return True
        if (
            self.op in PAYLOAD_TRANSFERS
            and self.path == PAYLOAD_TRANSFERS[self.op]
            and self.dtype == self.out_dtype
        ):
            return True
        if self.op in TRANSFERS and "UB" not in self.op:
            dims = self.dimensions
            if (
                dims
                and self.dtype == self.out_dtype
                and dims[0] * dims[1] == self.elements
            ):
                if _is_aligned_matrix(self, dims):
                    return True
        elif self.op in VECTOR_APIS or self.op in TRANSFERS:
            if _is_tile_operation(self):
                return True
        return False

    def _is_vector_reduction(self):
        if self.op in REDUCTION_APIS and self.dtype == self.out_dtype:
            dims = self.dimensions
            if dims and dims[0] * dims[1] == self.elements and dims[1] > 1:
                return True
        if (
            self.op == "VBRCB"
            and self.dtype in {"uint16", "uint32"}
            and self.dtype == self.out_dtype
        ):
            dims = self.dimensions
            if dims and dims[0] % 8 == 0 and dims[0] * dims[1] == self.elements:
                return True
        if _is_bit_sort(self):
            return True
        return False

    def _is_sorted_vector_layout(self):
        if (
            self.op == "VCONVDEQ"
            and self.path == "UB->UB/scalar-deq"
            and (self.dtype, self.out_dtype)
            in {("int32", "float16"), ("float16", "int8")}
        ):
            return True
        if _is_merge_sort(self):
            return True
        if self.op == "VREDUCE" and self.dtype == self.out_dtype and self.dimensions:
            layout = self.path.split("/")[1]
            words = {
                "pairs-score32": ("uint32", 2),
                "pairs-index32": ("uint32", 2),
                "pairs-score16": ("uint16", 4),
            }
            if layout in words:
                dtype, stride = words[layout]
                if self.dtype == dtype and self.elements == stride * self.dimensions[0]:
                    return True
        if _is_vector_copy(self):
            return True
        return False

    def _is_gather_or_matmul(self):
        if (
            self.op in {"VGATHER", "VGATHERB"}
            and self.dtype == self.out_dtype
            and self.dtype in {"uint16", "uint32"}
        ):
            dims = self.dimensions
            if dims and dims[0] == self.elements:
                if self.op == "VGATHER" or all(
                    n % (32 // DTYPE_BYTES[self.dtype]) == 0 for n in dims
                ):
                    return True
        if self.op == "MMAD":
            dims = self.dimensions
            m_k_block = CUBE_TILE_MK.get(self.dtype)
            expected_out = "int32" if self.dtype == "int8" else "float32"
            if dims and m_k_block and self.out_dtype == expected_out:
                m, k, n = dims
                if (
                    m % 16 == k % m_k_block == n % 16 == 0
                    and m * k * n == self.elements
                ):
                    return True
        return False

    def _validate_memory_geometry(self):
        if self.cache_regime not in ("", "hot", "streaming") or (
            self.cache_regime and self.op not in {"GM->UB", "GM->L1"}
        ):
            raise ValueError("cache regime requires a GM read")
        if any(
            type(n) is not int or n < 0
            for n in (self.ub_stride_bytes, self.ub_offset_bytes)
        ):
            raise ValueError("UB offsets and strides require nonnegative byte counts")
        if self.ub_stride_bytes or self.ub_offset_bytes:
            if not _has_valid_gather_layout(self):
                raise ValueError("invalid UB gather layout")
        geometry = (
            self.dma_blocks,
            self.gm_gap_bytes,
            self.gm_offset_mod_bytes,
            self.local_gap_bytes,
        )
        if any(type(n) is not int or n < 0 for n in geometry):
            raise ValueError("DMA geometry requires nonnegative integers")
        if any(geometry):
            if not _has_valid_dma_layout(self):
                raise ValueError("invalid GM descriptor geometry or base offset")


def _invalid_issue_interval(record):
    if record.issue_interval_ns is None:
        return False
    if record.ns is None or type(record.issue_interval_ns) not in (float, int):
        return True
    if not isfinite(record.issue_interval_ns) or record.issue_interval_ns <= 0:
        return True
    return record.key.op in {"Sync", "Rendezvous", "SyncAll", "Launch", "TaskStart"}


@dataclass(frozen=True)
class Record:
    key: Primitive
    ns: float | None
    source: str
    reason: str | None = None
    raw_files: tuple[tuple[str, str], ...] = ()
    original_us: float | None = None
    original_cycles: int | None = None
    modeled_soc: str | None = None
    issue_interval_ns: float | None = None

    def __post_init__(self):
        if not self.source or (self.ns is None) != bool(self.reason):
            raise ValueError(
                "each record needs provenance and either cost or an absence reason"
            )
        if self.ns is not None and (not isfinite(self.ns) or self.ns <= 0):
            raise ValueError("cost must be finite and positive")
        if _invalid_issue_interval(self):
            raise ValueError(
                "issue_interval_ns requires an action with finite positive latency and interval"
            )

    def document(self):
        data = asdict(self)
        data["key"] = self.key.document()
        if self.issue_interval_ns is None:
            del data["issue_interval_ns"]
        return data


@dataclass(frozen=True)
class Cost:
    ns: float | None
    kind: str
    records: tuple[Record, ...] = ()
    reason: str | None = None
    issue_interval_ns: float | None = None


def _is_valid_pipeline_rate(model):
    if (
        model.core_type not in {"Vector", "Cube"}
        or type(model.cores) is not int
        or model.cores < 1
    ):
        return False
    if (
        type(model.units_per_ns) not in (float, int)
        or not isfinite(model.units_per_ns)
        or model.units_per_ns <= 0
    ):
        return False
    return isinstance(model.source, str) and bool(model.source.strip())


@dataclass(frozen=True)
class ResourceRate:
    core_type: str
    cores: int
    resource: str
    units_per_ns: float
    source: str

    def __post_init__(self):
        if not _is_valid_pipeline_rate(self):
            raise ValueError(
                "resource calibration requires cores, positive finite rate and provenance"
            )
        compute = (
            "vector_elements_ceiling"
            if self.core_type == "Vector"
            else "cube_macs_ceiling"
        )
        if self.resource not in {
            "gm_read",
            "gm_write",
            "gm_mixed",
            "gm_mixed_2r1w",
            "gm_bytes_ceiling",
            compute,
        }:
            raise ValueError("unknown resource or incompatible core type")


def _accepts_profile_identity(identity, content):
    if identity["schema"] != SCHEMA:
        return False
    schemas = (CSV_SCHEMA, SYNC_SCHEMA, RENDEZVOUS_SCHEMA)
    if not any(
        identity["csv_schema"] == csv
        and identity.get("sync_schema") in (None, sync)
        and identity.get("rendezvous_schema") in (None, rendezvous)
        for csv, sync, rendezvous in (schemas, _LEGACY_SCHEMAS)
    ):
        return False
    return not (content["unit"] != "ns" or digest(identity) != content["fingerprint"])


def _interpolated_cost(points, right, key):
    lo, hi = points[right - 1], points[right]
    if lo.ns is not None and hi.ns is not None:
        fraction = (key.elements - lo.key.elements) / (
            hi.key.elements - lo.key.elements
        )
        interval = None
        if lo.issue_interval_ns is not None and hi.issue_interval_ns is not None:
            interval = lo.issue_interval_ns + fraction * (
                hi.issue_interval_ns - lo.issue_interval_ns
            )
        return Cost(
            lo.ns + fraction * (hi.ns - lo.ns),
            "interpolated",
            (lo, hi),
            "linear interpolation without a validated error bound",
            interval,
        )
    return Cost(
        None,
        "missing",
        (lo, hi),
        "interpolation bracket contains an uncovered grid point",
    )


def _missing_series_cost(key):
    if key.op == "SyncAll":
        return Cost(
            None,
            "missing",
            reason="msKPP has no verified hardware SyncAll/FFTS timing for this core count",
        )
    if key.op == "Rendezvous":
        return Cost(
            None,
            "missing",
            reason="no exact msKPP cross-core scheduler trace for this core count",
        )
    if key.op in {"Launch", "Sync"}:
        return Cost(None, "missing", reason="no cached overhead for this path")
    return Cost(
        None, "missing", reason="no cached series or size outside its sampled range"
    )


class Profile:
    def __init__(
        self,
        device: Device,
        records,
        fingerprint: str = "",
        modeled_soc: str | None = None,
        *,
        resource_rates=(),
    ):
        self.device = device
        self.fingerprint = fingerprint
        self.modeled_soc = modeled_soc
        by_key = {}
        series = {}
        for record in records:
            if record.key in by_key:
                raise ValueError(f"duplicate cost: {record.key}")
            if record.key.op == "TaskStart":
                limit = (
                    device.vector_cores
                    if record.key.path == "Vector"
                    else device.cube_cores
                )
                if record.key.elements > limit:
                    raise ValueError("TaskStart block count exceeds device limit")
            by_key[record.key] = record
            series.setdefault(record.key.series, []).append(record)
        self.records = MappingProxyType(by_key)
        self.pipelined_series = frozenset(
            r.key.series
            for r in by_key.values()
            if r.issue_interval_ns is not None and r.issue_interval_ns < r.ns
        )
        self.has_task_start = any(key.op == "TaskStart" for key in by_key)
        rates = {}
        for rate in resource_rates:
            key = (rate.core_type, rate.cores, rate.resource)
            limit = (
                device.vector_cores if rate.core_type == "Vector" else device.cube_cores
            )
            if key in rates or rate.cores > limit:
                raise ValueError("duplicate resource rate or core count exceeds device")
            rates[key] = rate
        self.resource_rates = MappingProxyType(rates)
        self._series = {
            key: tuple(sorted(points, key=lambda p: p.key.elements))
            for key, points in series.items()
        }

    @classmethod
    def load(cls, path: str | Path) -> Profile:
        path = Path(path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        content = payload["content"]
        if digest(content) != payload["sha256"]:
            raise ValueError("profile manifest checksum mismatch")
        identity = content["identity"]
        if not _accepts_profile_identity(identity, content):
            raise ValueError("incompatible profile identity, schema or time unit")
        if path.parent.name != content["fingerprint"]:
            raise ValueError("profile directory does not match the cache fingerprint")
        data = []
        checked_files = {}
        bundle = path.parent.resolve()
        for item in content["records"]:
            item["key"] = Primitive(**item["key"])
            item["raw_files"] = tuple(tuple(pair) for pair in item["raw_files"])
            for relative, checksum in item["raw_files"]:
                raw = (path.parent / relative).resolve()
                if not raw.is_relative_to(bundle):
                    raise ValueError(f"raw artifact outside profile bundle: {relative}")
                if raw not in checked_files:
                    checked_files[raw] = file_digest(raw)
                if checked_files[raw] != checksum:
                    raise ValueError(f"raw artifact checksum mismatch: {relative}")
            data.append(Record(**item))
        device = Device(**identity["device"])
        profile = cls(
            device,
            data,
            content["fingerprint"],
            content.get("modeled_soc"),
            resource_rates=[
                ResourceRate(**rate) for rate in identity.get("resource_rates", ())
            ],
        )
        expected = {Primitive(**item) for item in identity["grid"]}
        if set(profile.records) != expected or len(expected) != len(identity["grid"]):
            raise ValueError("cached records do not match the declared grid")
        for entry in identity["overheads"]:
            key = Primitive(**entry["key"])
            record = profile.records[key]
            if (record.ns, record.source, record.issue_interval_ns) != (
                entry["ns"],
                entry["source"],
                entry.get("issue_interval_ns"),
            ):
                raise ValueError(
                    "cached overheads do not match the declared calibration"
                )
        return profile

    def lookup(self, key: Primitive) -> Cost:
        exact = self.records.get(key)
        if exact is not None:
            kind = "exact" if exact.ns is not None else "missing"
            return Cost(exact.ns, kind, (exact,), exact.reason, exact.issue_interval_ns)

        if key.cache_regime or key.ub_stride_bytes or key.op == "ScalarControl":
            return Cost(
                None,
                "missing",
                reason="no matching cache, UB layout or scalar calibration",
            )
        if key.op == "TaskStart" or key.dma_blocks:
            return Cost(
                None,
                "missing",
                reason="no exact calibration for block count or DMA descriptor",
            )
        if key.external:
            return Cost(
                None,
                "missing",
                reason="no exact calibration for the custom primitive signature",
            )
        if key.dimensions or key.op in {"VBITSORT", "VCONVDEQ", *PAYLOAD_TRANSFERS}:
            return Cost(
                None,
                "missing",
                reason="no exact calibration for the shape or layout signature",
            )
        points = self._series.get(key.series, ())
        right = bisect_left(points, key.elements, key=lambda p: p.key.elements)
        if 0 < right < len(points):
            return _interpolated_cost(points, right, key)
        return _missing_series_cost(key)


def write_manifest(path: Path, identity, records, *, modeled_soc=None):
    content = {
        "identity": identity,
        "fingerprint": digest(identity),
        "unit": "ns",
        "records": [record.document() for record in records],
        "modeled_soc": modeled_soc,
    }
    path.write_text(
        json.dumps({"content": content, "sha256": digest(content)}, indent=2) + "\n",
        encoding="utf-8",
    )
