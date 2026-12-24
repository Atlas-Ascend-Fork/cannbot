#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Measure observed pipeline intervals for one selected launch, without a profiler."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
import gzip
from itertools import combinations, islice
import json
import math
from pathlib import Path
import re
import sqlite3
import struct

from report_common import emit_json, receipt, require, write_report_files

# NPUSim's v100 CoreType/InstrType values. Keep outer PUSHQ/VF ranges distinct
# from actual inner SIMD/SIMT instructions (which may overlap one another).
SUBCORES = {1: "AIC", 2: "AIV0", 3: "AIV1"}
PIPES = dict(enumerate(("SCALAR", "CUBE", "MTE1", "MTE2", "MTE3", "FC", "FIXP"), 1))
PIPES.update(enumerate(("RVECEX", "RVECLP", "RVECSU", "RVECST", "RVECLD", "PUSHQ"), 50))
ALIASES = {
    "SU": "SCALAR",
    "VEC": "VECTOR",
    "FIXPIPE": "FIXP",
    "FLOWCTRL": "FC",
    "SCALARLDST": "SCALAR_LDST",
}
UNITS = {"cubecore": "AIC", "cubecore0": "AIC", "veccore0": "AIV0", "veccore1": "AIV1"}
BIU = ("SCALAR", "VECTOR", "CUBE", "MTE1", "MTE2", "MTE3", "FIXP")
BIU_PAYLOAD_BYTES = 2**21
BIU_BLOCK_BYTES = 8 + BIU_PAYLOAD_BYTES
BIU_END_MARKER = tuple(range(0xD88, 0xE00, 0x11))
CORE = re.compile(r"core(\d+)\.(cubecore0?|veccore[01])", re.I)
SHARD = re.compile(
    r"(trace_core(\d+)(?:_smart_pipe)?|core_(\d+)_(?:tracing|smart_pipe)_report)(?:_(\d+))?\.json(?:\.gz)?"
)
SYNC = re.compile(
    r"^(?:SET_FLAG|WAIT_FLAG|SET_INTRA_BLOCK|WAIT_INTRA_BLOCK|SET_CROSS_CORE|RLS_BUF|GET_BUF|BAR(?:RIER)?)(?:_|$)",
    re.I,
)
DETAILS = (
    "pc",
    "code",
    "instr_id",
    "warp_id",
    "sch_id",
    "exec_mask",
    "prdct_mask",
    "block_id",
    "wait_time",
    "checkpoint",
    "id",
    "branch_efficiency",
    "cache_line_utilization",
    "process_bytes",
)


def merge(intervals):
    """Union of half-open intervals on one clock."""
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = merged[-1][0], max(end, merged[-1][1])
        else:
            merged.append((start, end))
    return merged


def interval_length(intervals):
    return sum(end - start for start, end in intervals)


def _overlap(a, b):
    """Inputs are already merged. Each coverage uses its own busy denominator."""
    left, right = interval_length(a), interval_length(b)
    i = j = both = 0
    while i < len(a) and j < len(b):
        both += max(0, min(a[i][1], b[j][1]) - max(a[i][0], b[j][0]))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    both = min(left, right, both)
    union = left + right - both
    return dict(
        left_busy=left,
        right_busy=right,
        intersection=both,
        union=union,
        left_coverage=both / left,
        right_coverage=both / right,
        left_uncovered=left - both,
        right_uncovered=right - both,
        overlap_ratio=both / union,
    )


def trace_parts(path):
    """Read one core and one view, including all its numbered siblings."""
    path = Path(path)
    match = SHARD.fullmatch(path.name)
    if not match:
        return [path]
    parts = {}
    for item in path.parent.glob(match[1] + "*.json*"):
        other = SHARD.fullmatch(item.name)
        if other and other[1] == match[1]:
            index = int(other[4] or 0)
            if index in parts:
                raise ValueError("duplicate trace shard")
            parts[index] = item
    if sorted(parts) != list(range(len(parts))) or not parts:
        raise ValueError("missing trace shard")
    return [part for _, part in sorted(parts.items())]


