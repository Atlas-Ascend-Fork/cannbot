# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Build pre-code-generation plans for RMSNorm, Softmax and TopK manifests."""

import argparse
import sys
from collections import Counter
from dataclasses import asdict, replace
from math import gcd, isfinite, prod
from pathlib import Path

from cost_model import (
    Buffer,
    CasePlan,
    OperatorPlan,
    Phase,
    Primitive,
    Slice,
    Step,
    WorkGroup,
)
from cost_model.bench import read_cases
from cost_model.cli_output import write_json_line
from cost_model.graph import DTYPE_BYTES
from cost_model.operations import allocation_bytes
from cost_model.profile import Profile


def _reusable_allocations(physical, first, requested, occupied):
    items = []
    for buf in physical.values():
        if not (
            buf.dtype == requested.dtype
            and buf.elements >= requested.elements
            and (occupied[buf.name] < first)
        ):
            continue
        items.append(buf)
    return items


class TilePlan:
    def __init__(self, device):
        self.device = device
        self.buffers = {}
        self.steps = []

    def buffer(self, name, dtype, size):
        self.buffers[name] = Buffer(name, dtype, size)
        return Slice(name, 0, size)

    def vector(
        self,
        name,
        op,
        reads,
        out,
        *,
        path="UB->UB",
        elements=None,
        parameters=None,
        dtype=None,
        out_dtype=None,
    ):
        dtype = dtype or self.buffers[reads[0].buffer].dtype
        out_dtype = out_dtype or self.buffers[out.buffer].dtype
        if op == "VBRCB" and parameters and parameters.get("bitcast") == "float32":
            dtype = out_dtype = "uint32"
        key = Primitive(
            op,
            dtype,
            out_dtype,
            path,
            self.device.ub_alignment_bytes,
            out.elements if elements is None else elements,
        )
        self.steps.append(
            Step(name, key, tuple(reads), (out,), parameters=parameters or {})
        )
        return out

    def fill(self, name, out, value):
        dtype = self.buffers[out.buffer].dtype
        key = Primitive.tile(
            "VECTORDUP", dtype, dtype, out.elements, self.device.ub_alignment_bytes
        )
        self.steps.append(Step(name, key, writes=(out,), parameters={"value": value}))

    def copy(self, name, src, dst):
        stored_dtype = self.buffers[src.buffer].dtype
        dtype = {2: "uint16", 4: "uint32"}[DTYPE_BYTES[stored_dtype]]
        key = Primitive.tile(
            "VCOPY", dtype, dtype, dst.elements, self.device.ub_alignment_bytes
        )
        self.steps.append(
            Step(name, key, (src,), (dst,), parameters={"bitcast": stored_dtype})
        )

    def gather(self, name, src, dst, *, pattern, **parameters):
        stored_dtype = self.buffers[src.buffer].dtype
        dtype = {2: "uint16", 4: "uint32"}[DTYPE_BYTES[stored_dtype]]
        alignment = self.device.dma_alignment_bytes // 4
        table = self.buffer(
            f"{name}-offsets", "uint32", allocation_bytes(dst.elements, alignment)
        )
        self.transfer(
            f"{name}-load-offsets",
            "GM->UB",
            table,
            parameters={
                "source": "static-offset-table",
                "pattern": pattern,
                **parameters,
            },
        )
        key = Primitive(
            "VGATHER",
            dtype,
            dtype,
            f"UB->UB/offset-table/{src.elements}x{dst.elements}",
            self.device.ub_alignment_bytes,
            src.elements,
        )
        self.steps.append(
            Step(
                name,
                key,
                (src, Slice(table.buffer, 0, dst.elements)),
                (dst,),
                parameters={"bitcast": stored_dtype},
            )
        )
        return dst

    def external(
        self,
        name,
        op,
        pipe,
        signature,
        dtype,
        out_dtype,
        elements,
        reads=(),
        writes=(),
        after=(),
    ):
        key = Primitive(
            f"Ascend:{op}",
            dtype,
            out_dtype,
            f"{pipe}/{signature}",
            self.device.ub_alignment_bytes,
            elements,
        )
        self.steps.append(Step(name, key, tuple(reads), tuple(writes), tuple(after)))

    def transfer(self, name, op, span, *, offset=0, after=(), parameters=None):
        dtype = self.buffers[span.buffer].dtype
        key = Primitive.tile(
            op, dtype, dtype, span.elements, self.device.dma_alignment_bytes
        )
        reads, writes = ((span,), ()) if op == "UB->GM" else ((), (span,))
        self.steps.append(
            Step(
                name,
                key,
                reads,
                writes,
                tuple(after),
                gm_offset_bytes=offset,
                parameters=parameters or {},
            )
        )

    def phase(self, tiles, slots, core_limit=None):
        cores = min(tiles, core_limit or self.device.vector_cores)
        base, extra = divmod(tiles, cores)
        return Phase(
            tuple(
                WorkGroup(
                    tuple(self.buffers.values()),
                    tuple(self.steps),
                    count,
                    active,
                    slots,
                )
                for count, active in ((base + 1, extra), (base, cores - extra))
                if active
            )
        )

    def reuse_buffers(self):
        """Reuse an aligned allocation after the prior tensor's last access."""
        first_use, last_use = {}, {}
        for index, step in enumerate(self.steps):
            for span in (*step.reads, *step.writes):
                first_use.setdefault(span.buffer, index)
                last_use[span.buffer] = index
        physical, occupied, aliases = {}, {}, {}
        for name, first in sorted(first_use.items(), key=lambda item: item[1]):
            requested = self.buffers[name]
            available = _reusable_allocations(physical, first, requested, occupied)
            allocation = (
                min(available, key=lambda buf: buf.elements) if available else requested
            )
            physical[allocation.name] = allocation
            occupied[allocation.name] = last_use[name]
            aliases[name] = allocation.name

        def remap(spans):
            return tuple(replace(span, buffer=aliases[span.buffer]) for span in spans)

        self.buffers = physical
        self.steps = [
            replace(step, reads=remap(step.reads), writes=remap(step.writes))
            for step in self.steps
        ]


