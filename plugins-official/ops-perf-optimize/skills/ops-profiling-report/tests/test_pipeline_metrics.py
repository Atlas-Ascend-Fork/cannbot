# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline fixtures matching BiProf, prof_demo, msopprof and Chip6 BIU."""

import gzip
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from pipeline_metrics import analyze, main
from render_pipeline_trace import tool_trace


def event(pid, tid, name, start, duration, **attrs):
    return dict(pid=pid, tid=tid, name=name, ts=start, dur=duration, args=attrs, ph="X")


def meta(pid, label, tid=None):
    return dict(
        pid=pid,
        tid=tid,
        name="thread_name" if tid is not None else "process_name",
        ph="M",
        args={"name": label},
    )


def trace(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dict(traceEvents=events, displayTimeUnit="ns")).encode()
    path.write_bytes(gzip.compress(payload) if path.suffix == ".gz" else payload)
    return path


def db(path, rows):
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE ExecutedInstructions(
        ExecInstrCoreId,CoreTypeId,InstrTypeId,ExecInstrTickStart,ExecInstrTickEnd,ExecInstrName,
        SourceInstrAddr,ExtendParams)""")
        conn.executemany(
            "INSERT INTO ExecutedInstructions VALUES (?,?,?,?,?,?,?,?)", rows
        )
    return path


def test_mixed_overlap_keeps_core_subcore_and_event_clocks(tmp_path):
    attrs = json.dumps(dict(warp_id=2, sch_id=1, exec_mask=0b111, prdct_mask=0b101))
    path = db(
        tmp_path / "x?.db",
        [
            (3, 1, 2, 10, 20, "MMAD", 1, None),
            (3, 1, 2, 5, 12, "MMAD", 1, None),
            (3, 1, 4, 15, 25, "LOAD", 2, None),
            (3, 1, 4, 5, 15, "WAIT_FLAG", 3, None),
            (3, 1, 4, 4, 9, "NOP", 3, '{"is_duration_excluded":true}'),
            (3, 2, 55, 1, 100, "VF_SIMT", 4, None),
            (3, 2, 50, 0, 10, "SIMT_ADD", 16, attrs),
            (3, 2, 54, 7, 15, "RV_LD", 20, None),
            (3, 2, 50, 22, 22, "RV_ADD", 20, None),
            (5, 3, 50, 6, 14, "RV_ADD", 20, None),
        ],
    )
    contents = path.read_bytes()
    report = analyze(path)
    assert contents == path.read_bytes()
    assert report["source"] == "Simulation"
    assert report["cores"] == [3, 5] and report["time_unit"] == "ticks"
    assert report["marker_counts"] == {"synchronization": 1, "excluded": 1}
    assert report["zero_duration_events_excluded"] == 1
    assert len(report["overlaps"]) == 2
    transfer, mixed = report["overlaps"]
    assert (transfer["left"], transfer["right"]) == ("AIC.CUBE", "AIC.MTE2")
    assert (transfer["left_busy"], transfer["right_busy"]) == (15, 10)
    assert transfer["left_coverage"] == pytest.approx(1 / 3)
    assert transfer["right_coverage"] == 0.5 and transfer["overlap_ratio"] == 0.25
    assert (transfer["left_uncovered"], transfer["right_uncovered"]) == (10, 5)
    assert (mixed["right"], mixed["intersection"], mixed["union"]) == (
        "AIV0.VECTOR",
        10,
        20,
    )
    warp = next(row for row in report["pipelines"] if row["pipeline"] == "WARP_2")
    sample = warp["samples"][0]
    assert (
        sample["pc"],
        sample["warp_id"],
        sample["sch_id"],
        sample["active_threads"],
    ) == ("0x10", 2, 1, 2)
    assert (sample["exec_mask"], sample["prdct_mask"]) == (7, 5)
    assert json.loads(json.dumps(report, allow_nan=False)) == report


@pytest.mark.parametrize(
    "rows",
    [[], [(1, 1, 2, 10, 5, "MMAD", 3, None)], [(1, 1, 77, 0, 2, "new", 3, None)]],
)
def test_bad_or_empty_db_does_not_supply_metrics(tmp_path, rows):
    with pytest.raises(ValueError):
        analyze(db(tmp_path / "bad.db", rows))


def test_npu_trace_parts_are_a_single_view(tmp_path):
    first = trace(
        tmp_path / "trace_core2.json.gz",
        [
            meta(1, "AIV0_MTE2 (mte2_instr)"),
            meta(2, "AIV0_SIMT_INSTR_WARP00"),
            meta(3, "AIV0_BUBBLES"),
            event(1, 1, "LOAD", 12, 1),
            event(3, 1, "BUBBLE", 10, 90),
            event(1, 3, "TICK_START_EVENT", 0, 0),
        ],
    )
    last = trace(
        tmp_path / "trace_core2_1.json",
        [
            meta(2, "AIV0_SIMT_INSTR_WARP00"),
            dict(event(2, 1, "SIMT_ADD", 12, 1, pc="0x0"), ph="i"),
            meta(4, "AIV0_WARP7 (simt_instr)"),
            event(4, 0, "SIMT_SUB", 18, 4),
        ],
    )
    trace(tmp_path / "trace_core2_smart_pipe.json", [event(1, 0, "LOAD", 0, 999)])
    trace(tmp_path / "trace_core20.json", [event(1, 0, "LOAD", 0, 999)])
    r = analyze(last)
    assert r["event_count"] == 3 and r["instant_events"] == 1
    assert r["overlaps"][0]["intersection"] == 1
    assert r["overlaps"][0]["right_busy"] == 5
    assert [Path(ref["path"]) for ref in r["evidence"]] == [first, last]
    assert r["time_unit"] == "us"
    args = SimpleNamespace(
        trace=first, tool="npusim", pid=None, source="Simulation", time_unit="us"
    )
    _, names, lanes, metrics = tool_trace(args, [first, last])
    assert len(lanes) == 3 and "core2.AIV0_WARP_0" in names.values()
    assert metrics["overlaps"] == r["overlaps"]
    last.rename(tmp_path / "trace_core2_2.json")
    with pytest.raises(ValueError, match="missing trace shard"):
        analyze(first)


def test_board_local_clock_excludes_warp_replay_and_marks(tmp_path):
    pid = "core0.veccore0"
    path = trace(
        tmp_path / "trace.json",
        [
            event(pid, "MTE2", "MTE2", 3, 2),
            event(pid, "MTE2", "MarkStamp1", 0, 1),
            event(pid, "MTE2", "Region1", 0, 200),
            event(pid, "VECTOR", "VF_SIMT", 4, 5, pc_addr="0xfa", code="foo.asc:6"),
            event("warp.core0.veccore0", "VECTOR", "Warp", 0, 15, warp_id=0),
            event("core0.cubecore", "CUBE", "MMAD", 3, 4),
        ],
    )
    r = analyze(path, "msopprof")
    assert r["source"] == "Board" and r["clock_scope"] == "subcore"
    assert r["marker_counts"] == {"warp_replay": 1, "checkpoint": 2}
    assert len(r["overlaps"]) == 1 and r["overlaps"][0]["intersection"] == 1
    assert r["pipelines"][1]["samples"][0]["pc"] == "0xfa"
    args = SimpleNamespace(
        trace=path, tool="msopprof", pid=None, source="Board", time_unit="us"
    )
    with pytest.raises(ValueError, match="independent clocks"):
        tool_trace(args, [path])
    args.pid = pid
    assert len(tool_trace(args, [path])[2]) == 2


def test_msopprof_simulator_ambiguous_track_ids_and_masks(tmp_path):
    path = trace(
        tmp_path / "simulator" / "core16.veccore0" / "trace.json",
        [
            meta(0, "PUSHQ"),
            meta(0, "WARP_0"),
            event(0, 1, "VF_SIMT", 0, 40, detail='{"instr_type":"PUSHQ"}'),
            event(
                0,
                2,
                "SIMT_LDG",
                3,
                4,
                pc_addr="0x5",
                detail='{"warp_id":0,"sch_id":1,"instr_type":"RVECEX","exec_mask":1,"prdct_mask":0}',
            ),
        ],
    )
    r = analyze(path, "msopprof")
    assert r["source"] == "Simulation"
    assert [row["pipeline"] for row in r["pipelines"]] == ["PUSHQ", "WARP_0"]
    assert r["pipelines"][1]["samples"][0]["active_threads"] == 0
    assert r["overlaps"] == []


def test_biu_db_preserves_closed_intervals_and_flags_open_tail(tmp_path):
    path = tmp_path / "biu_perf.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
          CREATE TABLE BiuInstrStatus(group_id, core_type, block_id, instruction, timestamp, duration, checkpoint_info);
          INSERT INTO BiuInstrStatus VALUES
          (2,'aic',0,'CUBE',100,6,NULL),(2,'aiv0',0,'VEC',102,5,NULL),
          (2,'aic',0,'CUBE',100,0,0),(4,'aiv0',0,'VEC',102,3,NULL);
          CREATE TABLE OriBiuData(group_id, core_type, ctrl_type, events);
          INSERT INTO OriBiuData VALUES (2,'aic',15,4),(2,'aic',15,0),(4,'aiv0',15,2);
        """)
    r = analyze(path, "msprof")
    assert r["status"] == "incomplete" and "Group4-aiv0" in r["limitations"][0]
    assert r["time_unit"] == "syscnt" and r["groups"] == [2, 4]
    assert r["marker_counts"] == {"checkpoint": 1}
    assert len(r["overlaps"]) == 1 and r["overlaps"][0]["intersection"] == 4
    assert r["overlaps"][0]["group"] == 2


