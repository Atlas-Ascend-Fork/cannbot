# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Compare busy intervals on one observed clock at a time."""

import math
import re
import sqlite3
import zlib
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pipeline_metrics as pm
from prof_archive import Archive, open_db
from report_common import receipt, require


def _trace_kind(path, events):
    kinds = set()
    if pm.SHARD.fullmatch(path.name):
        kinds.add("npusim")
    if pm.CORE.fullmatch(path.parent.name) or path.parent.name == "simulator":
        kinds.add("msopprof")
    for event in events:
        if pm.CORE.fullmatch(str(event.get("pid"))):
            kinds.add("msopprof")
        if event.get("name") != "process_name":
            continue
        label = (event.get("args") or {}).get("name", "")
        if label == "Biu Perf":
            kinds.add("msprof")
        if re.match(r"^(AIC|AIV[01])_", label, re.IGNORECASE):
            kinds.add("npusim")
    require(
        len(kinds) == 1, "unknown or mixed trace layout; specify --kind for one source"
    )
    return kinds.pop()


def _channels(kind, core, unit):
    if kind == "msprof":
        group = f"Group{core}"
    else:
        group = f"core{core}" if core is not None else "unknown"
    if kind == "msopprof":
        unit = {"AIC": "cubecore", "AIV0": "veccore0", "AIV1": "veccore1"}.get(
            unit, unit
        )
    return group, f"{group}.{unit}"


def _family(pipe):
    if pipe.startswith(("RVEC", "WARP_")):
        return "VECTOR"
    return "SCALAR" if pipe == "SCALAR_LDST" else pipe


def _remaining(spans, end):
    if end is None or not spans:
        return None
    return sum(stop - max(start, end) for start, stop in spans if stop > end)


def _clock_view(clock, pipes, after):
    vector = pm.merge(pipes.get("VECTOR", []))
    out = {
        "clock": clock,
        "vector_union_busy": pm.interval_length(vector) if vector else None,
    }
    if after:
        end = max((stop for _, stop in pipes.get(after, ())), default=None)
        out.update(
            after_pipeline=after,
            after_end=end,
            vector_union_after=_remaining(vector, end),
        )
    return out


class _TraceFloat(float):
    """Keep decimal literals for BIU analysis; other trace readers expect floats."""

    __slots__ = ("literal",)

    def __new__(cls, text):
        obj = super().__new__(cls, text)
        obj.literal = text
        return obj


def _number(value):
    if isinstance(value, _TraceFloat):
        return Decimal(value.literal)
    if isinstance(value, float) and math.isfinite(value):
        # SQLite REALs near 10^14 lose ticks in repr. A reduced denominator
        # of 2**n needs exactly n decimal places before origin subtraction.
        _, denominator = value.as_integer_ratio()
        places = denominator.bit_length() - 1
        return Decimal(format(value, f".{places}f"))
    return Decimal(str(value))


def _window_bounds(window):
    if window is None:
        return None
    require(len(window) == 2, "expected two window bounds")
    begin, stop = (Decimal(str(v)) for v in window)
    require(
        begin.is_finite() and stop.is_finite() and begin < stop,
        "invalid task window",
    )
    return begin, stop


def _window_event(m, event, bounds):
    if m.kind == "msprof":
        return dict(event, ts=_number(event["ts"]), dur=_number(event["dur"]))
    if bounds is not None:
        begin, stop = bounds
        start, duration = _number(event["ts"]), _number(event["dur"])
        require(
            start.is_finite() and duration.is_finite() and duration >= 0,
            "invalid interval",
        )
        if start >= stop or start + duration <= begin:
            m.outside += 1
            return None
        if start < begin or start + duration > stop:
            m.boundary += 1
            return None
    # Measurement validates concrete built-in types. Events belong to
    # this query's decoded file only, never to the caller.
    for field in ("ts", "dur"):
        if isinstance(event.get(field), _TraceFloat):
            event[field] = float(event[field])
    return event


def _matches_channel(channel, name, group=None):
    if group is None:
        group = name.split(".")[0]
    return channel.casefold() in (name.casefold(), group.casefold())