def load_trace(paths, *, parse_float=None):
    data = None
    events = []
    for path in paths:
        with (gzip.open if path.suffix == ".gz" else open)(
            path, "rt", encoding="utf-8"
        ) as stream:
            part = json.load(stream, parse_float=parse_float)
        batch = part.get("traceEvents") if isinstance(part, dict) else part
        if not isinstance(batch, list) or not all(isinstance(e, dict) for e in batch):
            raise ValueError("expected Chrome trace events")
        if data is None:
            data = {**part, "traceEvents": events} if isinstance(part, dict) else events
        events.extend(batch)
    return data, events


def _detail(value):
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _pipe(value):
    label = str(value).split(" (", 1)[0].upper()
    return ALIASES.get(label, label)


def normalize_pipe(value):
    """Resolve a query's anchor using the same aliases as recorded events."""
    return _pipe(value)


def _msop_core(value):
    m = CORE.fullmatch(str(value))
    return (int(m[1]), UNITS[m[2].lower()]) if m else None


def _simulation(path, events):
    # Simulator and board both use coreN.veccoreK. A board Warp replay is
    # identified separately by warp.core... and is never a BIU pipeline.
    return (
        path.parent.name == "simulator"
        or _msop_core(path.parent.name)
        or any(
            (_msop_core(e.get("pid")) and "detail" in (e.get("args") or {}))
            or str(e.get("tid")).startswith("WARP_")
            or (
                e.get("name") == "process_name"
                and str(e.get("args", {}).get("name")).startswith("WARP_")
            )
            for e in events
            if not str(e.get("pid")).startswith("warp.")
        )
    )


def _biu_core(group, unit, block):
    unit = str(unit).upper()
    if unit not in SUBCORES.values() or not str(group).isdigit():
        raise ValueError("invalid Biu Perf group/core type")
    # msprof uses 65535 until it decodes a complete START_STAMP.
    return int(group), unit, (str(block).isdigit() and int(block) < 65535)


def _pair_flags(events, issues):
    """Old simulator B/E events can reuse an ID on the sender and receiver."""
    pending = defaultdict(list)
    missing = 0
    for event in events:
        phase = event.get("ph")
        if phase not in ("B", "E") or event.get("name") not in (
            "SET_FLAG",
            "WAIT_FLAG",
        ):
            yield event
            continue
        key = tuple(event.get(field) for field in ("pid", "tid", "name", "id"))
        if phase == "B":
            pending[key].append(event)
        elif pending[key]:
            start = pending[key].pop()
            yield {
                **start,
                "ph": "X",
                "dur": event["ts"] - start["ts"],
                "args": {**(start.get("args") or {}), "id": start.get("id")},
            }
        else:
            missing += 1
    missing += sum(map(len, pending.values()))
    if missing:
        issues.append(f"{missing} 个 SET_FLAG/WAIT_FLAG 端点没有配对，已排除。")


