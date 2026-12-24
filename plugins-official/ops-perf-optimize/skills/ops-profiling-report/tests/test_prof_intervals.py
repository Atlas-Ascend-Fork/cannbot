# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Clock-local, forensic pipeline queries without a profiler."""

import gzip
import json
import sqlite3
import struct

import pipeline_metrics
import pytest
from prof_intervals import query


def trace(tmp_path, events, name="trace.json"):
    path = tmp_path / name
    payload = json.dumps({"traceEvents": events}).encode()
    path.write_bytes(gzip.compress(payload) if path.suffix == ".gz" else payload)
    return path


def event(pid, pipe, start, duration):
    return {
        "name": pipe,
        "ph": "X",
        "ts": start,
        "dur": duration,
        "tid": pipe,
        "pid": pid,
    }


def test_board_clock_scope_and_union_before_limit(tmp_path):
    path = trace(
        tmp_path,
        [
            event("core0.cubecore", "CUBE", 3, 1),
            event("core0.cubecore", "MTE2", 0, 6),
            event("core0.veccore0", "VECTOR", 4, 2),
            event("core0.veccore0", "VECTOR", 3, 2),
            event("core0.veccore0", "VECTOR", 8, 1),
            event("core0.veccore0", "MTE3", 1, 1),
        ],
    )
    result = query(path, after="CUBE")
    assert result["clock_scope"] == "subcore"
    assert result["pipe_channels"] == {"CUBE": 1, "MTE2": 1, "VECTOR": 1, "MTE3": 1}
    lanes = {r["pipeline"]: r for r in result["pipelines"]}
    assert lanes["MTE2"]["after_busy"] == 2
    assert lanes["VECTOR"]["after_busy"] is None
    assert lanes["VECTOR"]["internal_gap_time"] == 2
    assert result["clock_count"] == 2
    limited = query(path, channel="core0.veccore0", limit=1)
    lane = limited["pipelines"][0]
    assert limited["truncated"] and lane["intervals"] == [[3, 6]] and lane["truncated"]
    assert lane["busy_time"] == 4 and lane["interval_count"] == 2
    assert limited["pipe_channels"] == {"VECTOR": 1, "MTE3": 1}
    assert limited["clocks"][0]["vector_union_busy"] == 4
    assert result["overlaps"] == pipeline_metrics.analyze(path, "msopprof")["overlaps"]
    with pytest.raises(ValueError, match="unknown channel"):
        query(path, channel="core9")
    assert json.loads(json.dumps(result)) == result


def test_biu_clock_precision_and_two_vector_tail(tmp_path):
    origin = 280430042031730
    db = tmp_path / "biu"
    with sqlite3.connect(db) as conn:
        conn.execute(
            "CREATE TABLE BiuInstrStatus(group_id,core_type,block_id,instruction,timestamp,duration)"
        )
        conn.executemany(
            "INSERT INTO BiuInstrStatus VALUES(?,?,?,?,?,?)",
            [
                (0, "aic", 0, "CUBE", origin + 0.125, 10),
                (0, "aiv0", 0, "VEC", origin + 9.125, 3),
                (0, "aiv1", 0, "VEC", origin + 11.5, 3),
                (1, "aiv0", 1, "VEC", origin + 100, 2),
            ],
        )
    old = db.read_bytes()
    r = query(db, channel="Group0", after="CUBE")
    assert db.read_bytes() == old and list(tmp_path.iterdir()) == [db]
    assert r["kind"] == "msprof" and r["groups"] == [0]
    assert r["time_unit"] == "syscnt" and r["time_origin"] == f"{origin}.125"
    assert r["clocks"] == [
        {
            "clock": "Group0",
            "vector_union_busy": 5.375,
            "after_pipeline": "CUBE",
            "after_end": 10,
            "vector_union_after": 4.375,
        }
    ]
    assert [p["after_busy"] for p in r["pipelines"]] == [0, 2, 3]
    assert r["overlaps"][0]["intersection"] == 1
    assert r["overlaps"][0]["left_uncovered"] == 9
    r = query(db, window=(str(origin), str(origin + 13)), after="CUBE")
    assert (r["outside_window"], r["crossing_window"]) == (1, 1)
    assert r["status"] == "incomplete" and r["clocks"][0]["vector_union_after"] == 2
    assert (
        query(db, channel="Group1", after="CUBE")["clocks"][0]["vector_union_after"]
        is None
    )


def biu_cube_metadata():
    return [
        {"ph": "M", "pid": 0, "name": "process_name", "args": {"name": "Biu Perf"}},
        {
            "ph": "M",
            "pid": 0,
            "tid": "CUBE",
            "name": "thread_name",
            "args": {"name": "Group0-aic"},
        },
    ]


@pytest.mark.parametrize("block", [1, 65535])
def test_mismatched_biu_blocks_do_not_align(tmp_path, block):
    path = trace(
        tmp_path,
        [
            *biu_cube_metadata(),
            {
                "ph": "M",
                "pid": 0,
                "tid": "VEC",
                "name": "thread_name",
                "args": {"name": "Group0-aiv0"},
            },
            dict(event(0, "CUBE", 1, 2), args={"Core Type": "aic", "Block Id": 0}),
            dict(event(0, "VEC", 2, 3), args={"Core Type": "aiv0", "Block Id": block}),
        ],
    )
    r = query(path, after="CUBE")
    assert r["status"] == "incomplete" and r["overlaps"] == []
    assert r["pipelines"][1]["after_busy"] is None
    assert r["pipelines"][0]["clock"] != r["pipelines"][1]["clock"]