def _collect_rows(rows, m, channel, bounds, limit):
    kind = m.kind
    channels = set()
    blocks = defaultdict(set)
    local_only = set()
    channel_names = {}
    for core, unit, pipe, event, args, clock_ok in rows:
        group, name = _channels(kind, core, unit)
        if kind == "msopprof" and pm.CORE.fullmatch(str(event.get("pid"))):
            # The board assigns each pid a local origin. Unrelated simulator
            # metadata elsewhere in the file cannot align these clocks.
            name = str(event["pid"])
            if channel_names.get((core, unit), name) != name:
                unit = name.split(".")[1]
            m.aligned = False
        channel_names[core, unit] = name
        channels.add(name)
        if channel and not _matches_channel(channel, name, group):
            continue
        event = _window_event(m, event, bounds)
        if event is None:
            continue
        key = core, unit, pipe
        count = m.counts[key]
        # Validate BIU alignment at group scope, not across the whole file.
        m.add(core, unit, pipe, event, args, True)
        if kind == "msprof" and m.counts[key] > count:
            blocks[core].add(str(args.get("block_id")))
            if not clock_ok or len(blocks[core]) > 1:
                local_only.add(core)
    if channel and not any(_matches_channel(channel, v) for v in channels):
        raise ValueError(
            f"unknown channel {channel}; available: {sorted(channels)[:limit]}"
        )
    return channel_names, blocks, local_only


def _lane_details(m, stats, channel_names, local_only, limit):
    clocks = defaultdict(lambda: defaultdict(list))
    counts = Counter()
    for row in stats:
        core = row.get("group", row.get("core"))
        unit, pipe = row["subcore"], row["pipeline"]
        group, _ = _channels(m.kind, core, unit)
        name = channel_names[core, unit]
        clock = (
            group if m.aligned and core is not None and core not in local_only else name
        )
        spans = m.lanes[core, unit, pipe]
        clocks[clock][_family(pipe)].extend(spans)
        if pipe != _family(pipe):
            clocks[clock][pipe].extend(spans)
        counts[pipe] += 1
        row.pop("samples", None)
        row.update(
            channel=name,
            clock=clock,
            interval_count=len(spans),
            intervals=[list(pair) for pair in spans[:limit]],
            truncated=len(spans) > limit,
        )
    return clocks, counts


def _interval_view(m, result, channel_names, local_only, after, limit):
    stats = result["pipelines"]
    clocks, counts = _lane_details(m, stats, channel_names, local_only, limit)
    anchor = pm.normalize_pipe(after) if after else None
    clock_rows = {key: _clock_view(key, pipes, anchor) for key, pipes in clocks.items()}
    if anchor:
        for row in stats:
            key = row.get("group", row.get("core")), row["subcore"], row["pipeline"]
            row["after_busy"] = _remaining(
                m.lanes[key], clock_rows[row["clock"]]["after_end"]
            )
        if any(c["after_end"] is None for c in clock_rows.values()):
            result["limitations"].append(
                f"部分时钟域未观察到 {anchor}，对应后段时长未知。"
            )
    overlaps = result["overlaps"]
    result.update(
        pipeline_count=len(stats),
        overlap_count=len(overlaps),
        clock_count=len(clocks),
        pipelines=stats[:limit],
        overlaps=overlaps[:limit],
        clocks=list(clock_rows.values())[:limit],
        pipe_channels=dict(counts),
        truncated=max(len(stats), len(overlaps), len(clocks)) > limit
        or any(r["truncated"] for r in stats),
    )
    return result


def _measure(rows, kind, source, time_unit, issues, *, channel, window, after, limit):
    bounds = _window_bounds(window)
    m = pm.PipelineMeasurement(kind, source, window if kind == "msprof" else None, None)
    channel_names, blocks, local_only = _collect_rows(rows, m, channel, bounds, limit)
    if local_only:
        issues.append(
            f"BIU 组 {sorted(local_only)} 的 Block Id 缺失或不一致，仅展示组内各子核自身活动。"
        )
    result = m.summary(time_unit, issues, local_only=local_only)
    if local_only:
        result["clock_scope"] = "subcore" if len(blocks) == len(local_only) else "mixed"
    if bounds is not None and kind != "msprof":
        result.update(
            window=[str(v) for v in bounds],
            outside_window=m.outside,
            crossing_window=m.boundary,
        )
    if kind == "msprof":
        result["block_ids"] = {f"Group{k}": sorted(v) for k, v in blocks.items()}
    return _interval_view(m, result, channel_names, local_only, after, limit)