def trace_rows(path, events, kind, simulation, issues):
    """Yield grouped events with their original args. Never use tid as a core ID."""
    processes, threads = defaultdict(set), {}
    for event in events:
        if event.get("ph") != "M":
            continue
        label = event.get("args", {}).get("name", "")
        pid = event.get("pid")
        if event.get("name") == "process_name":
            processes[pid].add(label)
        if event.get("name") == "thread_name":
            threads[pid, event.get("tid")] = label
    match = SHARD.fullmatch(path.name)
    recorded = int(match[2] or match[3]) if match else None
    if kind == "msopprof":
        events = _pair_flags(events, issues)
    for event in events:
        if event.get("ph") != "X" and not (kind == "npusim" and event.get("ph") == "i"):
            continue
        args = event.get("args") or {}
        pid, tid = event.get("pid"), event.get("tid")
        labels = processes[pid]
        label = next(iter(labels)) if len(labels) == 1 else ""
        if kind == "msprof":
            if label != "Biu Perf":
                continue
            group = re.fullmatch(
                r"Group(\d+)-(aic|aiv[01])", threads.get((pid, tid), ""), re.I
            )
            if not group or str(args.get("Core Type", "")).upper() != group[2].upper():
                raise ValueError("missing or inconsistent Biu Perf Group metadata")
            core, unit, aligned = _biu_core(group[1], group[2], args.get("Block Id"))
            pipe = event["name"]
            args = dict(
                block_id=args.get("Block Id"), checkpoint=args.get("Checkpoint Info")
            )
        elif kind == "npusim":
            # BiProf and prof_demo use different names for Warp tracks.
            lane = re.fullmatch(
                r"(AIC|AIV[01])_(?:SIMT_INSTR_)?(\w+)(?: \(\w+_instr\))?", label, re.I
            )
            if not lane:
                continue
            core, unit, pipe, aligned = recorded, lane[1].upper(), lane[2], True
        else:
            if str(pid).startswith("warp."):
                yield None, str(pid), "REPLAY", event, args, False
                continue
            location = _msop_core(pid) or _msop_core(path.parent.name)
            if not location and not simulation:
                continue
            core, unit = location or (None, "unknown")
            aligned = False
            # Some msopprof releases reuse numeric pid 0 for PUSHQ, RVEC
            # and WARP_0 in the split file. Prefer the instruction's detail.
            attrs = _detail(args.get("detail"))
            pipe = attrs.get("instr_type") or (tid if _msop_core(pid) else label)
            if unit == "unknown":
                unit = attrs.get("core_type", unit)
            args = {**args, **attrs, "pc": args.get("pc_addr", args.get("pc"))}
        pipe = _pipe(pipe)
        warp = re.fullmatch(r"WARP_?(\d+)", pipe)
        if warp:
            args = {**args, "warp_id": int(warp[1])}
        if type(args.get("warp_id")) is int and args["warp_id"] >= 0:
            pipe = f"WARP_{args['warp_id']}"
        sync_all = pipe == "ALL" and SYNC.match(event.get("name", ""))
        known = sync_all or pipe in PIPES.values()
        if (
            not known
            and pipe not in ("SCALAR_LDST", "VECTOR")
            and not re.fullmatch(r"WARP_\d+", pipe)
        ):
            continue
        if event.get("name") in ("cache_time", "ccu_time"):
            continue
        yield core, unit, pipe, event, args, aligned


def _db_rows(conn):
    fields = {
        "SourceInstrAddr": "pc",
        "ExecInstrId": "instr_id",
        "ExecInstrIsWait": "is_wait",
        "ExecInstrIsSynchronization": "is_sync",
        "ExecInstrIsDurationExcluded": "is_duration_excluded",
    }
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(ExecutedInstructions)")
    }
    required = [
        "ExecInstrCoreId",
        "CoreTypeId",
        "InstrTypeId",
        "ExecInstrTickStart",
        "ExecInstrTickEnd",
        "ExecInstrName",
    ]
    if not set(required) <= columns:
        raise ValueError("missing ExecutedInstructions columns")
    selected = required + [
        name for name in (*fields, "ExtendParams") if name in columns
    ]
    for row in conn.execute(
        "SELECT " + ", ".join(selected) + " FROM ExecutedInstructions"
    ):
        core, subcore, pipe, start, end, name = row[:6]
        valid_core = type(core) is int and core >= 0
        if not valid_core or subcore not in SUBCORES or pipe not in PIPES:
            raise ValueError("unrecognized NPUSim core or instruction type")
        if type(start) is not int or type(end) is not int or not 0 <= start <= end:
            raise ValueError("invalid instruction tick range")
        attrs = _detail(row["ExtendParams"]) if "ExtendParams" in columns else {}
        attrs.update(
            (dest, row[key])
            for key, dest in fields.items()
            if key in columns and row[key] is not None
        )
        if isinstance(attrs.get("pc"), int):
            attrs["pc"] = hex(attrs["pc"])
        label = PIPES[pipe]
        if (
            str(name).startswith("SIMT_")
            and type(attrs.get("warp_id")) is int
            and attrs["warp_id"] >= 0
        ):
            label = f"WARP_{attrs['warp_id']}"
        yield (
            core,
            SUBCORES[subcore],
            label,
            dict(name=name, ts=start, dur=end - start),
            attrs,
            True,
        )


