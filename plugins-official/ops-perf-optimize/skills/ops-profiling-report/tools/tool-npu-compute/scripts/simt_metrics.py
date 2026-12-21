# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read per-PC activity and VF/Warp clock associations from a single board launch."""

from collections import defaultdict
from contextlib import closing
import json
import math
import re
import sqlite3

from report_common import positive, require

COLUMNS = (
    "address",
    "instructions_executed",
    "active_threads",
    "avg_cache_lines_num",
    "avg_cache_line_utilization",
    "ub_bank_conflict",
)
MEAN = "mean_active_threads_per_warp_execution"
TOP = 5


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def pc_metrics(directory):
    path = directory / "summary.db"
    if not path.is_file():
        return {"status": "missing_database"}
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        require(
            not sidecar.exists() or not sidecar.stat().st_size,
            f"finish writing summary.db first: {sidecar}",
        )
    rows, units = {}, {}
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='SourceCounter'"
        ).fetchone():
            return {"status": "missing_table"}
        names = {row[1] for row in db.execute("PRAGMA table_info(SourceCounter)")}
        columns = [c for c in COLUMNS if c in names]
        missing = [c for c in COLUMNS if c not in names]
        if "address" in missing or not names.intersection(COLUMNS[2:]):
            return {"status": "missing_columns", "missing_columns": missing}
        if {"field_name", "unit"} <= {
            r[1] for r in db.execute("PRAGMA table_info(FieldUnitMap)")
        }:
            units = {
                k: v
                for k, v in db.execute("SELECT field_name, unit FROM FieldUnitMap")
                if k in columns
            }
        for values in db.execute(
            f"SELECT {', '.join(columns)} FROM SourceCounter ORDER BY address"
        ):
            pc = values[0]
            require(
                type(pc) is int and pc >= 0 and pc not in rows,
                "expected unique nonnegative ELF addresses",
            )
            require(
                all(v is None or numeric(v) for v in values),
                f"invalid SourceCounter metric at {pc:#x}",
            )
            row = rows[pc] = dict(zip(columns, values))
            count, active = row.get("instructions_executed"), row.get("active_threads")
            row[MEAN] = (
                active / count if active is not None and positive(count) else None
            )

    ranks, observations = {}, [f"summary.db 的 SourceCounter 有 {len(rows)} 个 PC。"]
    for key, field, order, label in (
        ("least_active_threads", MEAN, 1, "平均活跃线程数最低"),
        ("most_cache_lines", "avg_cache_lines_num", -1, "平均 GM Cache Line 数最多"),
        (
            "least_cache_line_utilization",
            "avg_cache_line_utilization",
            1,
            "平均 GM Cache Line 利用率最低",
        ),
        ("highest_ub_bank_conflict", "ub_bank_conflict", -1, "UB Bank 冲突最大"),
    ):
        valid = [pc for pc, row in rows.items() if row.get(field) is not None]
        ranks[key] = sorted(valid, key=lambda pc: order * rows[pc][field])[:TOP]
        if ranks[key]:
            pc = ranks[key][0]
            unit = "%" if units.get(field) == "%" else ""
            observations.append(
                f"{label}的 PC 为 {pc:#x}，值为 {rows[pc][field]:.5g}{unit}。"
            )
    selected = {pc for group in ranks.values() for pc in group}
    dump = directory / "objdump.txt"
    if selected and dump.is_file() and not dump.is_symlink():
        pattern = re.compile(r"^\s*([a-fA-F0-9]+):\s+(.*)$")
        with dump.open(errors="replace") as stream:
            for line, text in enumerate(stream, 1):
                match = pattern.match(text)
                if match and (pc := int(match[1], 16)) in selected:
                    rows[pc].setdefault("disassembly", []).append(
                        {"line": line, "instruction": match[2].strip()}
                    )
    return {
        "table": "SourceCounter",
        "status": "available" if selected else "empty",
        "columns": columns,
        "missing_columns": missing,
        "row_count": len(rows),
        "producer_units": units,
        "top_addresses": ranks,
        "instructions": [rows[pc] for pc in sorted(selected)],
        "observations": observations,
    }


