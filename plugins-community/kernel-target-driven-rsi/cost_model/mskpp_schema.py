# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Strict reader for the isolated msKPP 26.1.0 CSV + trace contract."""

from __future__ import annotations

import csv
import json
from math import isfinite
from pathlib import Path

from .graph import DTYPE_BYTES
from .profile import Primitive

from .operations import (
    PAYLOAD_TRANSFERS,
    PIPES,
    REDUCTION_APIS,
    SHAPED_VECTOR_APIS,
    TRANSFERS,
    VECTOR_APIS,
)

SYNC_PIPES = {
    "MTE1": ("MTE1", 0),
    "MTE2": ("MTE2", 1),
    "MTE3": ("MTE3", 2),
    "Fixpipe": ("FIX", 3),
    "Cube": ("M", 4),
    "Vector": ("V", 5),
}

INSTRUCTION = {
    **{op: (api.upper(), "PIPE-V", 5) for op, (api, _) in VECTOR_APIS.items()},
    **{op: (api.upper(), "PIPE-V", 5) for op, api in REDUCTION_APIS.items()},
    **{op: (op, "PIPE-V", 5) for op in SHAPED_VECTOR_APIS},
    **{
        op: (
            f"MOV-{op.replace('->', '_TO_')}",
            f"PIPE-{SYNC_PIPES[pipe][0]}",
            SYNC_PIPES[pipe][1],
        )
        for op, pipe in TRANSFERS.items()
    },
    "MMAD": ("MMAD", "PIPE-M", SYNC_PIPES[PIPES["MMAD"]][1]),
}
RAW_NAMES = ("Instruction_statistic.csv", "Pipe_statistic.csv", "trace.json")


def _matches_csv_layout(rows, header, count):
    if not rows or rows[0] != header:
        return False
    return not (
        len(rows) != count + 1 or any((len(row) != len(header) for row in rows))
    )


def _rows(path: Path, header, count):
    with path.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream, strict=True))
    if not _matches_csv_layout(rows, header, count):
        raise ValueError(f"{path.name}: unrecognized schema or non-isolated row set")
    by_name = {row[0]: row[1:] for row in rows[1:]}
    if len(by_name) != count:
        raise ValueError(f"{path.name}: duplicate rows")
    return by_name


def _has_valid_instruction_timing(duration, cycles, size, amount):
    if not isfinite(duration) or duration <= 0:
        return False
    return not (cycles <= 0 or int(size) != amount)


def _verify_isolated_trace(directory, amount_col, name, tid, cycles, amount, duration):
    trace = json.loads((directory / RAW_NAMES[2]).read_text(encoding="utf-8"))
    events = trace["traceEvents"]
    if trace["displayTimeUnit"] != "ns" or any(
        event.get("ph") not in {"M", "X"} for event in events
    ):
        raise ValueError("unrecognized trace schema")
    data = [event for event in events if event["ph"] == "X"]
    if len(data) != 1:
        raise ValueError(
            f"expected exactly one executed instruction, found {len(data)}"
        )
    event = data[0]
    if (
        event["name"],
        event["pid"],
        event["tid"],
        event["args"]["Cycle"],
        event["args"][amount_col],
    ) != (name, 0, tid, cycles, amount):
        raise ValueError("trace counters or pipe disagree with isolated CSV")
    if not isfinite(event["dur"]) or abs(event["dur"] - duration) > 0.000051:
        raise ValueError("trace duration disagrees with rounded microseconds in CSV")
    # The trace export display unit differs from the data unit: arch.cal_duration
    # emits microseconds, also used in the labeled CSV column.


