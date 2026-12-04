# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Row-partitioned dense FP16 GEMM with FP32 accumulation and row-major output."""

from bisect import bisect_left
from dataclasses import dataclass, replace
from itertools import product
import json
from math import isfinite, prod
from pathlib import Path
import re


def _panel_buffer_specs(buffer_shapes, slots):
    for slot in range(slots):
        for label, dtype, space, shape in buffer_shapes:
            if slot and space == "L0C":
                continue
            yield (
                label if slot == 0 else label + "_pong",
                dtype,
                prod(shape),
                space,
                shape,
            )


def _has_supported_panel_dimensions(spec):
    if any(
        (
            type(x) is not int or x <= 0
            for x in (spec.m, spec.k, spec.n, spec.panel_k, spec.blocks)
        )
    ):
        return False
    if spec.m % (16 * spec.blocks) or spec.n % 16:
        return False
    return not (spec.panel_k % 16 or spec.k % spec.panel_k)


def _allocate_panel_buffers(rows, width, cols, slots):
    from .plan import Buffer, Slice

    buffer_shapes = (
        ("a1", "float16", "L1", (rows, width)),
        ("b1", "float16", "L1", (width, cols)),
        ("a0", "float16", "L0A", (rows, width)),
        ("b0", "float16", "L0B", (width, cols)),
        ("c0", "float32", "L0C", (rows, cols)),
    )
    buffers = tuple(Buffer(*spec) for spec in _panel_buffer_specs(buffer_shapes, slots))
    slices = {buf.name: Slice(buf.name, 0, buf.elements) for buf in buffers}
    return buffers, slices


def _panel_operands(slices, panel, slots):
    suffix = "_pong" if panel % slots else ""
    return tuple(slices[label + suffix] for label in ("a1", "b1", "a0", "b0"))


def _panel_transfer(op, dtype, layout, shape, alignment):
    from .profile import Primitive

    path = f"{op}/{layout}/{shape[0]}x{shape[1]}"
    return Primitive(op, dtype, dtype, path, alignment, prod(shape))


@dataclass(frozen=True)
class DenseMatmul:
    m: int
    k: int
    n: int
    panel_k: int
    blocks: int
    buffers: int = 1

    def __post_init__(self):
        if type(self.buffers) is not int or self.buffers not in (1, 2):
            raise ValueError("dense matmul requires one or two panel buffers")
        if not _has_supported_panel_dimensions(self):
            raise ValueError(
                "dense FP16 matmul needs equal 16-aligned rows per block and complete K panels"
            )

    def plan(self, name, weight=1.0):
        from .plan import CasePlan, Phase, Step, WorkGroup
        from .profile import Primitive

        rows, width, cols = self.m // self.blocks, self.panel_k, self.n
        panels = self.k // width
        slots = min(self.buffers, panels)
        buffers, slices = _allocate_panel_buffers(rows, width, cols, slots)
        c0 = slices["c0"]

        loads = (
            _panel_transfer("GM->L1", "float16", "ND->NZ", (rows, width), 32),
            _panel_transfer("GM->L1", "float16", "ND->NZ", (width, cols), 32),
        )
        moves = (
            _panel_transfer("L1->L0A", "float16", "NZ", (rows, width), 512),
            _panel_transfer("L1->L0B", "float16", "NZ", (width, cols), 512),
        )
        store = _panel_transfer("L0C->GM", "float32", "NZ->ND", (rows, cols), 64)
        steps = []
        for panel in range(panels):
            operands = _panel_operands(slices, panel, slots)
            steps.extend(self._panel_data_moves(panel, slots, operands, loads, moves))
            _, _, a0, b0 = operands
            mode = "accumulate" if panel else "init"
            instruction = Primitive(
                "MMAD",
                "float16",
                "float32",
                f"L0A+L0B->L0C/NZ/{rows}x{width}x{cols}/{mode}",
                512,
                rows * width * cols,
            )
            inputs = (a0, b0, c0) if panel else (a0, b0)
            steps.append(Step(f"mmad-{panel}", instruction, inputs, (c0,)))
        steps.append(Step("store", store, (c0,)))
        group = WorkGroup(buffers, tuple(steps), cores=self.blocks)
        return CasePlan(
            name, (Phase((group,), "Cube", self.blocks),), weight, dense_matmul=self
        )

    def phase(self):
        """A standalone GEMM launch embedded in a larger operator plan."""
        return replace(self.plan("gemm").phases[0], dense_matmul=self)

    def _panel_data_moves(self, panel, slots, operands, transfers, moves):
        from .plan import Step

        a1, b1, a0, b0 = operands
        load_a, load_b = transfers
        move_a, move_b = moves
        width, cols = self.panel_k, self.n
        # With two slots the local read/write hazards order reuse of panel p-2.
        # The single-slot kernel issues a full barrier after every MMAD.
        prior = (f"mmad-{panel - 1}",) if slots == 1 and panel else ()
        if slots == 2 and panel >= slots:
            # One MTE1 release flag covers both operands in this L1 slot.
            prior = (f"move-b-{panel - slots}",)
        loads = f"load-a-{panel}", f"load-b-{panel}"
        return (
            Step(
                loads[0],
                load_a,
                writes=(a1,),
                after=prior,
                gm_offset_bytes=2 * panel * width,
                parameters={"src_d_value": self.k},
            ),
            Step(
                loads[1],
                load_b,
                writes=(b1,),
                after=prior,
                gm_offset_bytes=2 * panel * width * cols,
                parameters={"src_d_value": cols},
            ),
            Step(f"move-a-{panel}", move_a, (a1,), (a0,), after=loads),
            Step(f"move-b-{panel}", move_b, (b1,), (b0,), after=loads),
        )