def test_biu_trace_common_clock_only_with_block_and_group(tmp_path):
    pid = 9
    events = [
        meta(pid, "Biu Perf"),
        meta(pid, "Group0-aic", 0),
        meta(pid, "Group0-aiv0", 1),
        event(
            pid,
            0,
            "CUBE",
            "1797261183592895.871",
            0.002,
            **{"Core Type": "aic", "Block Id": 0},
        ),
        event(
            pid,
            1,
            "VEC",
            "1797261183592895.872",
            0.003,
            **{"Core Type": "aiv0", "Block Id": 0},
        ),
    ]
    path = trace(tmp_path / "msprof_000.json", events)
    r = analyze(path, "msprof")
    assert r["overlaps"][0]["intersection"] == pytest.approx(0.001)
    r = analyze(path, "msprof", window=["1797261183592895.870", "1797261183592895.874"])
    assert r["crossing_window"] == 1 and r["status"] == "incomplete"
    assert r["overlaps"] == []
    events[-1]["args"]["Block Id"] = 65535
    r = analyze(trace(path, events), "msprof")
    assert r["status"] == "incomplete" and r["overlaps"] == []
    events[-1]["dur"] = events[-2]["dur"] = 0
    r = analyze(trace(path, events), "msprof")
    assert r["status"] == "incomplete" and r["pipelines"] == []