def _unsupported_sort_width(width, rows):
    if width % 8:
        return True
    return rows > 1 and width < 64 and (width != 8)


class _NormalizationTile:
    def __init__(self, shape, dtype, axis, rows, device, block_dma):
        self.dtype = dtype
        self.rows = rows
        self.block_dma = block_dma
        self.width = shape[axis]
        self.inner = prod(shape[axis + 1:])
        self.align_elems = device.dma_alignment_bytes // DTYPE_BYTES[dtype]
        self.stride = allocation_bytes(self.width, self.align_elems)
        self.work = TilePlan(device)
        self.compute_count = self.width * rows
        self.memory_count = self.stride * rows
        self.signature = f"shape={'x'.join(map(str, shape))},axis={axis},rows={rows},stride={self.stride}"
        self.aligned = (
            self.inner == 1
            and self.compute_count * DTYPE_BYTES[dtype] % device.dma_alignment_bytes
            == 0
        )

    def build(self, task, attrs):
        value = self.load("input")
        if task == "softmax":
            high = self.reduce("max", "ReduceMax", value)
            centered = self.dense(
                "centered", "Sub", value, self.broadcast("max-broadcast", high)
            )
            exp = self.dense("exp", "Exp", centered)
            summed = self.reduce("sum", "ReduceSum", exp)
            result = self.dense(
                "normalized", "Div", exp, self.broadcast("sum-broadcast", summed)
            )
        else:
            squared = self.dense("squared", "Mul", value, value)
            result = self._rms_normalize(squared, attrs, value)
        if self.dtype != "float32":
            result = self.work.vector(
                "cast-output",
                "Cast",
                (result,),
                self.work.buffer("output", self.dtype, self.compute_count),
            )
        if self.aligned:
            self.work.transfer(
                "store-output",
                "UB->GM",
                result,
                parameters={"gm_alignment": "element", "overlap": "same-core-recompute"}
                if self.block_dma
                else None,
            )
        else:
            self.work.external(
                "store-output",
                "ScatterAxisRows" if self.inner != 1 else "StoreTailRows",
                "MTE3",
                self.signature,
                self.dtype,
                self.dtype,
                self.compute_count,
                (result,),
            )
        self.work.reuse_buffers()
        return self.work

    def load(self, name):
        value = self.work.buffer(name, self.dtype, self.compute_count)
        if self.aligned and (name != "gamma" or self.stride == self.width):
            if name == "gamma":
                for row in range(self.rows):
                    self.work.transfer(
                        f"load-gamma-{row}",
                        "GM->UB",
                        Slice(name, row * self.width, self.width),
                    )
            else:
                self.work.transfer(
                    "load-input",
                    "GM->UB",
                    value,
                    parameters={"gm_alignment": "element"} if self.block_dma else None,
                )
        elif self.block_dma and name == "gamma":
            self._load_gamma_blocks(value)
        else:
            self._load_padded_rows(name, value)
        if self.dtype == "float32":
            return value
        return self.work.vector(
            f"cast-{name}",
            "Cast",
            (value,),
            self.work.buffer(f"{name}-fp32", "float32", self.compute_count),
        )

    def dense(self, name, op, *reads, count=None, parameters=None):
        if count is None:
            count = self.compute_count
        return self.work.vector(
            name,
            op,
            reads,
            self.work.buffer(name, "float32", count),
            parameters=parameters,
        )

    def reduce(self, name, op, value):
        current = self.width
        round_index = 0
        while current > 64:
            chunks = (current + 63) // 64
            # Use explicit identity padding for the final chunk of each row.
            extent = self.rows * chunks * 64
            if current % 64:
                value = self._pad_reduction_chunk(
                    name, round_index, extent, op, value, current, chunks
                )
            out = self.work.buffer(
                f"{name}-partial-{round_index}", "float32", self.rows * chunks
            )
            value = self.work.vector(
                f"{name}-partial-{round_index}",
                op,
                (value,),
                out,
                path=f"UB->UB/{self.rows * chunks}x64",
                elements=extent,
            )
            current = chunks
            round_index += 1
        if current == 1:
            return value
        return self.work.vector(
            name,
            op,
            (value,),
            self.work.buffer(name, "float32", self.rows),
            path=f"UB->UB/{self.rows}x{current}",
            elements=self.rows * current,
        )

    def broadcast(self, name, values):
        if _unsupported_sort_width(self.width, self.rows):
            expanded = self.work.buffer(name, "float32", self.compute_count)
            return self.work.gather(
                name,
                values,
                expanded,
                pattern="repeat-row-scalar",
                rows=self.rows,
                width=self.width,
            )
        if self.rows % 8:
            # A short tile still runs one Brcb repeat. Supply initialized lanes.
            padded_rows = allocation_bytes(self.rows, 8)
            padded = self.work.buffer(f"{name}-lanes", "float32", padded_rows)
            self.work.fill(f"{name}-fill-lanes", padded, 0)
            self.work.copy(
                f"{name}-copy-lanes", values, Slice(padded.buffer, 0, self.rows)
            )
            values = padded
        # UINT32 reinterprets the FP32 bits. Vectors are stored in byte-compatible buffers.
        lanes = values.elements
        blocks = self.work.vector(
            f"{name}-brcb",
            "VBRCB",
            (values,),
            self.work.buffer(f"{name}-blocks", "float32", lanes * 8),
            path=f"UB->UB/{lanes}x8",
            parameters={"bitcast": "float32"},
        )
        if self.width == 8 and lanes == self.rows:
            return blocks
        expanded = self.work.buffer(name, "float32", self.compute_count)
        return self._expand_broadcast_blocks(name, blocks, expanded, lanes)

    def _load_gamma_blocks(self, value):
        # The final complete block ends at gamma[width], so it cannot overread gamma.
        prefix_elements = self.width // self.align_elems * self.align_elems
        physical = self.work.buffer("gamma-blocks", self.dtype, self.stride)
        self.work.transfer(
            "load-gamma-main", "GM->UB", Slice(physical.buffer, 0, prefix_elements)
        )
        self.work.transfer(
            "load-gamma-end",
            "GM->UB",
            Slice(physical.buffer, prefix_elements, self.align_elems),
            offset=(self.width - self.align_elems) * DTYPE_BYTES[self.dtype],
            parameters={"gm_alignment": "element"},
        )
        self.work.gather(
            "pack-gamma",
            physical,
            value,
            pattern="repeat-row-from-overlapping-tail",
            rows=self.rows,
            width=self.width,
            block=self.align_elems,
            prefix=prefix_elements,
        )

    def _load_padded_rows(self, name, value):
        physical = self.work.buffer(
            f"{name}-padded",
            self.dtype,
            self.memory_count if name == "input" else self.stride,
        )
        key_name = (
            "GatherAxisRows" if name == "input" and self.inner != 1 else "LoadPadRows"
        )
        self.work.external(
            f"load-{name}",
            key_name,
            "MTE2",
            f"{self.signature},operand={name}",
            self.dtype,
            self.dtype,
            physical.elements,
            writes=(physical,),
        )
        self.work.gather(
            f"compact-{name}",
            physical,
            value,
            pattern="strip-row-padding",
            rows=self.rows,
            width=self.width,
            stride=self.stride,
            repeat_first_row=name == "gamma",
        )

    def _gather_reduction_padding(
        self, current, name, round_index, extent, op, value, padded, chunks
    ):
        tail = current % 64
        # Build the padded layout using positive byte offsets into a
        # contiguous source followed by one full block of the identity.
        source = self.work.buffer(f"{name}-pad-source-{round_index}", "float32", extent)
        self.work.fill(
            f"{name}-identity-{round_index}",
            source,
            0 if op == "ReduceSum" else "-inf",
        )
        self.work.copy(
            f"{name}-input-{round_index}",
            value,
            Slice(source.buffer, 0, value.elements),
        )
        self.work.gather(
            f"{name}-pad-{round_index}",
            source,
            padded,
            pattern="row-padding-with-identity",
            rows=self.rows,
            width=current,
            padded_width=chunks * 64,
            identity_index=self.rows * current,
            tail=tail,
        )

    def _rms_normalize(self, squared, attrs, value):
        summed = self.reduce("sum", "ReduceSum", squared)
        mean = self.dense(
            "mean",
            "Muls",
            summed,
            count=self.rows,
            parameters={"scalar": 1 / self.width},
        )
        eps = self.dense(
            "epsilon",
            "Adds",
            mean,
            count=self.rows,
            parameters={"scalar": attrs["epsilon"]},
        )
        inverse = self.dense("inverse", "Rsqrt", eps, count=self.rows)
        normalized = self.dense(
            "normalized", "Mul", value, self.broadcast("rms-broadcast", inverse)
        )
        result = self.dense("weighted", "Mul", normalized, self.load("gamma"))
        return result

    def _pad_reduction_chunk(
        self, name, round_index, extent, op, value, current, chunks
    ):
        padded = self.work.buffer(f"{name}-pad-{round_index}", "float32", extent)
        if self.rows == 1:
            self.work.fill(
                f"{name}-init-{round_index}",
                padded,
                0 if op == "ReduceSum" else "-inf",
            )
            self.work.copy(
                f"{name}-copy-{round_index}",
                value,
                Slice(padded.buffer, 0, current),
            )
        elif self.block_dma:
            self._gather_reduction_padding(
                current, name, round_index, extent, op, value, padded, chunks
            )
        else:
            self.work.external(
                f"{name}-pad-{round_index}",
                "PadReductionChunks",
                "Vector",
                f"op={op},rows={self.rows},width={current},chunk=64",
                "float32",
                "float32",
                extent,
                (value,),
                (padded,),
            )
        return padded

    def _expand_broadcast_blocks(self, name, blocks, expanded, lanes):
        if self.rows == 1 and self.width < 64:
            backend = self.work.buffer(f"{name}-full-blocks", "float32", 64)
            self.work.vector(
                f"{name}-repeat",
                "VBRCB",
                (Slice(blocks.buffer, 0, 8),),
                backend,
                path="UB->UB/8x8",
                parameters={"bitcast": "float32"},
            )
            self.work.copy(name, Slice(backend.buffer, 0, self.width), expanded)
            return expanded
        if self.width >= 64 and self.width % 8 == 0:
            starts = [*range(0, self.width - 63, 64)]
            if self.width % 64:
                starts.append(self.width - 64)
            for row in range(self.rows):
                source = Slice(blocks.buffer, row * 8, 8)
                for start in starts:
                    dest = Slice(expanded.buffer, row * self.width + start, 64)
                    self.work.vector(
                        f"{name}-{row}-{start}",
                        "VBRCB",
                        (source,),
                        dest,
                        path="UB->UB/8x8",
                        parameters={"bitcast": "float32"},
                    )
            return expanded
        self.work.external(
            name,
            "ExpandBroadcastBlocks",
            "Vector",
            f"rows={self.rows},width={self.width},lanes={lanes}",
            "float32",
            "float32",
            self.compute_count,
            (blocks,),
            (expanded,),
        )
        return expanded


