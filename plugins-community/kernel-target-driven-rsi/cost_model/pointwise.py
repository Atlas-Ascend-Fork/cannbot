# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Task timings for dense Vector kernels, measured independently of the operator."""

import json
import re
from bisect import bisect_left
from dataclasses import replace
from math import gcd, isfinite
from pathlib import Path

from .graph import DTYPE_BYTES
from .operations import ELEMENTWISE


def _has_platform_curves(model, document):
    if not isinstance(model.soc, str) or not model.soc:
        return False
    if not isinstance(model.platform_sha256, str) or not re.fullmatch(
        "[0-9a-f]{64}", model.platform_sha256
    ):
        return False
    if type(model.alignment) is not int or model.alignment < 1:
        return False
    return document["curves"]


def _is_new_curve(model, dtype, inputs, key):
    if dtype not in DTYPE_BYTES:
        return False
    if type(inputs) is not int or inputs not in (1, 2):
        return False
    return key not in model.curves


def _is_supported_cast_pair(pair, read, write, allowed):
    if (
        not isinstance(pair, list)
        or len(pair) != 2
        or (not all((isinstance(t, str) for t in pair)))
    ):
        return False
    if DTYPE_BYTES.get(pair[0]) != read or DTYPE_BYTES.get(pair[1]) != write:
        return False
    return not (pair[0] == pair[1] or tuple(pair) in allowed)


def _is_new_cast_chain(path, blocks, curves):
    if (
        not isinstance(path, list)
        or len(path) != 3
        or (not all((isinstance(t, str) and t in DTYPE_BYTES for t in path)))
    ):
        return False
    return not (len(set(path)) != 3 or (tuple(path), blocks) in curves)


def _invalid_stage_count(count, counts):
    if type(count) is not int or count < 2:
        return True
    return bool(counts and count <= counts[-1])


def _is_valid_timing_sample(extent, last, blocks, ns):
    if type(extent) is not int or extent <= last or extent % blocks:
        return False
    return type(ns) in (int, float) and bool(isfinite(ns)) and (not ns <= 0)


def _is_new_stage_surface(dtype, stages, key, surfaces):
    if dtype not in ("float16", "float32"):
        return False
    if type(stages) is not int or not 2 <= stages <= 8:
        return False
    return key not in surfaces


def _can_apply_pointwise_model(model, profile, case):
    if (
        not model.matches(profile.device)
        or case.status != "estimated"
        or case.timing_scope != "task_duration"
    ):
        return False
    return not (
        case.startup_ns is None
        or len(case.phase_resources) != 1
        or case.tail_start_element is not None
    )


def _is_regular_vector_phase(phase, groups, blocks):
    if phase["core_type"] != "Vector" or phase.get("irregular_gm_access"):
        return False
    return not (len(groups) != 1 or groups[0]["cores"] != blocks)


def _matches_vector_tile(model, u, count, tiles, p, dtype, k):
    if u.count != count * tiles:
        return False
    if p.dtype != dtype or p.out_dtype != dtype or p.elements != k.elements:
        return False
    if p.dma_blocks or p.cache_regime:
        return False
    return not (
        p.alignment_bytes != model.alignment
        or p.elements * DTYPE_BYTES[p.dtype] % model.alignment
    )


def _pointwise_prediction(case, phase, task_time, source):
    floor = max(phase["gm_bandwidth_ns"] or 0, case.physical_lower_bound_ns or 0)
    prediction = max(task_time, case.startup_ns + floor)
    return replace(
        case,
        time_ns=prediction,
        device_time_ns=prediction,
        analytic_time_ns=case.analytic_time_ns
        if case.analytic_time_ns is not None
        else case.time_ns,
        timing_source=source,
        overlap_range_ns=None,
    )