def test_cli_cannot_replace_inputs(tmp_path):
    path = trace(tmp_path / "x.json", [meta(1, "AIC_CUBE"), event(1, 1, "MMAD", 1, 2)])
    original = path.read_bytes()
    out = tmp_path / "metrics.json"
    assert main(["--input", str(path), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["status"] == "available"
    with pytest.raises(SystemExit):
        main(["--input", str(path), "--out", str(path)])
    assert original == path.read_bytes()


def test_markers_alone_cannot_establish_pipeline_coverage(tmp_path):
    path = trace(
        tmp_path / "trace.json",
        [
            event("warp.core1.veccore1", "VECTOR", "VF", 0, 6, warp_id=0),
            event("core1.veccore1", "VECTOR", "Region0", 0, 9),
            event("TURN", "VECTOR", "TURN", 0, 8),
        ],
    )
    result = analyze(path, "msopprof")
    assert result["status"] == "incomplete"
    assert result["marker_counts"] == {"warp_replay": 1, "checkpoint": 1}
    assert result["pipelines"] == []


def test_render_all_shards_and_keep_originals(tmp_path):
    head = trace(
        tmp_path / "trace_core3.json.gz",
        [meta(0, "AIC_CUBE"), event(0, 0, "MMAD", 1, 2)],
    )
    tail = trace(
        tmp_path / "trace_core3_1.json",
        [meta(1, "AIC_MTE1"), event(1, 0, "LOAD", 2, 2)],
    )
    out = tmp_path / "render"
    script = Path(__file__).resolve().parents[1] / "scripts/render_pipeline_trace.py"
    subprocess.run(
        [
            sys.executable,
            "-B",
            str(script),
            "--trace",
            str(head),
            "--output",
            str(out),
            "--tool",
            "npusim",
            "--title",
            "Shards",
            "--time-unit",
            "us",
            "--source",
            "Simulation",
        ],
        check=True,
    )
    assert (out / "trace_original.json.gz").read_bytes() == head.read_bytes()
    assert (out / "trace_original_1.json").read_bytes() == tail.read_bytes()
    stats = json.loads((out / "pipeline_stats.json").read_bytes())
    assert stats["metrics"]["overlaps"][0]["intersection"] == 1
    assert "50.00%" in (out / "pipeline_analysis.md").read_text()


def test_legacy_flags_pair_by_pid_tid_name_id(tmp_path):
    def flag(phase, name, stamp, tid="MTE2", index="0"):
        return dict(
            ph=phase, pid="core0.veccore0", tid=tid, name=name, ts=stamp, id=index
        )

    path = trace(
        tmp_path / "simulator" / "trace.json",
        [
            event("core0.veccore0", "MTE2", "LOAD", 1, 2),
            flag("B", "SET_FLAG", 1),
            flag("B", "WAIT_FLAG", 2),
            flag("B", "WAIT_FLAG", 3, "VECTOR"),
            flag("E", "SET_FLAG", 6),
            flag("E", "WAIT_FLAG", 9),
            flag("E", "WAIT_FLAG", 10, "VECTOR"),
            flag("B", "SET_FLAG", 12, index="1"),
        ],
    )
    report = analyze(path, "msopprof")
    assert report["status"] == "incomplete"
    assert report["event_count"] == 1 and report["pipelines"][0]["busy_time"] == 2
    assert report["synchronization_counts"] == {"SET_FLAG": 1, "WAIT_FLAG": 2}
    assert [m["dur"] for m in report["marker_samples"]] == [5, 7, 7]


def test_board_pipeline_publication_is_checked_and_does_not_supply_timing(tmp_path):
    import profile_report

    src = trace(
        tmp_path / "trace.json",
        [
            event("core0.veccore0", "MTE2", "MTE2", 1, 6),
            event("core0.veccore0", "VECTOR", "VECTOR", 4, 5),
        ],
    )
    cmd = ["--input", str(src), "--kind", "msopprof", "--case-id", "vector"]
    child = tmp_path / "child"
    assert main(cmd + ["--report-dir", str(child)]) == 0
    f = child / "profile-report.json"
    merged = profile_report.consolidate([f], tmp_path / "merged")
    assert not merged["measurements"] and not merged["invocations"]
    assert merged["children"][0]["validation"] == "raw_verified"
    value = json.loads(f.read_text())
    value["diagnostics"]["overlaps"][0]["intersection"] += 1
    f.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="pipeline analysis"):
        profile_report.consolidate([f], tmp_path / "bad")
    assert main(cmd + ["--report-dir", str(tmp_path / "partial"), "--partial"]) == 2


def test_board_fragment_excludes_trailer_and_incomplete_ranges(tmp_path):
    import struct

    src = tmp_path / "timeline.bin.0"
    records = [(1, 0xF003), (10, 0xF001)]
    records.extend((2, n) for n in range(0xD88, 0xE00, 0x11))
    records.insert(4, (2, 0xF000))  # BIU state inside the DFX trailer
    records.append((99, 0xF000))
    data = b"".join(struct.pack("<HH", *r) for r in records)
    src.write_bytes(struct.pack("<HHI", 4, 1, len(data)) + data.ljust(2**21, b"\0"))
    x = analyze(src, "msopprof")
    assert x["status"] == "incomplete" and x["event_count"] == 1
    assert x["pipelines"][0]["busy_time"] == 10 and x["time_unit"] == "cycles"
    assert x["clock_scope"] == "subcore"
    (tmp_path / "timeline.bin.2").write_bytes(b"")
    with pytest.raises(ValueError, match="fragment"):
        analyze(src, "msopprof")