def normalize_tile(task, shape, dtype, axis, rows, device, attrs, *, block_dma=False):
    return _NormalizationTile(shape, dtype, axis, rows, device, block_dma).build(
        task, attrs
    )


def _invalid_rms_norm_parameters(task, inputs, shape, dtypes, dtype, attrs):
    if task != "rms_norm":
        return False
    return (
        inputs[1] != [shape[-1]]
        or dtypes[1] != dtype
        or (not isfinite(attrs["epsilon"]))
    )


def normalize_case(task, row, slots, target_rows, device):
    _, name, inputs, dtypes, attrs = row
    shape, dtype = inputs[0], dtypes[0]
    axis = attrs["dim"] % len(shape) if task == "softmax" else len(shape) - 1
    if _invalid_rms_norm_parameters(task, inputs, shape, dtypes, dtype, attrs):
        raise ValueError(f"{name}: invalid RMSNorm inputs")
    width = shape[axis]
    total_rows = prod(shape) // width
    alignment = device.ub_alignment_bytes
    rows = min(total_rows, target_rows)
    while True:
        work = normalize_tile(task, shape, dtype, axis, rows, device, attrs)
        footprint = sum(
            allocation_bytes(buf.elements * DTYPE_BYTES[buf.dtype], alignment)
            for buf in work.buffers.values()
        )
        if footprint * slots <= device.ub_bytes or rows <= 1:
            break
        rows //= 2
    if footprint * slots > device.ub_bytes:
        # The dense row algorithm requires all these temporaries resident.
        # Preserve the candidate and let the validator report the actual peak.
        return CasePlan(name, (work.phase(total_rows, slots),))
    full, tail = divmod(total_rows, rows)
    phases = [work.phase(full, slots)]
    if tail:
        tail_work = normalize_tile(task, shape, dtype, axis, tail, device, attrs)
        phases.append(tail_work.phase(1, slots))
    return CasePlan(name, tuple(phases))