def warp_intervals(path):
    if not path.is_file():
        return {"status": "missing_file"}
    data = json.loads(path.read_bytes())
    mode, freq = data.get("alignmentMode"), data.get("syscntFrequencyMHz")
    require(isinstance(data["traceEvents"], list), "traceEvents must be an array")
    aligned = mode in ("same_replay_syscnt", "partial_same_replay_syscnt")
    if not aligned and mode != "per_subcore_clock":
        return {"status": "missing_alignment"}
    timelines, windows, finishes = {}, {}, defaultdict(list)
    counts = {"SIMT VF": 0, "SIMT Warp": 0}
    for index, event in enumerate(data["traceEvents"]):
        category = event.get("cat")
        if event.get("ph") != "X" or category not in counts:
            continue
        counts[category] += 1
        args, start, duration = event["args"], event["ts"], event["dur"]
        require(
            numeric(start) and numeric(duration) and duration >= 0,
            f"invalid interval in traceEvents[{index}]",
        )
        subcore = args.get("aicore_id"), args.get("subcore_id")
        is_vf = category == "SIMT VF"
        vf = args.get("start_syscnt" if is_vf else "vf_start_syscnt")
        ticks = args.get("clock_frequency_source") == "unavailable_raw_ticks"
        system = vf is not None and positive(freq) and not ticks and (is_vf or aligned)
        # Individual warp clocks can only join their own VF window in the same subcore.
        if system and None not in subcore:
            key = (*subcore, str(vf))
            if is_vf:
                require(key not in windows, "ambiguous VF window")
                windows[key] = index
            else:
                finishes[key].append((start + duration, index))
        unit = (
            "ticks"
            if ticks
            else (
                "us"
                if system or positive(args.get("clock_frequency_mhz"))
                else "unknown"
            )
        )
        axis = "syscnt" if system else "subcore_or_unknown"
        track = (*subcore, event.get("pid"), axis, unit)
        item = timelines.setdefault(
            track,
            {
                "aicore_id": subcore[0],
                "subcore_id": subcore[1],
                "pid": event.get("pid"),
                "axis": axis,
                "unit": unit,
                "vf_windows": 0,
                "warp_intervals": 0,
            },
        )
        field = "vf_windows" if is_vf else "warp_intervals"
        item[field] += 1
        item.setdefault(
            "first_" + field, {"event_index": index, "ts": start, "dur": duration}
        )
    spreads, matched = [], 0
    for key in windows.keys() & finishes.keys():
        points = finishes[key]
        matched += len(points)
        if len(points) >= 2:
            lo, first = min(points)
            hi, last = max(points)
            spreads.append(
                {
                    "vf_event_index": windows[key],
                    "warp_count": len(points),
                    "first_finishing_warp_event_index": first,
                    "last_finishing_warp_event_index": last,
                    "finish_spread_us": hi - lo,
                }
            )
    spreads.sort(key=lambda row: (-row["finish_spread_us"], row["vf_event_index"]))
    observations = [
        f"SimtWarpOccupancy.json 有 {counts['SIMT VF']} 个 VF 窗口、{counts['SIMT Warp']} 个 Warp 区间。"
        f"时钟模式 {mode}，其中 {matched} 个 Warp 可与对应 VF 在公共时间轴上关联。"
    ]
    status = "available" if all(counts.values()) else "empty"
    return {
        "status": status,
        "alignment_mode": mode,
        "syscnt_frequency_mhz": freq,
        "syscnt_origin": data.get("syscntOrigin"),
        "aligned_warp_count": data.get("alignedWarpCount"),
        "unaligned_warp_count": data.get("unalignedWarpCount"),
        "event_counts": counts,
        "timelines": list(timelines.values()),
        "matched_warp_count": matched,
        "observations": observations,
        "largest_aligned_finish_spreads": spreads[:TOP],
    }
