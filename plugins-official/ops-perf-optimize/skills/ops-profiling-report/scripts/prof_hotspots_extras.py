# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read persisted simulator evidence for one launch, without running analyzers."""

import heapq
import math

_VIEW = "CoreId CoreTypeId MemoryType "
_PIPE = "CoreId CoreTypeId MainPipeline "
_HEAT = (
    "ascend950_memory_heatmap",
    "instr,mem / MemoryRWAccesses + ExecutedInstructions",
)
_BUBBLE = "ascend950_trace_bubble", "instr,icache / ICacheEvents for cache misses"
_ROOF = "roofline", "instr,ub,ccu,simt,spr"
# Native columns only. The final field documents selection order and units.
_TABLES = {
    "MemoryHeatmapLayout": (
        _HEAT,
        _VIEW + "MemoryName Width Height CellSize BaseAddress OutsideDeclared",
        "first views; CellSize and BaseAddress in bytes",
    ),
    "MemoryHeatmapCells": (
        _HEAT,
        _VIEW + "CellRow CellCol ReadAddresses WriteAddresses",
        (
            "top ReadAddresses + WriteAddresses (4-byte words) across views; "
            "cell sizes vary, join layout by CoreId/CoreTypeId/MemoryType"
        ),
    ),
    "TraceBubbles": (
        _BUBBLE,
        _PIPE + "SubType Category TickStart TickEnd GapTicks GapUs",
        "top GapTicks across pipelines; GapUs in us; gaps may overlap",
    ),
    "TraceBubbleSummary": (
        _BUBBLE,
        _PIPE + "TotalDurationUs BubbleCount",
        "first pipeline summaries; TotalDurationUs in us",
    ),
    "RooflinePoints": (
        _ROOF,
        (
            "FunctionPC ExecutionMode MemoryLevel DurationTicks TotalOperations "
            "ProcessedBytes ArithmeticIntensity ThroughputGBs PerformanceGFlops"
        ),
        (
            "first function/mode/level points; duration in ticks; FP + integer ops/byte, "
            "GiB/s, 2^30 ops/s respectively; levels share work and duration"
        ),
    ),
    "SpeedOfLightData": (
        ("speed_of_light", "instr,ccu,simt,spr; MEMORY needs DdrStateSamples"),
        "SolType SolThroughput",
        "first metrics; % of hardware peak; absent means unknown",
    ),
}
_TEXT = {
    "MemoryName",
    "MainPipeline",
    "SubType",
    "Category",
    "ExecutionMode",
    "MemoryLevel",
    "SolType",
}
_REAL = {
    "GapUs",
    "TotalDurationUs",
    "ArithmeticIntensity",
    "ThroughputGBs",
    "PerformanceGFlops",
    "SolThroughput",
}


def _value(key, raw):
    value = str(raw).strip()
    if raw is None or not value or len(value) > 96:
        raise ValueError
    if key in _TEXT:
        return value
    if key in _REAL:
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError
        return number
    if isinstance(raw, float) and raw.is_integer():
        value = str(int(raw))
    if not value.isdecimal() or int(value) >= 2**64:
        raise ValueError
    return int(value)


def _preview(tables, name, columns, limit, result):
    count = invalid = 0

    def valid():
        nonlocal count, invalid
        for row in tables.rows(name):
            count += 1
            try:
                yield {k: _value(k, row.get(k)) for k in columns}
            except ValueError:
                invalid += 1

    if name == "MemoryHeatmapCells":
        preview = heapq.nlargest(
            limit, valid(), key=lambda r: r["ReadAddresses"] + r["WriteAddresses"]
        )
    elif name == "TraceBubbles":
        preview = heapq.nlargest(limit, valid(), key=lambda r: r["GapTicks"])
    else:
        preview = []
        for row in valid():
            if len(preview) < limit:
                preview.append(row)
    result.update(rows=count, invalid_rows=invalid, preview=preview)
    if result["declared_rows"] not in (None, count):
        result["status"] = "row_count_mismatch"
    elif invalid:
        result["status"] = "partial" if preview else "invalid"
    elif not count:
        result["status"] = "empty"
    else:
        result["status"] = (
            "available" if result["analysis"] == "passed" else "unverified"
        )


def extra_metrics(tables, limit=20):
    """Use the last exported AnalysisState entry per analyzer for this launch."""
    states = {}
    if "AnalysisState" in tables:
        for row in tables.rows("AnalysisState"):
            key = row.get("AnalysisName")
            if key in {_HEAT[0], _BUBBLE[0], "roofline", "speed_of_light"}:
                flag = row.get("AnalysisPassed")
                states[key] = (
                    "passed"
                    if flag in ("1", 1)
                    else "failed"
                    if flag in ("0", 0)
                    else "invalid"
                )

    output = {}
    for name, ((key, requires), fields, scope) in _TABLES.items():
        state = states.get(key, "missing")
        declared = tables.declared.get(name)
        result = output[name] = {"declared_rows": declared, "requires": requires}
        if state != "missing" or name in tables:
            result.update(AnalysisName=key, analysis=state)
        if name not in tables:
            result["status"] = "declared_empty" if declared == 0 else "missing"
        elif state == "failed":
            # Failed analyzers may leave rows from a previous snapshot.
            result.update(
                status="snapshot_unavailable", rows=sum(1 for _ in tables.rows(name))
            )
        else:
            result["scope"] = scope
            _preview(tables, name, fields.split(), max(1, min(limit, 20)), result)
    return output