def blocked_rows_case(task, row, device):
    _, name, inputs, dtypes, attrs = row
    shape, dtype = inputs[0], dtypes[0]
    axis = attrs["dim"] % len(shape) if task == "softmax" else len(shape) - 1
    width = shape[axis]
    block = device.dma_alignment_bytes // DTYPE_BYTES[dtype]
    if prod(shape[axis + 1:]) != 1:
        return CasePlan(
            name, (), unsupported_reason="blocked rows require the last axis"
        )
    if task == "rms_norm" and width < block:
        return CasePlan(
            name, (), unsupported_reason="gamma is smaller than a DMA block"
        )
    rows = block // gcd(block, width)
    total_rows = prod(shape) // width
    full, tail = divmod(total_rows, rows)
    if not full:
        return CasePlan(
            name,
            (),
            unsupported_reason="the tensor is smaller than a complete row tile",
        )
    if rows * width * DTYPE_BYTES[dtype] > device.ub_bytes:
        return CasePlan(
            name, (), unsupported_reason="the full-row block tile exceeds UB"
        )
    work = normalize_tile(task, shape, dtype, axis, rows, device, attrs, block_dma=True)
    # A tail is recomputed as a full tile ending at the final logical row.
    # Use one core so the output overlap has a single writer.
    phases = [work.phase(full, 1, 1 if tail else None)]
    if tail:
        tail_base = (total_rows - rows) * width * DTYPE_BYTES[dtype]
        tail_work = TilePlan(device)
        tail_work.buffers = work.buffers
        tail_work.steps = [
            replace(step, gm_offset_bytes=tail_base)
            if step.id in {"load-input", "store-output"}
            else step
            for step in work.steps
        ]
        phases.extend((local_boundary(device), tail_work.phase(1, 1, 1)))
    return CasePlan(name, tuple(phases))