def test_npusim_vector_interval_union_gzip_shards(tmp_path):
    path = trace(
        tmp_path,
        [
            {
                "pid": 1,
                "ph": "M",
                "name": "process_name",
                "args": {"name": "AIV0_RVECEX"},
            },
            event(1, "a", 0, 3),
        ],
        "trace_core2.json.gz",
    )
    trace(
        tmp_path,
        [
            {
                "pid": 2,
                "ph": "M",
                "name": "process_name",
                "args": {"name": "AIV1_WARP_0"},
            },
            event(2, "b", 2, 4),
        ],
        "trace_core2_1.json.gz",
    )
    r = query(path, channel="core2")
    assert r["kind"] == "npusim" and len(r["evidence"]) == 2
    assert r["clocks"] == [{"clock": "core2", "vector_union_busy": 6}]
    r = query(path, window=("2", "6"))
    assert r["crossing_window"] == 1 and r["event_count"] == 1
    assert not r["performance_eligible"]


def test_npusim_ticks_and_mixed_layout_rejected(tmp_path):
    db = tmp_path / "record.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE ExecutedInstructions(ExecInstrCoreId, CoreTypeId, InstrTypeId,
          ExecInstrTickStart, ExecInstrTickEnd, ExecInstrName);
        INSERT INTO ExecutedInstructions VALUES(1,1,2,10,20,'MMAD'),(1,2,50,12,26,'ADD');
        """)
    r = query(db, after="CUBE")
    assert r["time_unit"] == "ticks" and r["clocks"][0]["vector_union_after"] == 6
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE BiuInstrStatus(block_id)")
    with pytest.raises(ValueError, match="ambiguous"):
        query(db)
    assert query(db, kind="npusim")["kind"] == "npusim"


def test_scan_partial_board_prefix(tmp_path):
    path = tmp_path / "timeline.bin.0"
    original = (
        struct.pack("<HHIHHHH", 3, 1, 8, 5, 0xF003, 17, 0xF001).ljust(8 + 2**21, b"\0")
        + b"xx"
    )
    path.write_bytes(original)
    r = query(path, partial=True)
    assert r["status"] == "incomplete" and not r["performance_eligible"]
    assert r["pipelines"][0]["busy_time"] == 17
    assert r["recovery"]["bytes_excluded"] == 2
    assert path.read_bytes() == original


@pytest.mark.parametrize("window", [("6", "6"), ("NaN", "1"), ("3", "2"), ("a", "b")])
def test_bad_window(tmp_path, window):
    path = trace(tmp_path, [event("core0.veccore0", "MTE3", 1, 3)])
    with pytest.raises(ValueError):
        query(path, window=window)


def test_preserve_decimal_trace_at_window_boundary(tmp_path):
    path = trace(
        tmp_path,
        [
            *biu_cube_metadata(),
            dict(event(0, "CUBE", 0.1, 0.2), args={"Core Type": "aic", "Block Id": 0}),
        ],
    )
    assert query(path, window=("0.1", "0.3"))["event_count"] == 1

    def row(ts):
        return {
            "ph": "X",
            "pid": 0,
            "tid": "CUBE",
            "name": "CUBE",
            "ts": ts,
            "dur": 0.005,
            "args": {"Core Type": "aic", "Block Id": 0},
        }

    events = json.loads(path.read_text())["traceEvents"][:2] + [row("TS1"), row("TS2")]
    path.write_text(
        json.dumps(events)
        .replace('"TS1"', "1700000000000000.010")
        .replace('"TS2"', "1700000000000000.020")
    )
    r = query(path)
    assert r["pipelines"][0]["busy_time"] == pytest.approx(0.010)


def test_unrelated_warp_does_not_align_board_clocks(tmp_path):
    path = trace(
        tmp_path,
        [
            event("core0.cubecore", "CUBE", 3, 1),
            event("core0.veccore0", "VECTOR", 3, 2),
            event(100, "WARP_0", 0, 4),
        ],
    )
    r = query(path, after="CUBE")
    assert r["overlaps"] == []
    assert r["pipelines"][1]["after_busy"] is None


def test_local_group_does_not_hide_aligned_groups(tmp_path):
    db = tmp_path / "biu.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
        CREATE TABLE BiuInstrStatus(group_id,core_type,block_id,instruction,timestamp,duration);
        INSERT INTO BiuInstrStatus VALUES
          (0,'aic',0,'CUBE',0,10),(0,'aiv0',0,'VEC',9,3),
          (1,'aiv0',65535,'VEC',100,1),(1,'aic',1,'CUBE',100,4);
        """)
    r = query(db, after="CUBE")
    assert r["clock_scope"] == "mixed"
    assert [o["intersection"] for o in r["overlaps"]] == [1]
    assert [c["vector_union_after"] for c in r["clocks"]] == [2, None, None]


def test_auto_board_fractional_start_and_duration(tmp_path):
    """A raw OneHot PipeTimeline has numeric fractional microseconds."""
    trace_file = trace(
        tmp_path,
        [
            event("core0.veccore0", "MTE3", 0.8503, 0.0872),
            event("core0.veccore0", "VECTOR", 1.7, 0.2),
        ],
    )
    result = query(trace_file, after="MTE3", window=("0.8503", "1.9"))
    assert result["event_count"] == 2
    assert result["pipelines"][0]["first"] == 0.8503
    assert result["clocks"][0]["vector_union_after"] == pytest.approx(0.2)