class PanelTransfers:
    """Combined MTE2 service of strided A and shared B, in device nanoseconds."""

    axes = ("blocks", "m", "panel_k", "n", "panels")

    def __init__(self, document):
        grid = document["axes"]
        if set(grid) != set(self.axes):
            raise ValueError("invalid GEMM panel calibration axes")
        self.grid = tuple(tuple(grid[name]) for name in self.axes)
        if any(
            not axis
            or any(type(v) is not int or v <= 0 for v in axis)
            or tuple(sorted(set(axis))) != axis
            for axis in self.grid
        ):
            raise ValueError("invalid GEMM panel calibration grid")
        times = document["ns_per_pair"]
        if len(times) != prod(map(len, self.grid)) or any(
            type(t) not in (float, int) or not isfinite(t) or t <= 0 for t in times
        ):
            raise ValueError("invalid GEMM panel transfer time")
        self.times = dict(zip(product(*self.grid), times))

    def total_ns(self, spec):
        panels = spec.k // spec.panel_k
        if spec.blocks not in self.grid[0]:
            return None
        corners = []
        for value, axis in zip(
            (spec.blocks, spec.m, spec.panel_k, spec.n, panels), self.grid
        ):
            if not axis[0] <= value <= axis[-1]:
                return None
            i = bisect_left(axis, value)
            if axis[i] == value:
                corners.append(((value, 1.0),))
            else:
                lo, hi = axis[i - 1], axis[i]
                fraction = (value - lo) / (hi - lo)
                corners.append(((lo, 1 - fraction), (hi, fraction)))
        total = 0.0
        for point in product(*corners):
            coords, weights = zip(*point)
            total += prod(weights) * coords[-1] * self.times[coords]
        return total


def _uses_unverified_measurements(model, result):
    for use in result.costs:
        if use.primitive.op == "TaskStart":
            continue
        for record in use.cost.records:
            yield (
                record.modeled_soc != model.modeled_soc
                or record.original_cycles is None
            )


def _has_platform_identity(model):
    if not isinstance(model.soc, str) or not model.soc:
        return False
    return isinstance(model.platform_sha256, str) and bool(
        re.fullmatch("[0-9a-f]{64}", model.platform_sha256)
    )


def _has_valid_calibration(model):
    if (
        type(model.factor) not in (int, float)
        or not isfinite(model.factor)
        or model.factor <= 0
    ):
        return False
    if not model.blocks or any((type(b) is not int or b <= 0 for b in model.blocks)):
        return False
    return isinstance(model.modeled_soc, str) and bool(model.modeled_soc)