def local_boundary(device):
    work = TilePlan(device)
    work.steps.append(Step("before-tail", Primitive("Sync", path="MTE3->MTE2")))
    return work.phase(1, 1, 1)


def _load_axis_rows(work, dtype, width, lanes, inner):
    total = width * lanes
    element_bytes = DTYPE_BYTES[dtype]
    src = work.buffer("nd-in", dtype, total)
    for index in range(width):
        work.transfer(
            f"load-{index}",
            "GM->UB",
            Slice(src.buffer, index * lanes, lanes),
            offset=index * inner * element_bytes,
            parameters={"gm_alignment": "element", "layout": "axis-major-block"},
        )
    permuted = work.buffer("rows", dtype, total)
    work.gather(
        "to-rows",
        src,
        permuted,
        pattern="transpose",
        source_rows=width,
        source_cols=lanes,
    )
    value = permuted
    if dtype != "float32":
        value = work.vector(
            "cast-input", "Cast", (value,), work.buffer("rows-f32", "float32", total)
        )
    return value


def _store_axis_rows(work, dtype, width, lanes, inner, out):
    total = width * lanes
    element_bytes = DTYPE_BYTES[dtype]
    if dtype != "float32":
        out = work.vector(
            "cast-output", "Cast", (out,), work.buffer("rows-out", dtype, total)
        )
    packed = work.gather(
        "from-rows",
        out,
        work.buffer("nd-out", dtype, total),
        pattern="transpose",
        source_rows=lanes,
        source_cols=width,
    )
    for index in range(width):
        work.transfer(
            f"store-{index}",
            "UB->GM",
            Slice(packed.buffer, index * lanes, lanes),
            offset=index * inner * element_bytes,
            parameters={"gm_alignment": "element", "layout": "axis-major-block"},
        )


class _AxisBlockReduction:
    def __init__(self, work, width, lanes):
        self.work = work
        self.width = width
        self.lanes = lanes

    def reduce(self, name, op, span):
        current = self.width
        index = 0
        while current > 1:
            chunk = min(current, 64)
            chunks = (current + chunk - 1) // chunk
            if current % chunk:
                padded_width = chunk * chunks
                extent = self.lanes * padded_width
                source = self.work.buffer(f"{name}-fill-{index}", "float32", extent)
                padded = self.work.buffer(f"{name}-padded-{index}", "float32", extent)
                self.work.fill(
                    f"{name}-fill-{index}", source, 0 if op == "ReduceSum" else "-inf"
                )
                self.work.copy(
                    f"{name}-copy-{index}", span, Slice(source.buffer, 0, span.elements)
                )
                span = self.work.gather(
                    f"{name}-pad-{index}",
                    source,
                    padded,
                    pattern="row-padding-with-identity",
                    rows=self.lanes,
                    width=current,
                    padded_width=padded_width,
                    identity_index=self.lanes * current,
                )
            result = self.work.buffer(f"{name}-{index}", "float32", self.lanes * chunks)
            key_shape = f"UB->UB/{self.lanes * chunks}x{chunk}"
            span = self.work.vector(
                f"{name}-{index}",
                op,
                (span,),
                result,
                path=key_shape,
                elements=span.elements,
            )
            current, index = chunks, index + 1
        return span

    def broadcast(self, name, span):
        dst = self.work.buffer(name, "float32", self.width * self.lanes)
        return self.work.gather(
            name,
            span,
            dst,
            pattern="repeat-row-scalar",
            rows=self.lanes,
            width=self.width,
        )


def axis_block_tile(shape, dtype, axis, lanes, device):
    width = shape[axis]
    inner = prod(shape[axis + 1:])
    total = width * lanes
    work = TilePlan(device)
    value = _load_axis_rows(work, dtype, width, lanes, inner)

    reduction = _AxisBlockReduction(work, width, lanes)
    maximum = reduction.broadcast(
        "broadcast-max", reduction.reduce("max", "ReduceMax", value)
    )
    shifted = work.vector(
        "center", "Sub", (value, maximum), work.buffer("shifted", "float32", total)
    )
    exp = work.vector("exp", "Exp", (shifted,), work.buffer("exp", "float32", total))
    sums = reduction.broadcast(
        "broadcast-sum", reduction.reduce("sum", "ReduceSum", exp)
    )
    out = work.vector(
        "normalize", "Div", (exp, sums), work.buffer("normalized", "float32", total)
    )
    _store_axis_rows(work, dtype, width, lanes, inner, out)
    work.reuse_buffers()
    return work


