# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Convert an OpModel cycle service trace to standard Chrome Trace JSON."""

import argparse
from decimal import Decimal
import json
from pathlib import Path
import re

if __name__ == "__main__" and not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from swimlane_core.model import ENGINES
from swimlane_core.plan import atomic_write, dumped
from swimlane_core.trace import reject_duplicate_keys
from swimlane_core.timebase import freq, json_number, number, perfetto_duration

MODEL_CORE = re.compile(r"g(\d+):(AIC|AIV):(\d+)\Z")


def model_engine(name):
    return ENGINES.get(name.upper(), name.upper())


def read_source(path):
    with open(path, encoding="utf-8-sig") as source:
        return json.load(
            source, parse_float=Decimal, object_pairs_hook=reject_duplicate_keys
        )


def _trace_processes(src):
    names = {}
    for e in src:
        key = e.get("pid")
        if (
            e.get("ph") != "X"
            or not isinstance(key, str)
            or not MODEL_CORE.fullmatch(key)
        ):
            raise ValueError(
                f"{key}: expected an OpModel X service with group:unit:lane identity"
            )
        g, unit, lane = MODEL_CORE.fullmatch(key).groups()
        names[key] = (unit, int(g), int(lane))
    ids = {}
    for unit in ("AIC", "AIV"):
        for i, key in enumerate(
            sorted((k for k, v in names.items() if v[0] == unit), key=names.get)
        ):
            ids[key] = f"{unit}{i}"
    return names, ids


def model_entries(raw, template, revision, assignment=None):
    if raw.get("timestamp_unit") not in ("cycle", "cycles"):
        raise ValueError("OpModel trace must declare timestamp_unit=cycles")
    mhz = freq(raw.get("clock_ghz"), "clock_ghz") * 1000
    src = raw["traceEvents"]
    names, ids = _trace_processes(src)

    assigned = {
        (row["owner"], row["role"], row["lane"], row["tile"])
        for row in assignment or []
    }
    rows = []
    for index, e in enumerate(src, 1):
        key = f"E{index:04}"
        start = number(e["ts"], f"{key}.ts")
        duration = number(e["dur"], f"{key}.dur", positive=True)
        pid = e["pid"]
        if pid not in ids or pid not in names:
            raise ValueError(f"unknown trace process {pid}")
        core = ids.get(pid)
        unit, group, lane = names.get(pid)

        row = dict(
            core=core,
            id=key,
            start=start,
            duration=duration,
            engine=model_engine(e["tid"]),
            reference=f"{template}/{revision}/{key}",
            original=e,
            model_group=group,
        )
        if assignment is not None:
            tile = e.get("args", {}).get("group")
            role = "cube" if unit == "AIC" else "vector"
            if (group, role, lane, tile) not in assigned:
                raise ValueError(
                    f"{key}: no assignment for {e['pid']} and workload group {tile!r}"
                )
            row["tile"] = tile
        rows.append(row)
    return mhz, rows


def _trace_slice(row, mhz, pid, tid, template, revision):
    e, core, engine = row["original"], row["core"], row["engine"]

    start = row["start"] / mhz
    end = (row["start"] + row["duration"]) / mhz
    duration = perfetto_duration(start, end)
    args = dict(
        core=core,
        model_core=e["pid"],
        model_engine=e["tid"],
        model_group=row["model_group"],
        engine=engine,
        model_args=e.get("args", {}),
        model_category=e.get("cat"),
        template_id=template,
        revision=revision,
        event_id=row["id"],
        reference=row["reference"],
        start_cycles=row["start"],
        duration_cycles=row["duration"],
        reference_frequency_mhz=mhz,
        source="OpModel theoretical schedule",
        evidence="analytical",
        original_duration_us=json_number(end - start),
    )
    if "tile" in row:
        args["tile"] = row["tile"]
    return dict(
        ph="X",
        name=e["name"],
        cat="opmodel.service",
        ts=json_number(start),
        dur=json_number(duration),
        pid=pid,
        tid=tid,
        args=args,
    )


def convert(raw, template, revision, assignment=None):
    mhz, rows = model_entries(raw, template, revision, assignment)
    cores = sorted({r["core"] for r in rows}, key=lambda c: (c[:3], int(c[3:])))
    pids = {core: i for i, core in enumerate(cores, 1)}
    tracks = {}
    meta, slices = [], []
    for core in cores:
        model_core = next(r["original"]["pid"] for r in rows if r["core"] == core)
        meta.append(
            dict(
                ph="M",
                name="process_name",
                pid=pids[core],
                tid=0,
                args=dict(name=core, model_core=model_core),
            )
        )
    for row in rows:
        core, engine = row["core"], row["engine"]
        pid = pids[core]
        key = (core, engine)
        if key not in tracks:
            tid = tracks[key] = len(tracks) + 1
            meta.append(
                dict(
                    ph="M", name="thread_name", pid=pid, tid=tid, args=dict(name=engine)
                )
            )
        slices.append(_trace_slice(row, mhz, pid, tracks.get(key), template, revision))

    return dict(
        traceEvents=meta + sorted(slices, key=lambda e: (e["ts"], e["tid"])),
        otherData=dict(
            id=template,
            revision=revision,
            scenario="opmodel",
            clock="estimated_cycles",
            reference_frequency_mhz=mhz,
            physical_mapping="display aliases sorted by model group and lane",
            evidence="uncalibrated theoretical model; no dependency flow in source",
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--template", default="OpModel")
    parser.add_argument("--revision", default="R01")
    parser.add_argument(
        "--assignment", type=Path, help="check assignment.json and retain global M tile"
    )
    args = parser.parse_args()
    try:
        if args.out.resolve() in {
            path.resolve() for path in (args.source, args.assignment) if path
        }:
            raise ValueError("inputs and output must be distinct")
        assignment = read_source(args.assignment) if args.assignment else None
        trace = convert(
            read_source(args.source), args.template, args.revision, assignment
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(args.out, dumped(trace))
    except (ValueError, KeyError, OSError, TypeError) as exc:
        parser.exit(2, f"OpModel trace error: {exc}\n")


if __name__ == "__main__":
    main()