def _query_fragments(path, partial, issues, options):
    paths, blocks, recovery = pm.fragment_input(path, partial, issues)
    if partial:
        issues.append("流水残片仅供诊断，不能确认完整覆盖。")
    result = _measure(
        pm.pipe_fragments(blocks, issues),
        "msopprof",
        "Board",
        "cycles",
        issues,
        **options,
    )
    if recovery:
        result["recovery"] = recovery
    return paths, result


def _query_db(leaf, name, kind, issues, options):
    with open_db(leaf, name, steps=None) as db:
        db.row_factory = sqlite3.Row
        sql = "SELECT name FROM sqlite_master WHERE type='table'"
        tables = {row[0] for row in db.execute(sql)}
        if kind is None:
            sources = {"npusim": "ExecutedInstructions", "msprof": "BiuInstrStatus"}
            match = [k for k, table in sources.items() if table in tables]
            require(
                len(match) == 1,
                "missing or ambiguous pipeline table; specify --kind",
            )
            kind = match[0]
        rows, source, time_unit = pm.database_rows(db, kind, issues)
        return _measure(rows, kind, source, time_unit, issues, **options)


def _board_event(event):
    return (
        pm.CORE.fullmatch(str(event.get("pid")))
        and event.get("ph") == "X"
        and "detail" not in (event.get("args") or {})
    )


def _query_trace(path, kind, issues, options):
    paths = pm.trace_parts(path)
    _, events = pm.load_trace(
        paths,
        parse_float=_TraceFloat if kind in (None, "msprof") else None,
    )
    kind = kind or _trace_kind(path, events)
    sim = pm.trace_simulation(path, events, kind)
    if kind == "msopprof" and sim and any(_board_event(e) for e in events):
        issues.append("多种流水标识共存，保留可定位的 pid 各自的本地时钟。")
        sim = False
    result = _measure(
        pm.trace_rows(path, events, kind, sim, issues),
        kind,
        "Simulation" if sim else "Board",
        "us",
        issues,
        **options,
    )
    return paths, result


def _query_file(path, kind, partial, options):
    issues = []
    if path.name == "timeline.bin.0":
        require(kind in (None, "msopprof"), "timeline fragments use msopprof")
        return _query_fragments(path, partial, issues, options)
    require(not partial, "partial recovery requires msopprof timeline.bin.0")
    with Archive(path) as archive:
        require(archive.kind == "file", "select a trace or database inside the report")
        if archive.file_kind == "sqlite":
            result = _query_db(archive.leaves[0], path.name, kind, issues, options)
            return [path], result
        return _query_trace(path, kind, issues, options)


def query(
    path, *, kind=None, channel=None, window=None, after=None, partial=False, limit=20
):
    """Read a selected trace, settled SQLite DB, or partial 950 PipeTimeline."""
    path = Path(path).resolve(strict=True)
    require(path.is_file(), "select one trace file, database or timeline.bin.0")
    require(kind in (None, "msprof", "msopprof", "npusim"), "unknown pipeline provider")
    require(type(limit) is int and limit > 0, "expected positive limit")
    if after is not None:
        require(
            isinstance(after, str) and after.strip(), "expected anchor pipeline name"
        )
    if channel is not None:
        channel = str(channel).strip()
        require(channel, "expected nonempty channel")
    options = {"channel": channel, "window": window, "after": after, "limit": limit}
    try:
        paths, result = _query_file(path, kind, partial, options)
    except (
        InvalidOperation,
        EOFError,
        TypeError,
        KeyError,
        AttributeError,
        sqlite3.Error,
        zlib.error,
    ) as exc:
        raise ValueError(f"invalid pipeline data: {exc}") from exc
    result.update(
        view="intervals",
        path=str(path),
        performance_eligible=False,
        evidence=[receipt(p) for p in paths],
    )
    return result