def blocked_axis_case(row, device):
    _, name, inputs, dtypes, attrs = row
    shape, dtype = inputs[0], dtypes[0]
    axis = attrs["dim"] % len(shape)
    inner = prod(shape[axis + 1:])
    width = shape[axis]
    block = device.dma_alignment_bytes // DTYPE_BYTES[dtype]
    if inner < block:
        return CasePlan(
            name,
            (),
            unsupported_reason="axis tile has fewer than one contiguous DMA block",
        )
    # At least the compact data and the offsets must fit for one full axis.
    if width * block * (4 + 4) > device.ub_bytes:
        return CasePlan(
            name,
            (),
            unsupported_reason="one full-axis block requires a streamed reduction",
        )
    work = axis_block_tile(shape, dtype, axis, block, device)
    outer = prod(shape[:axis])
    full, tail = divmod(inner, block)
    phases = [work.phase(outer * full, 1, 1 if tail else None)]
    if tail:
        end_base = (inner - block) * DTYPE_BYTES[dtype]
        tail_work = TilePlan(device)
        tail_work.buffers = work.buffers
        tail_work.steps = [
            replace(
                step,
                gm_offset_bytes=step.gm_offset_bytes + end_base,
                parameters={**step.parameters, "overlap": "same-core-recompute"},
            )
            if step.parameters.get("layout") == "axis-major-block"
            else step
            for step in work.steps
        ]
        phases.extend((local_boundary(device), tail_work.phase(outer, 1, 1)))
    return CasePlan(name, tuple(phases))


def _load_sorted_run_pair(
    work, pair_dtype, left_capacity, align_words, right_capacity, size
):
    first = work.buffer(
        "left", pair_dtype, allocation_bytes(left_capacity * 2, align_words)
    )
    second = work.buffer(
        "right", pair_dtype, allocation_bytes(right_capacity * 2, align_words)
    )
    stored = allocation_bytes(size * 2, align_words)
    work.transfer("load-left", "GM->UB", first)
    work.transfer(
        "load-right",
        "GM->UB",
        second,
        offset=first.elements * DTYPE_BYTES[pair_dtype],
    )
    return first, second, stored