def _partition_stride_anchors(key, planes, period, groups, counts):
    path, blocks = key
    width = min(DTYPE_BYTES[path[0]], DTYPE_BYTES[path[-1]])
    indices = {}
    for i, wave in enumerate(planes[0][0]):
        stride = gcd(wave // blocks * width, period)
        indices.setdefault(stride, []).append(i)
    for stride, positions in indices.items():
        if len(positions) >= 2:
            subset = [
                (
                    tuple(waves[i] for i in positions),
                    tuple(times[i] for i in positions),
                )
                for waves, times in planes
            ]
            groups.setdefault(stride, {})[key] = counts, subset


class PointwiseModel:
    schema = "crc-pointwise-task-v1"
    bundled = Path(__file__).with_name("calibrations") / "pointwise-910b4.json"

    def __init__(self, document):
        if document["schema"] != self.schema or document["unit"] != "ns":
            raise ValueError("unsupported pointwise timing schema or unit")
        self.soc = document["soc"]
        self.platform_sha256 = document["platform_sha256"]
        self.alignment = document["alignment_bytes"]
        if not _has_platform_curves(self, document):
            raise ValueError("invalid pointwise calibration identity")
        self.curves = {}
        self.unary_fusion = document.get("unary_fusion", False)
        if not isinstance(self.unary_fusion, bool):
            raise ValueError("unary_fusion must be a boolean")
        self.unary_multitile, self.unary_depths = self._unary_surfaces(
            document.get("unary_multitile", ())
        )
        self._load_unary_stride_grid(document)
        for row in document["curves"]:
            dtype, inputs, blocks = row["dtype"], row["inputs"], row["blocks"]
            key = dtype, inputs, blocks
            if not _is_new_curve(self, dtype, inputs, key):
                raise ValueError("invalid pointwise timing curve")
            self.curves[key] = self._points(row["points"], blocks)
        self._load_cast_curves(document)
        self.cast_chain_curves = self._chain_curves(
            document.get("cast_chain_curves", ()), self._points
        )
        self.cast_chain_multitile = self._chain_curves(
            document.get("cast_chain_multitile", ()), self._planes, samples="planes"
        )
        self._load_cast_task_grid(document)

    @staticmethod
    def _chain_curves(rows, parse, samples="points"):
        curves = {}
        for row in rows:
            blocks = row["blocks"]
            curve = parse(row[samples], blocks)
            paths = row["dtype_paths"]
            if not isinstance(paths, list) or not paths:
                raise ValueError("Cast chain curve requires dtype_paths")
            for path in paths:
                if not _is_new_cast_chain(path, blocks, curves):
                    raise ValueError("invalid or duplicate Cast chain dtype path")
                curves[tuple(path), blocks] = curve
        return curves

    @staticmethod
    def _points(points, blocks):
        if type(blocks) is not int or blocks < 1 or len(points) < 2:
            raise ValueError("invalid pointwise timing curve")
        last = 0
        for extent, ns in points:
            if not _is_valid_timing_sample(extent, last, blocks, ns):
                raise ValueError("invalid pointwise timing sample")
            last = extent
        return tuple(zip(*points))

    @staticmethod
    def _interpolate(sizes, times, extent):
        if not sizes[0] <= extent <= sizes[-1]:
            return None
        i = bisect_left(sizes, extent)
        if sizes[i] == extent:
            return times[i]
        fraction = (extent - sizes[i - 1]) / (sizes[i] - sizes[i - 1])
        return times[i - 1] + fraction * (times[i] - times[i - 1])

    @staticmethod
    def _bracket_span(grid, wave):
        sizes = grid[1][0][0]
        i = bisect_left(sizes, wave)
        return 0 if sizes[i] == wave else sizes[i] - sizes[i - 1]

    @classmethod
    def load(cls, path):
        return cls(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def default(cls, profile):
        if profile.device.soc == "Ascend910B4" and profile.has_task_start:
            calibration = cls.load(cls.bundled)
            if calibration.matches(profile.device):
                return calibration
        return None

    @classmethod
    def _planes(cls, planes, blocks):
        if len(planes) < 2:
            raise ValueError("multi-tile Cast requires at least two repetition counts")
        counts, curves = [], []
        for row in planes:
            count = row["tiles_per_core"]
            if _invalid_stage_count(count, counts):
                raise ValueError("invalid multi-tile Cast repetition count")
            curve = cls._points(row["points"], blocks)
            if curves and curve[0] != curves[0][0]:
                raise ValueError("multi-tile Cast curves must share a wave extent grid")
            counts.append(count)
            curves.append(curve)
        return counts, curves

    @classmethod
    def _unary_surfaces(cls, rows):
        surfaces, depths = {}, {}
        for row in rows:
            dtype, stages, blocks = row["dtype"], row["stages"], row["blocks"]
            key = (dtype, stages), blocks
            if not _is_new_stage_surface(dtype, stages, key, surfaces):
                raise ValueError("invalid or duplicate multi-tile unary fusion surface")
            surfaces[key] = cls._planes(row["planes"], blocks)
            depths.setdefault((dtype, blocks), []).append(stages)
        for values in depths.values():
            values.sort()
        return surfaces, depths

    def matches(self, device):
        return device.soc == self.soc and device.provenance.endswith(
            "sha256:" + self.platform_sha256
        )

    def apply(self, profile, case):
        if not _can_apply_pointwise_model(self, profile, case):
            return case
        phase = case.phase_resources[0]
        blocks = phase["active_cores"]
        groups = phase["groups"]
        if not _is_regular_vector_phase(phase, groups, blocks):
            return case
        chain = phase.get("cast_chain")
        repetitions = groups[0]["tiles_per_core"]
        stages = self._unary_stages(repetitions, phase)
        if repetitions > 1 and not (chain or stages):
            return case
        tiles = blocks * repetitions
        workload = self._vector_workload(case, blocks, tiles, chain, stages)
        if workload is None:
            return case
        vectors, actions, k = workload
        curve_spec = self._vector_curve(chain, stages, k, blocks)
        if curve_spec is None:
            return case
        curve, src, dst, inputs, source = curve_spec
        if not self._matches_transfers(
            case, tiles, repetitions, blocks, actions, inputs, src, dst, k
        ):
            return case
        wave = k.elements * blocks
        vector_time = sum(u.cost.ns * (u.count // blocks) for u in vectors)
        if repetitions > 1:
            if stages:
                predicted = self._unary_multitile_prediction(
                    k, src, stages, blocks, repetitions, wave, vector_time
                )
            else:
                predicted = self._cast_multitile_prediction(
                    k, src, dst, chain, blocks, repetitions, wave, vector_time
                )
            if predicted is None:
                return case
            task_time, source = predicted
        else:
            overhead = self._interpolate(*curve, wave) if curve is not None else None
            if overhead is None:
                return case
            task_time = overhead + vector_time
        return _pointwise_prediction(case, phase, task_time, source)

    def _vector_workload(self, case, blocks, tiles, chain, stages):
        vectors = [u for u in case.costs if u.primitive.op in ELEMENTWISE]
        if stages:
            if sum(u.count for u in vectors) != tiles * stages:
                return None
        elif len(vectors) != (2 if chain else 1) or any(
            u.count != tiles for u in vectors
        ):
            return None
        actions = {
            u.primitive.op: u
            for u in case.costs
            if u.primitive.op not in ELEMENTWISE and u.primitive.op != "Sync"
        }
        if (
            actions.keys() != {"TaskStart", "GM->UB", "UB->GM"}
            or sum(u.primitive.op != "Sync" for u in case.costs) != len(vectors) + 3
        ):
            return None
        start = actions["TaskStart"]
        k = vectors[0].primitive
        if (
            start.count != 1
            or start.primitive.elements != blocks
            or any(
                u.cost.ns is None
                or u.primitive.elements != k.elements
                or u.primitive.alignment_bytes != self.alignment
                for u in vectors
            )
        ):
            return None
        return vectors, actions, k

    def _refine_cast_grid(self, period):
        """Partition existing measured anchors, preserving the original repetition planes."""
        groups = {}
        for surfaces in self.cast_chain_tasks.values():
            for key, (counts, planes) in surfaces.items():
                _partition_stride_anchors(key, planes, period, groups, counts)
        return groups

    def _multitile_time(self, grids, path, blocks, repetitions, wave):
        grid = grids.get((tuple(path), blocks))
        if grid is None:
            return None
        counts, curves = grid
        wave_sizes, _ = curves[0]
        if not (
            counts[0] <= repetitions <= counts[-1]
            and wave_sizes[0] <= wave <= wave_sizes[-1]
        ):
            return None
        i = bisect_left(counts, repetitions)
        upper = self._interpolate(*curves[i], wave)
        if counts[i] == repetitions:
            return upper
        lower = self._interpolate(*curves[i - 1], wave)
        return self._interpolate(counts[i - 1: i + 1], (lower, upper), repetitions)

    def _unary_loop_overhead(
        self, surfaces, depth_index, dtype, stages, blocks, repetitions, wave
    ):
        depths = depth_index.get((dtype, blocks))
        if not depths or not depths[0] <= stages <= depths[-1]:
            return None
        i = bisect_left(depths, stages)
        upper = self._multitile_time(
            surfaces, (dtype, depths[i]), blocks, repetitions, wave
        )
        if upper is None or stages == depths[i]:
            return upper
        lower = self._multitile_time(
            surfaces, (dtype, depths[i - 1]), blocks, repetitions, wave
        )
        if lower is None:
            return None
        return self._interpolate(depths[i - 1: i + 1], (lower, upper), stages)

    def _load_unary_stride_grid(self, document):
        self.unary_by_stride = {}
        if "unary_stride_grid" not in document:
            return
        grid = document["unary_stride_grid"]
        period = grid["period_bytes"]
        if type(period) is not int or period < self.alignment or period & (period - 1):
            raise ValueError("invalid unary stride period")
        self.unary_stride_period = period
        by_remainder = {}
        for row in grid["curves"]:
            remainder = row["remainder_bytes"]
            if type(remainder) is not int or not 0 <= remainder < period:
                raise ValueError("invalid unary tile stride remainder")
            by_remainder.setdefault(remainder, []).append(row)
        for remainder, rows in by_remainder.items():
            self._load_unary_remainder(rows, period, remainder)

    def _load_cast_curves(self, document):
        self.cast_curves = {}
        self.cast_dtype_pairs = {}
        for row in document.get("cast_curves", ()):
            read, write, blocks = row["input_bytes"], row["output_bytes"], row["blocks"]
            key = read, write, blocks
            if (
                any(
                    type(width) is not int or width not in DTYPE_BYTES.values()
                    for width in (read, write)
                )
                or key in self.cast_curves
            ):
                raise ValueError("invalid Cast timing curve")
            self.cast_curves[key] = self._points(row["points"], blocks)
            if "dtype_pairs" in row:
                self._cast_pairs(row, read, write, key)

    def _load_cast_task_grid(self, document):
        self.stride_period = 1
        self.cast_chain_tasks = {}
        self.refined_cast_tasks = []
        self.weight_stride_by_span = False
        if "cast_chain_task_grid" not in document:
            return
        grid = document["cast_chain_task_grid"]
        period = grid["stride_period_bytes"]
        if type(period) is not int or period <= 0 or period & (period - 1):
            raise ValueError("Cast stride period must be a positive power of two")
        self.stride_period = period
        by_stride = {}
        for row in grid["curves"]:
            stride = row["stride_gcd_bytes"]
            if type(stride) is not int or stride < 1 or period % stride:
                raise ValueError("invalid Cast tile stride class")
            by_stride.setdefault(stride, []).append(row)
        for stride, rows in by_stride.items():
            self._load_stride_surface(rows, period, stride)
        periods = grid.get("refined_stride_periods_bytes", [])
        if not isinstance(periods, list):
            raise ValueError("Cast refinement periods must be a list")
        for index, refined in enumerate(periods, 1):
            if type(refined) is not int or refined != period * 2**index:
                raise ValueError("Cast refinement periods must double successively")
            self.refined_cast_tasks.append((refined, self._refine_cast_grid(refined)))
        self.weight_stride_by_span = grid.get("weight_stride_by_span", False)
        if not isinstance(self.weight_stride_by_span, bool) or (
            self.weight_stride_by_span and not periods
        ):
            raise ValueError("Cast span weighting requires a refined stride grid")

    def _vector_curve(self, chain, stages, k, blocks):
        if chain:
            curve = self.cast_chain_curves.get((tuple(chain), blocks))
            src, _, dst = chain
            inputs, source = 1, "cast_chain_task"
        else:
            src, dst = k.dtype, k.out_dtype
            inputs = ELEMENTWISE[k.op]
            if src == dst:
                curve = self.curves.get((src, inputs, blocks))
                source = "unary_fusion_task" if stages else "pointwise_task"
            elif k.op == "Cast":
                key = DTYPE_BYTES[src], DTYPE_BYTES[dst], blocks
                allowed = self.cast_dtype_pairs.get(key)
                if allowed is not None and (src, dst) not in allowed:
                    return None
                curve = self.cast_curves.get(key)
                source = "cast_task"
            else:
                return None
        return curve, src, dst, inputs, source

    def _unary_multitile_prediction(
        self, k, src, stages, blocks, repetitions, wave, vector_time
    ):
        geometry = src, stages, blocks, repetitions, wave
        overhead = self._unary_loop_overhead(
            self.unary_multitile, self.unary_depths, *geometry
        )
        if overhead is None:
            return None
        source = "unary_fusion_multitile_task"
        if stages >= 4 and self.unary_by_stride:
            remainder = k.elements * DTYPE_BYTES[src] % self.unary_stride_period
            grid = self.unary_by_stride.get(remainder)
            if grid:
                refined = self._unary_loop_overhead(*grid, *geometry)
                if refined is not None:
                    overhead = refined
                    source = "unary_fusion_stride_task"
        task_time = overhead + vector_time
        return task_time, source

    def _cast_multitile_prediction(
        self, k, src, dst, chain, blocks, repetitions, wave, vector_time
    ):
        tile_bytes = k.elements * min(DTYPE_BYTES[src], DTYPE_BYTES[dst])
        coarse = self.cast_chain_tasks.get(gcd(tile_bytes, self.stride_period), {})
        for period, grids in reversed(self.refined_cast_tasks):
            fine = grids.get(gcd(tile_bytes, period), {})
            task_time = self._multitile_time(fine, chain, blocks, repetitions, wave)
            if task_time is not None:
                source = "cast_chain_refined_task"
                if self.weight_stride_by_span:
                    task_time, source = self._weighted_cast_time(
                        chain, blocks, fine, wave, coarse, repetitions, task_time
                    )
                break
        else:
            task_time = self._multitile_time(coarse, chain, blocks, repetitions, wave)
            source = "cast_chain_stride_task"
        if task_time is None:
            overhead = self._multitile_time(
                self.cast_chain_multitile, chain, blocks, repetitions, wave
            )
            if overhead is None:
                return None
            task_time = overhead + vector_time
            source = "cast_chain_multitile_task"
        return task_time, source

    def _matches_transfers(
        self, case, tiles, repetitions, blocks, actions, inputs, src, dst, k
    ):
        syncs = {
            u.primitive.path: u.count for u in case.costs if u.primitive.op == "Sync"
        }
        expected_syncs = {"MTE2->Vector": tiles, "Vector->MTE3": tiles}
        if repetitions > 1:
            reuse = "slot_reuse" if "slot_reuse" in syncs else "MTE3->MTE2"
            expected_syncs[reuse] = tiles - blocks
        if syncs != expected_syncs:
            return False
        for path, count, dtype in (("GM->UB", inputs, src), ("UB->GM", 1, dst)):
            u = actions[path]
            p = u.primitive
            if not _matches_vector_tile(self, u, count, tiles, p, dtype, k):
                return False
        return True

    def _load_unary_remainder(self, rows, period, remainder):
        surfaces, depths = self._unary_surfaces(rows)
        for ((dtype, _), blocks), (_, planes) in surfaces.items():
            if any(
                w // blocks * DTYPE_BYTES[dtype] % period != remainder
                for w in planes[0][0]
            ):
                raise ValueError(
                    "unary sample belongs to another tile stride remainder"
                )
        self.unary_by_stride[remainder] = surfaces, depths

    def _cast_pairs(self, row, read, write, key):
        pairs = row["dtype_pairs"]
        if not isinstance(pairs, list) or not pairs:
            raise ValueError("Cast dtype_pairs must list the supported conversions")
        allowed = set()
        for pair in pairs:
            if not _is_supported_cast_pair(pair, read, write, allowed):
                raise ValueError("invalid dtype pair for Cast timing curve")
            allowed.add(tuple(pair))
        self.cast_dtype_pairs[key] = allowed

    def _load_stride_surface(self, rows, period, stride):
        surfaces = self._chain_curves(rows, self._planes, samples="planes")
        for (path, blocks), (_, planes) in surfaces.items():
            waves, _ = planes[0]
            width = min(DTYPE_BYTES[path[0]], DTYPE_BYTES[path[-1]])
            if any(gcd(wave // blocks * width, period) != stride for wave in waves):
                raise ValueError(
                    "Cast calibration sample belongs to another stride class"
                )
        self.cast_chain_tasks[stride] = surfaces

    def _weighted_cast_time(
        self, chain, blocks, fine, wave, coarse, repetitions, task_time
    ):
        key = tuple(chain), blocks
        span = self._bracket_span(fine[key], wave)
        if span:
            weight = self._bracket_span(coarse[key], wave) / span
            local = self._multitile_time(coarse, chain, blocks, repetitions, wave)
            task_time = local + weight * (task_time - local)
        source = "cast_chain_weighted_task"
        return task_time, source

    def _unary_stages(self, repetitions, phase):
        enabled = self.unary_fusion if repetitions == 1 else self.unary_multitile
        stages = phase.get("unary_chain_stages") if enabled else 0
        return stages