def _biu_prefix(parts):
    """Stop at the first gap or torn block. Missing bytes cannot be estimated."""
    used = 0
    for index, part in enumerate(parts):
        expected = f"timeline.bin.{index}"
        end = part.stat().st_size
        if part.name != expected:
            reason, offset = "missing_fragment", 0
        elif end == 0:
            reason, offset = "empty_fragment", 0
        elif end % BIU_BLOCK_BYTES:
            tail = end % BIU_BLOCK_BYTES
            reason = "truncated_header" if tail < 8 else "truncated_block"
            offset = end - tail
            used += offset
        else:
            used += end
            continue
        require(used, f"{reason} at {expected}: no complete 950 BIU block")
        stop = index if reason == "missing_fragment" else index + 1
        return parts[:stop], {
            "reason": reason,
            "fragment": expected,
            "offset": offset,
            "bytes_used": used,
            "bytes_excluded": sum(p.stat().st_size for p in parts[index:]) - offset,
        }
    return parts, None


def _biu_blocks(paths):
    for path in paths:
        with path.open("rb") as stream:
            while header := stream.read(8):
                require(len(header) == 8, "truncated BIU header")
                core, channel, size = struct.unpack("<HHI", header)
                raw = stream.read(BIU_PAYLOAD_BYTES)
                require(
                    core < 6
                    and channel < 3
                    and len(raw) == BIU_PAYLOAD_BYTES
                    and size <= len(raw)
                    and size % 4 == 0,
                    "invalid 950 BIU block",
                )
                yield core, channel, memoryview(raw)[:size]
            require(stream.tell() or path == paths[-1], "empty BIU fragment")


def _trailer_stamp(key, ident, active, pending, ended):
    # The eight DFX ids can span records with state changes between stamps.
    # Replay buffered spans on mismatch, or discard the entire trailer.
    if key in pending:
        index, before, spans = pending.pop(key)
        if ident == BIU_END_MARKER[index]:
            if index + 1 == len(BIU_END_MARKER):
                active[key] = before
                ended.add(key)
            else:
                pending[key] = (index + 1, before, spans)
            return
        yield from spans
    if ident == BIU_END_MARKER[0]:
        pending[key] = (1, active[key].copy(), [])


def _state_spans(key, word, clock, busy, pending):
    core, unit = key
    for bit, pipe in enumerate(BIU):
        if word & (1 << bit):
            busy.setdefault(pipe, clock)
        elif pipe in busy:
            start = busy.pop(pipe)
            event = {"name": pipe, "ts": start, "dur": clock - start}
            span = (core, unit, pipe, event, {}, False)
            if key in pending:
                pending[key][2].append(span)
            else:
                yield span


def pipe_fragments(blocks, issues):
    """Read only closed PipeTimeline spans before the 950 BIU end sequence."""
    issues.append("仅恢复 timeline.bin 中闭合的 Pipe 状态区间，未核实完整性。")
    clocks = Counter()
    active = defaultdict(dict)
    ended = set()
    pending = {}
    for core, channel, raw in blocks:
        unit = SUBCORES[channel + 1]
        key = core, unit
        busy = active[key]
        for pos in range(0, len(raw), 4):
            delta, word = struct.unpack_from("<HH", raw, pos)
            ctrl = word >> 12
            if ctrl == 14:
                continue  # no absolute alignment assumed
            if key in ended:
                continue  # profiler trailer
            require(ctrl in (0, 1, 2, 3, 4, 5, 10, 15), "unknown BIU control")
            clocks[key] += delta
            if ctrl == 15:
                yield from _state_spans(key, word, clocks[key], busy, pending)
                continue
            yield from _trailer_stamp(key, word & 0xFFF, active, pending, ended)
            if key in ended:
                break
    if set(active) != ended:
        issues.append("部分通道没有完整结束标记。")
    count = sum(len(p) for p in active.values())
    if count:
        issues.append(f"排除 {count} 个未闭合区间。")


def _biu_rows(conn, issues):
    columns = {row[1] for row in conn.execute("PRAGMA table_info(BiuInstrStatus)")}
    field = "checkpoint_info" if "checkpoint_info" in columns else "NULL"
    sql = (
        "SELECT group_id,core_type,block_id,instruction,timestamp,duration,"
        + field
        + " FROM BiuInstrStatus"
    )
    for group, subcore, block, name, start, dur, checkpoint in conn.execute(sql):
        core, unit, aligned = _biu_core(group, subcore, block)
        if _pipe(name) not in BIU:
            raise ValueError("invalid BiuInstrStatus instruction")
        yield (
            core,
            unit,
            _pipe(name),
            dict(name=name, ts=start, dur=dur),
            dict(block_id=block, checkpoint=checkpoint),
            aligned,
        )
    if conn.execute("PRAGMA table_info(OriBiuData)").fetchone():
        last = {}
        for group, subcore, mask in conn.execute(
            "SELECT group_id, core_type, events FROM OriBiuData WHERE ctrl_type=15 ORDER BY rowid"
        ):
            last[group, subcore] = mask
        for (group, unit), mask in last.items():
            busy = [pipe for n, pipe in enumerate(BIU) if mask & (1 << n)]
            if busy:
                issues.append(
                    f"Group{group}-{unit} 末段未闭合，未计入 {'/'.join(busy)}。"
                )