class _TopKPlan:
    def __init__(self, row, device):
        _, self.name, inputs, dtypes, attrs = row
        shape, self.dtype = inputs[0], dtypes[0]
        axis, self.k, self.largest = (
            attrs["dim"] % len(shape),
            attrs["k"],
            attrs["largest"],
        )
        self.width = shape[axis]
        if not 0 < self.k <= self.width or not isinstance(self.largest, bool):
            raise ValueError(f"{self.name}: invalid TopK attributes")
        self.inner = prod(shape[axis + 1:])
        self.rows = prod(shape) // self.width
        # These promotions are injective on the complete input dtype.
        self.score_type = {
            "int8": "float16",
            "uint8": "float16",
            "bfloat16": "float32",
        }.get(self.dtype, self.dtype)
        self.hardware_sort = self.score_type in {"float16", "float32"}
        self.layout = (
            f"shape={'x'.join(map(str, shape))},axis={axis},dtype={self.dtype},"
            f"k={self.k},largest={str(self.largest).lower()}"
        )
        self.device = device

    def build(self, slots, core_limit, barrier):
        phase_groups = []
        runs = self._sorted_runs(phase_groups, slots, core_limit)
        pair_dtype = "uint32" if self.hardware_sort else "int64"
        align_words = self.device.dma_alignment_bytes // DTYPE_BYTES[pair_dtype]
        runs = self._merge_runs(
            runs, phase_groups, pair_dtype, align_words, slots, core_limit
        )
        phase_groups.append(
            self._extract_outputs(runs, pair_dtype, align_words, slots, core_limit)
        )
        return self._publish_phases(phase_groups, core_limit, barrier)

    def sort_tile(self, count):
        work = TilePlan(self.device)
        scores = self._read_sort_scores(work, count)
        indices = work.buffer("indices", "uint32", 32)
        work.transfer(
            "load-indices",
            "GM->UB",
            indices,
            parameters={
                "source": "static-index-table",
                "pattern": "axis-iota",
                "axis_width": self.width,
                "block": 32,
                "valid": count,
            },
        )
        if self.hardware_sort:
            pairs = work.vector(
                "sort32",
                "VBITSORT",
                (scores, indices),
                work.buffer("pairs", "uint32", 64),
                path="UB->UB/pair32-v1",
                elements=32,
                parameters={"valid_scores": count, "descending": True},
            )
        else:
            pairs = work.buffer("pairs", "int64", 64)
            work.external(
                "sort32",
                "TopKSortInt",
                "Vector",
                f"{self.layout},valid={count}",
                self.dtype,
                "int64",
                32,
                (scores, indices),
                (pairs,),
            )
        work.transfer("store-run", "UB->GM", pairs)
        return work

    def _sorted_runs(self, phase_groups, slots, core_limit):
        full, tail = divmod(self.width, 32)
        runs = [(32, 32)] * full + ([(tail, 32)] if tail else [])
        if full:
            phase_groups.append(
                self.sort_tile(32).phase(self.rows * full, slots, core_limit)
            )
        if tail:
            phase_groups.append(
                self.sort_tile(tail).phase(self.rows, slots, core_limit)
            )
        return runs

    def _merge_runs(
        self, runs, phase_groups, pair_dtype, align_words, slots, core_limit
    ):
        while len(runs) > 1:
            pairs = list(zip(runs[::2], runs[1::2]))
            next_runs = []
            for (left, right), pair_count in Counter(pairs).items():
                self._merge_sorted_runs(
                    left,
                    right,
                    pair_dtype,
                    align_words,
                    phase_groups,
                    pair_count,
                    slots,
                    core_limit,
                )
            next_runs.extend(
                (min(left[0] + right[0], self.k), min(left[0] + right[0], self.k))
                for left, right in pairs
            )
            if len(runs) % 2:
                valid, capacity = runs[-1]
                carry = TilePlan(self.device)
                run = carry.buffer(
                    "run", pair_dtype, allocation_bytes(capacity * 2, align_words)
                )
                carry.transfer("load-carry", "GM->UB", run)
                carry.transfer("store-carry", "UB->GM", run)
                phase_groups.append(carry.phase(self.rows, slots, core_limit))
                next_runs.append((valid, capacity))
            runs = next_runs
        return runs

    def _extract_outputs(self, runs, pair_dtype, align_words, slots, core_limit):
        extract = TilePlan(self.device)
        size = allocation_bytes(runs[0][1] * 2, align_words)
        packed = extract.buffer("packed", pair_dtype, size)
        extract.transfer("load-final", "GM->UB", packed)
        if self.hardware_sort:
            index32 = self._extract_pair_lanes(packed, extract)
            values = self._convert_selected_scores(extract)
            indices = self._expand_selected_indices(extract, index32)
        else:
            values = extract.buffer("values", self.dtype, self.k)
            indices = extract.buffer("indices", "int64", self.k)
            extract.external(
                "extract",
                "TopKExtractPairs",
                "Vector",
                f"{self.layout},record={pair_dtype}",
                pair_dtype,
                self.dtype,
                self.k,
                (packed,),
                (values, indices),
            )
        for output_name, operand in (("values", values), ("indices", indices)):
            kind = extract.buffers[operand.buffer].dtype
            if (
                self.inner == 1
                and self.k * DTYPE_BYTES[kind] % self.device.dma_alignment_bytes == 0
            ):
                extract.transfer(f"store-{output_name}", "UB->GM", operand)
            else:
                extract.external(
                    f"store-{output_name}",
                    "StoreTopKOutput",
                    "MTE3",
                    f"{self.layout},operand={output_name}",
                    kind,
                    kind,
                    self.k,
                    (operand,),
                )
        return extract.phase(self.rows, slots, core_limit)

    def _publish_phases(self, phase_groups, core_limit, barrier):
        phases = [phase_groups[0]]
        for phase in phase_groups[1:]:
            boundary = TilePlan(self.device)
            if core_limit == 1:
                boundary.steps.append(
                    Step("publish-runs", Primitive("Sync", path="MTE3->MTE2"))
                )
            else:
                op, path = (
                    ("SyncAll", "aiv/sync-all-mode0")
                    if barrier == "hardware"
                    else ("Rendezvous", "aiv/mte3-to-mte2-v1")
                )
                boundary.steps.append(
                    Step("publish-runs", Primitive(op, path=path, elements=core_limit))
                )
            phases.extend((boundary.phase(1, 1), phase))
        return CasePlan(self.name, tuple(phases))

    def _extract_pair_lanes(self, packed, extract):
        source = Slice(packed.buffer, 0, 2 * self.k)
        score_bits = "uint16" if self.score_type == "float16" else "uint32"
        score_lanes = 4 if self.score_type == "float16" else 2
        extract.vector(
            "extract-scores",
            "VREDUCE",
            (source,),
            extract.buffer("scores", self.score_type, self.k),
            path=f"UB->UB/pairs-score{16 if score_bits == 'uint16' else 32}/{self.k}",
            elements=score_lanes * self.k,
            dtype=score_bits,
            out_dtype=score_bits,
            parameters={"bitcast": "packed-pairs", "mask": "low-score"},
        )
        index32 = extract.vector(
            "extract-indices",
            "VREDUCE",
            (source,),
            extract.buffer("index32", "uint32", self.k),
            path=f"UB->UB/pairs-index32/{self.k}",
            elements=2 * self.k,
            parameters={"mask": "odd"},
        )
        return index32

    def _convert_selected_scores(self, extract):
        values = Slice("scores", 0, self.k)
        if not self.largest:
            values = extract.vector(
                "restore-score-sign",
                "Muls",
                (values,),
                extract.buffer("positive", self.score_type, self.k),
                parameters={"scalar": -1},
            )
        if self.score_type != self.dtype:
            values = extract.vector(
                "restore-dtype",
                "Cast",
                (values,),
                extract.buffer("values", self.dtype, self.k),
            )
        return values

    def _expand_selected_indices(self, extract, index32):
        indices = extract.buffer("indices", "int64", self.k)
        if self.width - 1 <= 2**24:
            exact_fp32 = extract.vector(
                "index-to-fp32",
                "Cast",
                (index32,),
                extract.buffer("index-fp32", "float32", self.k),
                dtype="int32",
                parameters={"bitcast": "int32", "max_index": self.width - 1},
            )
            extract.vector(
                "index-to-int64",
                "Cast",
                (exact_fp32,),
                indices,
                parameters={"rounding": "trunc"},
            )
        else:
            extract.external(
                "widen-index",
                "WidenTopKIndex",
                "Vector",
                f"count={self.k},unsigned-to-int64",
                "uint32",
                "int64",
                self.k,
                (index32,),
                (indices,),
            )
        return indices

    def _read_sort_scores(self, work, count):
        scores = work.buffer("scores", self.dtype, 32)
        if (
            count == 32
            and self.inner == 1
            and self.width * DTYPE_BYTES[self.dtype] % self.device.dma_alignment_bytes
            == 0
        ):
            work.transfer("load", "GM->UB", scores)
        else:
            work.external(
                "load",
                "GatherTopKBlock",
                "MTE2",
                f"{self.layout},valid={count}",
                self.dtype,
                self.dtype,
                count,
                writes=(scores,),
            )
        if self.score_type != self.dtype:
            scores = work.vector(
                "promote",
                "Cast",
                (scores,),
                work.buffer("promoted", self.score_type, 32),
            )
        if self.hardware_sort and not self.largest:
            neg = work.vector(
                "reverse-order",
                "Muls",
                (scores,),
                work.buffer("negative", self.score_type, 32),
                parameters={"scalar": -1},
            )
            scores = neg
        return scores

    def _merge_sorted_runs(
        self,
        left,
        right,
        pair_dtype,
        align_words,
        phase_groups,
        pair_count,
        slots,
        core_limit,
    ):
        left_valid, left_capacity = left
        right_valid, right_capacity = right
        size = min(left_valid + right_valid, self.k)
        work = TilePlan(self.device)
        first, second, stored = _load_sorted_run_pair(
            work, pair_dtype, left_capacity, align_words, right_capacity, size
        )
        combined = left_valid + right_valid
        if (
            self.hardware_sort
            and max(left_valid, right_valid) < 4096
            and stored <= combined * 2
        ):
            merged = work.buffer("merged", pair_dtype, combined * 2)
            work.vector(
                "merge",
                "VMRGSORT",
                (
                    Slice(first.buffer, 0, 2 * left_valid),
                    Slice(second.buffer, 0, 2 * right_valid),
                ),
                merged,
                path=f"UB->UB/pairmerge2/{left_valid}x{right_valid}",
                elements=combined,
                dtype=self.score_type,
                parameters={"truncate_to": size},
            )
        else:
            merged = work.buffer("merged", pair_dtype, stored)
            work.external(
                "merge",
                "TopKMergePairs",
                "Vector",
                f"{self.layout},left={left_valid},right={right_valid},record={pair_dtype}",
                pair_dtype,
                pair_dtype,
                size,
                (first, second),
                (merged,),
            )
        work.transfer("store-merged", "UB->GM", Slice(merged.buffer, 0, stored))
        phase_groups.append(work.phase(self.rows * pair_count, slots, core_limit))