class DenseMatmulModel:
    bundled = Path(__file__).with_name("calibrations") / "dense-matmul-910b4.json"

    def __init__(self, document):
        if (
            document["schema"] != "crc-dense-fp16-gemm-scale-v1"
            or document["unit"] != "ns"
        ):
            raise ValueError("invalid dense matmul calibration schema or unit")
        self.soc = document["soc"]
        self.platform_sha256 = document["platform_sha256"]
        if not _has_platform_identity(self):
            raise ValueError("invalid dense matmul calibration identity")
        self.factor = document["factor"]
        self.panels = (
            PanelTransfers(document["panel_transfers"])
            if "panel_transfers" in document
            else None
        )
        self.blocks = tuple(document["blocks"])
        self.modeled_soc = document["modeled_soc"]
        if not _has_valid_calibration(self):
            raise ValueError("invalid dense matmul analytic correction")

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def default(cls, profile):
        if profile.device.soc == "Ascend910B4" and cls.bundled.is_file():
            model = cls.load(cls.bundled)
            if model.matches(profile.device):
                return model
        return None

    def matches(self, device):
        return device.soc == self.soc and device.provenance.endswith(
            "sha256:" + self.platform_sha256
        )

    def apply(self, profile, spec, result):
        if not self.matches(profile.device) or result.timing_scope != "task_duration":
            return result
        if spec.blocks not in self.blocks:
            return result
        if (
            result.status != "estimated"
            or result.time_ns is None
            or result.timing_source != "analytic"
        ):
            return result
        if any(_uses_unverified_measurements(self, result)):
            return result
        lower = max(
            result.physical_lower_bound_ns or 0,
            result.phase_resources[0]["gm_bandwidth_ns"] or 0,
        )
        transfer_ns = self.panels.total_ns(spec) if self.panels is not None else None
        if transfer_ns is not None:
            return self._estimate_panel_service(
                spec, result, profile, transfer_ns, lower
            )
        ns = max(result.time_ns * self.factor, (result.startup_ns or 0) + lower)
        return replace(
            result,
            time_ns=ns,
            device_time_ns=ns,
            analytic_time_ns=result.time_ns,
            overlap_range_ns=None,
            timing_source="dense_matmul_analytic_task",
        )

    def _estimate_panel_service(self, spec, result, profile, transfer_ns, lower):
        from .evaluate import schedule_runs
        from .plan import lower_group

        group = spec.plan(result.name).phases[0].groups[0]
        tile = lower_group(
            group, profile.device, "Cube", pipelined_series=profile.pipelined_series
        )
        # The two MTE2 commands share a pipe. Both L0 moves wait for the pair.
        # Preserve their relative share even when A and B have the same key.
        costs = self._panel_costs(spec, result, transfer_ns)
        schedule = schedule_runs(((tile, 1),), group.slots, costs)
        execution = max(schedule.time_ns, lower)
        ns = (result.startup_ns or 0) + execution
        resources = {
            **result.phase_resources[0],
            "panel_transfer_ns": transfer_ns,
            "calibrated_scheduled_ns": schedule.time_ns,
        }
        return replace(
            result,
            time_ns=ns,
            device_time_ns=ns,
            analytic_time_ns=result.time_ns,
            execution_ns=execution,
            phase_resources=(resources,),
            overlap_range_ns=None,
            timing_source="dense_matmul_panel_service",
        )

    def _panel_costs(self, spec, result, transfer_ns):
        load_work = sum(
            u.cost.ns * u.count / spec.blocks
            for u in result.costs
            if u.primitive.op == "GM->L1"
        )
        costs = {}
        for use in result.costs:
            key, cost = use.primitive, use.cost
            if key.op == "TaskStart":
                continue
            if key.op == "GM->L1":
                duration = (
                    cost.ns * transfer_ns / load_work
                    if load_work
                    else transfer_ns / (2 * (spec.k // spec.panel_k))
                )
                costs[key] = replace(cost, ns=duration, issue_interval_ns=None)
            else:
                interval = cost.issue_interval_ns
                costs[key] = replace(
                    cost,
                    ns=cost.ns * self.factor,
                    issue_interval_ns=None
                    if interval is None
                    else interval * self.factor,
                )
        return costs