def database_rows(conn, kind, issues):
    """Return pipeline rows, their source and the observed clock unit."""
    if kind == "msprof":
        return _biu_rows(conn, issues), "Board", "syscnt"
    require(kind == "npusim", "msopprof requires a trace")
    return _db_rows(conn), "Simulation", "ticks"


def _marker(name, pipe, args):
    if pipe == "REPLAY":
        return "warp_replay"
    if args.get("checkpoint") is not None or re.fullmatch(
        r"(?:Region|MarkStamp)\d+", name
    ):
        return "checkpoint"
    waiting = args.get("is_wait") or "wait_time" in args
    if SYNC.match(name) or waiting or args.get("is_sync"):
        return "synchronization"
    if args.get("is_duration_excluded"):
        return "excluded"
    return None


def _sample(name, start, duration, args):
    sample = dict(name=name, ts=start, dur=duration)
    for key in DETAILS:
        if args.get(key) is not None:
            sample[key] = args[key]
    if all(
        type(args.get(k)) is int and args[k] >= 0 for k in ("exec_mask", "prdct_mask")
    ):
        sample["active_threads"] = (args["exec_mask"] & args["prdct_mask"]).bit_count()
    return sample


def _pairs(lanes, aligned, local_only=()):
    grouped = defaultdict(list)
    for (core, unit, pipe), intervals in lanes.items():
        if pipe.startswith(("RVEC", "WARP_")):
            pipe = "VECTOR"
        if pipe == "SCALAR_LDST":
            pipe = "SCALAR"
        if pipe in BIU:
            grouped[core, unit, pipe].extend(intervals)
    cores = defaultdict(list)
    for (core, unit, pipe), intervals in grouped.items():
        cores[core].append((unit, pipe, merge(intervals)))
    for core, members in cores.items():
        shared_clock = aligned and core is not None and core not in local_only
        for (unit_a, a, first), (unit_b, b, second) in combinations(sorted(members), 2):
            if unit_a != unit_b and (not shared_clock or (a, b) != ("CUBE", "VECTOR")):
                continue
            yield dict(
                core=core,
                left=f"{unit_a}.{a}",
                right=f"{unit_b}.{b}",
                **_overlap(first, second),
            )