def topk_case(row, slots, device, core_limit, barrier="hardware"):
    return _TopKPlan(row, device).build(slots, core_limit, barrier)


def workload_plans(task, rows, device):
    if task == "top_k":
        candidates = [(1, "local")]
        if device.vector_cores > 1:
            candidates.extend(
                (device.vector_cores, mode) for mode in ("hardware", "sim-rendezvous")
            )
        return tuple(
            OperatorPlan(
                f"top-k/sort32/{cores}-core/{slots}-slot/{barrier}",
                tuple(topk_case(row, slots, device, cores, barrier) for row in rows),
            )
            for cores, barrier in candidates
            for slots in (1, 2)
        )
    dense = tuple(
        OperatorPlan(
            f"{task}/{rows_per_tile}-row/{slots}-slot",
            tuple(
                normalize_case(task, row, slots, rows_per_tile, device) for row in rows
            ),
        )
        for rows_per_tile in (1, 8)
        for slots in (1, 2)
    )
    blocked = OperatorPlan(
        f"{task}/block-dma",
        tuple(
            blocked_axis_case(row, device)
            if task == "softmax"
            and prod(row[2][0][row[4]["dim"] % len(row[2][0]) + 1:]) != 1
            else blocked_rows_case(task, row, device)
            for row in rows
        ),
    )
    return (*dense, blocked)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--task", choices=("rms_norm", "softmax", "top_k"), required=True
    )
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument(
        "--profile",
        type=Path,
        required=True,
        help="validated profile supplies exact device limits",
    )
    options = parser.parse_args()
    rows = read_cases(options.cases)
    if not rows or {row[0].casefold() for row in rows} != {
        options.task.replace("_", "")
    }:
        parser.error("--task differs from the operator in cases.csv")
    plans = workload_plans(options.task, rows, Profile.load(options.profile).device)
    write_json_line(
        {
            "schema": "device-execution-plan-v1",
            "case_ids": [row[1] for row in rows],
            "variants": [asdict(plan) for plan in plans],
        },
        sys.stdout,
        indent=2,
        allow_nan=False,
    )


if __name__ == "__main__":
    main()