def read_isolated(directory: Path, key: Primitive) -> tuple[float, int]:
    op = PAYLOAD_TRANSFERS.get(key.op, key.op)
    name, pipe, tid = INSTRUCTION[op]
    transfer = op in TRANSFERS
    amount_col = "Size(B)" if transfer else "Ops"
    amount = key.elements * (DTYPE_BYTES[key.dtype] if transfer else 1)
    if key.op in REDUCTION_APIS:
        amount = key.dimensions[0]
    elif key.op == "VMRGSORT":
        amount = key.elements * (8 // DTYPE_BYTES[key.dtype])
    instruction = _rows(
        directory / RAW_NAMES[0],
        ["Instruction", "Duration(us)", "Cycle", amount_col],
        1,
    )
    pipes = _rows(
        directory / RAW_NAMES[1], ["Pipe", "Duration(us)", "Cycle", "Size(B)", "Ops"], 2
    )
    if set(instruction) != {name} or set(pipes) != {pipe, "Total"}:
        raise ValueError("unexpected instruction or pipe in isolated scenario")
    us, cycles, size = instruction[name]
    duration, cycles = float(us), int(cycles)
    if not _has_valid_instruction_timing(duration, cycles, size, amount):
        raise ValueError("invalid duration, cycles or instruction size")
    amount_index = 2 if transfer else 3
    other_index = 3 if transfer else 2
    for row, expected_other in ((pipes[pipe], "-"), (pipes["Total"], "0")):
        if (
            int(row[1]) != cycles
            or int(row[amount_index]) != amount
            or row[other_index] != expected_other
        ):
            raise ValueError("pipe counters disagree with isolated instruction")
    if float(pipes[pipe][0]) != duration:
        raise ValueError("pipe duration disagrees with isolated instruction")

    # A single aggregate row is insufficient: repeated instructions may be
    # merged into it. Trace cardinality and counters prove isolation.
    _verify_isolated_trace(directory, amount_col, name, tid, cycles, amount, duration)
    return duration, cycles


def _has_valid_cycle_times(cycle_us, total_us):
    if not isfinite(cycle_us) or cycle_us <= 0:
        return False
    return bool(isfinite(total_us)) and (not total_us <= 0)


def read_sync_pair(
    directory: Path, key: Primitive, cycle_us: float
) -> tuple[float, int]:
    """Read the scheduler's isolated flag handoff from its total duration."""
    src, dst = (SYNC_PIPES[name] for name in key.path.split("->"))
    _rows(directory / RAW_NAMES[0], ["Instruction"], 0)
    pipes = _rows(
        directory / RAW_NAMES[1], ["Pipe", "Duration(us)", "Cycle", "Size(B)", "Ops"], 1
    )
    total_us, *counters = pipes["Total"]
    if [int(value) for value in counters] != [0, 0, 0]:
        raise ValueError("non-sync work in isolated flag scenario")
    total_us = float(total_us)
    if not _has_valid_cycle_times(cycle_us, total_us):
        raise ValueError("invalid simulator clock or duration")
    cycles = round(total_us / cycle_us)
    if abs(total_us - cycles * cycle_us) > 0.000051:
        raise ValueError("flag scenario total is inconsistent with simulator clock")

    trace = json.loads((directory / RAW_NAMES[2]).read_text(encoding="utf-8"))
    events = trace["traceEvents"]
    if trace["displayTimeUnit"] != "ns" or any(
        event.get("ph") not in {"M", "X"} for event in events
    ):
        raise ValueError("unrecognized sync trace schema")
    data = [event for event in events if event["ph"] == "X"]
    detail = f"PIPE:{src[0]},TRIGGERPIPE:{dst[0]},FLAGID:0"
    actual = sorted(
        (
            event["name"],
            event["pid"],
            event["tid"],
            event["id"],
            event["args"]["Detail"],
            event["args"]["Task Type"],
            event["args"]["Cycle"],
        )
        for event in data
    )
    expected = [
        ("SET_FLAG", 0, src[1], 0, detail, "SET_FLAG", 1),
        ("WAIT_FLAG", 0, dst[1], 0, detail, "WAIT_FLAG", 1),
    ]
    if actual != expected or cycles != 2:
        raise ValueError("unexpected flag pair or sync scheduling semantics")
    # Trace durations include visualization adjustments. The isolated
    # scheduler makespan gives one pair cost; waits on producer work are
    # already represented by dependency edges in CostModel.
    return cycles * cycle_us, cycles


def _has_valid_sync_timing(counters, cycle_us, total_us):
    if any((int(count) != 0 for count in counters)):
        return False
    if not isfinite(cycle_us) or cycle_us <= 0:
        return False
    return bool(isfinite(total_us)) and (not total_us <= 0)


def _rendezvous_trace_events(directory, key):
    trace = json.loads((directory / RAW_NAMES[2]).read_text(encoding="utf-8"))
    events = trace["traceEvents"]
    if trace["displayTimeUnit"] != "ns" or any(
        event.get("ph") not in {"M", "X"} for event in events
    ):
        raise ValueError("unrecognized rendezvous trace")
    cores = {
        event["pid"]: event["args"]["name"]
        for event in events
        if event["name"] == "process_name"
    }
    if (
        set(cores.values()) != {f"aiv{core}" for core in range(key.elements)}
        or len(cores) != key.elements
    ):
        raise ValueError("unexpected rendezvous core set")
    actual = sorted(
        (
            event["name"],
            cores[event["pid"]],
            event["tid"],
            event["id"],
            event["args"]["Detail"],
            event["args"]["Task Type"],
            event["args"]["Cycle"],
        )
        for event in events
        if event["ph"] == "X"
    )
    return actual


def _expected_rendezvous_events(key):
    expected = []
    for core in range(1, key.elements):
        arrival = f"PIPE:aiv{core}_MTE3,TRIGGERPIPE:aiv0_MTE2,FLAGID:0"
        release = f"PIPE:aiv0_MTE2,TRIGGERPIPE:aiv{core}_MTE2,FLAGID:1"
        expected.extend(
            (
                ("SET_FLAG", f"aiv{core}", 2, 0, arrival, "SET_FLAG", 1),
                ("WAIT_FLAG", "aiv0", 1, 0, arrival, "WAIT_FLAG", 1),
                ("SET_FLAG", "aiv0", 1, 1, release, "SET_FLAG", 1),
                ("WAIT_FLAG", f"aiv{core}", 1, 1, release, "WAIT_FLAG", 1),
            )
        )
    return expected


def read_rendezvous(
    directory: Path, key: Primitive, cycle_us: float
) -> tuple[float, int]:
    _rows(directory / RAW_NAMES[0], ["Instruction"], 0)
    pipes = _rows(
        directory / RAW_NAMES[1], ["Pipe", "Duration(us)", "Cycle", "Size(B)", "Ops"], 1
    )
    total_us, *counters = pipes["Total"]
    total_us = float(total_us)
    if not _has_valid_sync_timing(counters, cycle_us, total_us):
        raise ValueError("invalid isolated rendezvous totals")

    actual = _rendezvous_trace_events(directory, key)
    expected = _expected_rendezvous_events(key)
    cycles = round(total_us / cycle_us)
    if (
        actual != sorted(expected)
        or cycles <= 0
        or abs(total_us - cycles * cycle_us) > 0.000051
    ):
        raise ValueError(
            "rendezvous flag set or clock is inconsistent with isolated trace"
        )
    return cycles * cycle_us, cycles