class PipelineMeasurement:
    """Streaming interval aggregation for one launch."""

    def __init__(self, kind, source, window, render):
        self.kind = kind
        self.source = source
        self.render = render
        self.window = window
        self.lanes = defaultdict(list)
        self.counts = Counter()
        self.samples = defaultdict(list)
        self.markers = Counter()
        self.sync_counts = Counter()
        self.marks = []
        self.zero = self.instant = self.outside = self.boundary = 0
        self.aligned = kind != "msopprof" or source == "Simulation"
        self.origin = None
        if window is not None:
            if self.kind != "msprof":
                raise ValueError("task windows require an msprof BIU clock")
            self.begin, self.stop = (Decimal(str(t)) for t in window)
            if not (
                self.begin.is_finite()
                and self.stop.is_finite()
                and self.begin < self.stop
            ):
                raise ValueError("invalid task window")
            self.origin = self.begin

    def add(self, core, unit, pipe, event, args, clock_ok):
        name = event["name"]
        if not isinstance(name, str):
            raise ValueError("missing instruction name")
        start, duration = event.get("ts"), event.get("dur")
        if self.kind == "msprof":
            interval = self._biu_interval(start, duration)
            if interval is None:
                return
            start, duration = interval
        if (
            any(
                type(x) not in (int, float) or not math.isfinite(x)
                for x in (start, duration)
            )
            or duration < 0
        ):
            raise ValueError("invalid pipeline timestamp or duration")
        key = core, unit, pipe
        flag = _marker(name, pipe, args)
        if flag:
            self._add_marker(key, flag, name, start, duration, args)
            return
        if duration == 0:
            self.zero += 1
            return
        if not math.isfinite(start + duration) or start + duration <= start:
            raise ValueError("unrepresentable interval end")
        if event.get("ph") == "i":
            self.instant += 1
        if self.kind == "msprof":
            self.aligned &= clock_ok
        self._add_interval(key, name, start, duration, args)

    def summary(self, time_unit, issues, *, local_only=()):
        limitations = self._limitations(issues)
        stats = self._lane_stats()
        count = sum(self.counts.values())
        result = dict(
            kind=self.kind,
            source=self.source,
            status="incomplete" if issues else "available",
            time_unit=time_unit,
            time_origin=str(self.origin) if self.origin is not None else None,
            clock_scope="group"
            if self.aligned and self.kind == "msprof"
            else "core"
            if self.aligned
            else "subcore",
            cores=sorted({core for core, _, _ in self.lanes if core is not None}),
            event_count=count,
            instruction_count=count if self.source == "Simulation" else None,
            zero_duration_events_excluded=self.zero,
            instant_events=self.instant,
            marker_counts=dict(self.markers),
            synchronization_counts=dict(self.sync_counts),
            marker_samples=self.marks,
            pipelines=stats,
            overlaps=list(_pairs(self.lanes, self.aligned, local_only)),
            limitations=limitations,
        )
        if self.kind == "msprof":
            result["groups"] = result.pop("cores")
            for item in stats + self.marks + result["overlaps"]:
                item["group"] = item.pop("core")
            if self.window is not None:
                result.update(
                    window=[str(self.begin), str(self.stop)],
                    outside_window=self.outside,
                    crossing_window=self.boundary,
                )
        return result

    def _biu_interval(self, start, duration):
        # Exported timestamps can be decimal strings near 10**15 us.
        # Subtract a common origin before casting to binary float.
        stamp = Decimal(str(start))
        width = Decimal(str(duration))
        if not (stamp.is_finite() and width.is_finite() and width >= 0):
            raise ValueError("invalid BIU interval")
        if self.window is not None:
            if stamp >= self.stop or (
                stamp + width <= self.begin and stamp < self.begin
            ):
                self.outside += 1
                return None
            if stamp < self.begin or stamp + width > self.stop:
                self.boundary += 1
                return None
        if self.origin is None:
            self.origin = stamp
        start, duration = float(stamp - self.origin), float(width)
        return start, duration

    def _add_marker(self, key, flag, name, start, duration, args):
        core, unit, pipe = key
        self.markers[flag] += 1
        if flag == "synchronization":
            self.sync_counts[name] += 1
        if self.markers[flag] <= 3 or (
            name in ("SET_FLAG", "WAIT_FLAG") and self.sync_counts[name] == 1
        ):
            self.marks.append(
                dict(
                    core=core,
                    subcore=unit,
                    pipeline=pipe,
                    category=flag,
                    **_sample(name, start, duration, args),
                )
            )

    def _add_interval(self, key, name, start, duration, args):
        if self.render is not None:
            self.render[key].append(dict(name=name, ts=start, dur=duration, args=args))
        # Dense traces can contain millions of overlapping instructions.
        # Collapse adjacent records inline. The final merge handles out-of-order rows.
        intervals = self.lanes[key]
        self.counts[key] += 1
        if intervals and intervals[-1][0] <= start <= intervals[-1][1]:
            prev, end = intervals[-1]
            intervals[-1] = prev, max(end, start + duration)
        else:
            intervals.append((start, start + duration))
        if len(self.samples[key]) < 3:
            self.samples[key].append(_sample(name, start, duration, args))

    def _limitations(self, issues):
        if not self.lanes:
            if not any((self.markers, self.zero, self.outside, self.boundary)):
                raise ValueError(
                    "no recognized instruction or BIU events for the selected format"
                )
            issues.append("没有正时长的执行区间。")
        if self.boundary:
            issues.append(f"{self.boundary} 个区间跨越任务窗边界，已排除。")
        if self.kind == "msprof" and not self.aligned:
            issues.append("缺少有效起始时间戳的 Block Id，无法跨子核对齐。")
        if self.zero and self.kind == "msprof":
            issues.append("有零时长 BIU 活动，请核对 BiuInstrStatus 的原始 syscnt。")
        limitations = list(issues)
        if self.instant:
            limitations.append(
                "仿真图中单 tick 的瞬时事件含显示修正，精确周期请查原始 DB。"
            )
        if any(core is None for core, _, _ in self.lanes):
            limitations.append("该文件未标识核号，只能在本文件同一子核内比较。")
        if self.kind == "msopprof" and self.source == "Board":
            limitations.append("板上 BIU 每个 pid 独立计时，仅同一 pid 的通路可比较。")
        return limitations

    def _lane_stats(self):
        stats = []
        for (core, unit, pipe), intervals in self.lanes.items():
            active = merge(intervals)
            self.lanes[core, unit, pipe] = active
            busy = interval_length(active)
            start, end = active[0][0], active[-1][1]
            stats.append(
                dict(
                    core=core,
                    subcore=unit,
                    pipeline=pipe,
                    event_count=self.counts[core, unit, pipe],
                    first=start,
                    last=end,
                    busy_time=busy,
                    internal_gap_time=None
                    if "SCALAR" in pipe
                    else max(0, end - start - busy),
                    samples=self.samples[core, unit, pipe],
                )
            )
        return stats


def _measure(rows, kind, source, time_unit, issues, window=None, render=None):
    measurement = PipelineMeasurement(kind, source, window, render)
    for row in rows:
        measurement.add(*row)
    return measurement.summary(time_unit, issues)


def trace_simulation(path, events, kind):
    simulation = kind == "npusim" or (kind == "msopprof" and _simulation(path, events))
    if kind == "msprof":
        pids = set()
        for event in events:
            if event.get("ph") != "M" or event.get("name") != "process_name":
                continue
            if event.get("args", {}).get("name") == "Biu Perf":
                pids.add(event["pid"])
        if len(pids) > 1:
            raise ValueError("select one Biu Perf process before analysis")
    return simulation


def fragment_input(path, partial, issues):
    parts = sorted(
        (p for p in path.parent.glob("timeline.bin.*") if p.suffix[1:].isdigit()),
        key=lambda p: int(p.suffix[1:]),
    )
    require(parts and parts[0] == path, "missing BIU fragment 0")
    recovery = None
    if partial:
        require(
            all(p.name == f"timeline.bin.{int(p.suffix[1:])}" for p in parts),
            "ambiguous BIU fragment numbering",
        )
        parts, recovery = _biu_prefix(parts)
    else:
        require(
            all(p.name == f"timeline.bin.{i}" for i, p in enumerate(parts)),
            "missing BIU fragment",
        )
    blocks = _biu_blocks(parts)
    if recovery:
        blocks = islice(blocks, recovery["bytes_used"] // BIU_BLOCK_BYTES)
        issues.append(
            f"{recovery['fragment']} 偏移 {recovery['offset']} 字节处中止"
            f"（{recovery['reason']}），只读连续前缀 {recovery['bytes_used']} 字节，"
            f"已存在分卷中排除 {recovery['bytes_excluded']} 字节。"
        )
    return parts, blocks, recovery


def measure_trace(path, events, kind, window=None, render=None):
    issues = []
    simulation = trace_simulation(path, events, kind)
    return _measure(
        trace_rows(path, events, kind, simulation, issues),
        kind,
        "Simulation" if simulation else "Board",
        "us",
        issues,
        window,
        render,
    )


def _analyze_db(path, kind, issues, window):
    require(kind != "msopprof", "msopprof requires a trace")
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        conn.row_factory = sqlite3.Row
        rows, source, time_unit = database_rows(conn, kind, issues)
        return _measure(rows, kind, source, time_unit, issues, window)


def analyze(path, kind="npusim", *, window=None, partial=False):
    """Summarize one launch. Coverage denominators are observed busy intervals."""
    path = Path(path)
    if kind not in ("npusim", "msopprof", "msprof"):
        raise ValueError("unknown pipeline provider")
    issues = []
    is_db = path.suffix.lower() in (".db", ".sqlite", ".sqlite3")
    fragments = kind == "msopprof" and path.name == "timeline.bin.0"
    require(
        not partial or fragments, "partial recovery requires msopprof timeline.bin.0"
    )
    if fragments:
        parts, blocks, recovery = fragment_input(path, partial, issues)
        result = _measure(
            pipe_fragments(blocks, issues), kind, "Board", "cycles", issues, window
        )
        if recovery:
            result["recovery"] = recovery
        result["evidence"] = [receipt(p) for p in parts]
        return result
    paths = [path] if is_db else trace_parts(path)
    evidence = [receipt(item) for item in paths]
    try:
        if is_db:
            result = _analyze_db(path, kind, issues, window)
        else:
            _, events = load_trace(paths)
            result = measure_trace(path, events, kind, window)
    except (
        sqlite3.Error,
        EOFError,
        gzip.BadGzipFile,
        InvalidOperation,
        KeyError,
        TypeError,
        OverflowError,
        AttributeError,
    ) as error:
        raise ValueError(f"invalid {kind} pipeline data: {error}") from error
    result["evidence"] = evidence
    return result


def ms_pipeline_report(path, kind, case_id, window=None, partial=False):
    """Publish only lane statistics, even when the capture also contains timing CSVs."""
    require(kind in ("msopprof", "msprof"), "use npusim_tools.py report for NPUSim")
    fragments = kind == "msopprof" and Path(path).name == "timeline.bin.0"
    data = analyze(path, kind, window=window, partial=partial and fragments)
    notes = list(data["limitations"])
    if partial:
        notes.append("采集已中断，仅显示可识别区间。")
    observed = f"{data['event_count']} 个活动区间，{len(data['overlaps'])} 对可比较通路，单位 {data['time_unit']}。"
    return dict(
        schema_version=1,
        provider=kind,
        source=data["source"],
        case_id=case_id,
        diagnostic_only=True,
        performance_eligible=False,
        measurements=[],
        protocol={"profiler": kind, "purpose": "pipeline"},
        status="diagnostic_valid"
        if data["status"] == "available" and not partial
        else "incomplete",
        collection_root=str(Path(path).resolve()),
        conditions={"partial": partial, "window": window},
        observations=[observed],
        diagnostics=data,
        evidence=data["evidence"],
        limitations=notes,
    )


def verify_ms_pipeline(report, kind):
    expected = ms_pipeline_report(
        report["collection_root"], kind, report["case_id"], **report["conditions"]
    )
    require(report == expected, "pipeline analysis differs from its source")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument(
        "--kind", choices=["npusim", "msopprof", "msprof"], default="npusim"
    )
    parser.add_argument(
        "--window",
        nargs=2,
        metavar=("START", "END"),
        help="msprof task window in input units",
    )
    parser.add_argument(
        "--out", type=Path, help="New output JSON file (default stdout)"
    )
    parser.add_argument(
        "--report-dir", type=Path, help="Publish an MS diagnostic child report"
    )
    parser.add_argument("--case-id")
    parser.add_argument(
        "--partial",
        action="store_true",
        help="Mark an interrupted MS report, or read the intact prefix of msopprof timeline.bin.0",
    )
    args = parser.parse_args(argv)
    try:
        if args.report_dir:
            require(
                args.case_id and not args.out,
                "use --report-dir with --case-id instead of --out",
            )
            child = ms_pipeline_report(
                args.input, args.kind, args.case_id, args.window, args.partial
            )
            lines = [
                f"# {args.kind} · {args.case_id}",
                "",
                *child["observations"],
                *child["limitations"],
            ]
            write_report_files(args.report_dir.resolve(), child, lines)
            emit_json(
                {
                    "report": str(args.report_dir / "profile-report.json"),
                    "status": child["status"],
                }
            )
            return 0 if child["status"] == "diagnostic_valid" else 2
        require(not args.case_id, "--case-id requires --report-dir")
        result = analyze(
            args.input, args.kind, window=args.window, partial=args.partial
        )
        options = dict(ensure_ascii=False, indent=2, allow_nan=False)
        if args.out:
            payload = json.dumps(result, **options)
            args.out.parent.mkdir(parents=True, exist_ok=True)
            with args.out.open("x", encoding="utf-8") as stream:
                stream.write(payload + "\n")
        else:
            emit_json(result, **options)
        return 0 if result["status"] == "available" else 2
    except (OSError, ValueError, EOFError) as error:
        return parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
