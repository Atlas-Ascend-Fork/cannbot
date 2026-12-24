# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Integration boundaries shared by the PC, timestamp and simulation views."""

import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
from prof_stats import summarize
from test_prof_cli import ENTRY, _table, call
from test_prof_msop_pc import base, code, instruction
from test_prof_sim_coverage import database
from test_prof_source_counter import COUNTERS, MEAN, SAMPLING, UTIL, create


@pytest.mark.parametrize("command", ["inspect", "compare"])
def test_pc_help(command, tmp_path):
    result = subprocess.run(
        [sys.executable, "-IB", str(ENTRY), command, "--help"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=False,
        timeout=12,
    )
    assert result.returncode == 0, result.stderr
    help_text = " ".join(result.stdout.split())
    assert "multiple PC reports" in help_text and "Compact JSON" in help_text
    assert "visualize_data.bin" in help_text and "summary.db" in help_text
    assert "hotspots and instructions separately per input" in help_text


def test_pc_group_address_and_display(tmp_path):
    capture = tmp_path / "run"
    capture.mkdir()
    base(capture)
    store = instruction("0x1008", 0, 1)
    store.update({"Process Bytes": 40, "Source": "STG R2"})
    obj = capture / "visualize_data.bin"
    obj.write_bytes(code(instruction("0x1000", 7, 3), store))
    data = call(
        tmp_path, "inspect", tmp_path, "--address", "8", "--limit", 1, "--brief"
    )
    assert data["selection"] == {"address": "0x8", "matches": 1}
    assert data["counts"] == 7 and data["active"] == 4
    note = data["preview_note"]
    assert "wait samples" in note and "successful issue samples" in note
    assert "before filtering" in note and "zeros" in note
    assert "ub_bank_conflict" not in note
    (entry,) = data["instructions"]
    assert entry["raw_pc"] == "0x1008" and entry["pc"] == "0x8"
    assert entry["disassembly"] == "STG R2" and entry["counts"] == 0
    direct = call(tmp_path, "inspect", obj, "--address", "0x1008")
    assert direct["pc_kind"] == "absolute" and direct["selection"]["matches"] == 1
    assert "semantics" in direct and "preview_note" not in direct
    assert "pc" in call(tmp_path, "inspect", obj)["objects"][0]["candidate_views"]
    table = _table(
        tmp_path,
        "compare",
        tmp_path,
        "bad-path",
        "--capture",
        "run",
        "--address",
        "0x8",
    )
    assert "STG R2" in table and "failed" in table and "waits=7" in table
    assert "Active=4 mapped_samples=11" in table and "no cycle conversion" in table
    assert "successful issue samples" in table and "unfiltered" in table
    with_extra = capture / "visualize_data_1.bin"
    with_extra.write_bytes(obj.read_bytes())
    assert call(tmp_path, "inspect", tmp_path, "--view", "pc")["status"] == "ambiguous"
    chosen = call(
        tmp_path,
        "inspect",
        tmp_path,
        "--member",
        "run/visualize_data_1.bin",
        "--address",
        "0x8",
    )
    assert chosen["status"] == "partial" and chosen["code_base"] is None
    assert chosen["selection"]["matches"] == 0 and chosen["issues"]


def test_pc_reports_keep_independent_limits_and_totals(tmp_path):
    obj = tmp_path / "visualize_data.bin"
    obj.write_bytes(code(instruction("0x10", 3, 4), instruction("0x20", 2, 1)))
    create(
        tmp_path,
        COUNTERS
        + SAMPLING
        + """
        INSERT INTO SourceCounter VALUES (16,8,128,2,3.125,NULL), (32,0,0,NULL,NULL,0);
        INSERT INTO PcSampling VALUES (16,0,0,0,0,0,0,0,0), (32,9,0,0,0,0,0,0,0);
        CREATE TABLE FieldUnitMap(field_name,unit);
        INSERT INTO FieldUnitMap VALUES ('avg_cache_line_utilization','%');
        """,
    )
    opts = ("compare", obj, tmp_path / "summary.db", "--view", "pc", "--limit", 1)
    ms, npu = call(tmp_path, *opts, "--brief")["runs"]
    assert [ms["counts"], npu["counts"]] == [5, 9]
    assert all(
        len(run[k]) == 1 for run in (ms, npu) for k in ("hotspots", "instructions")
    )
    assert npu["hotspots"][0]["pc"] == "0x20"
    (row,) = npu["instructions"]
    assert row["pc"] == "0x10" and row["counts"] == 0 and row["distribution"] == {}
    assert row["source_counter"][MEAN] == 16 and row["source_counter"][UTIL] == 3.125
    assert npu["source_counter"]["units"][UTIL] == "%"
    assert "0=recorded zero, null=unavailable" in npu["preview_note"]
    assert "original PC" in npu["preview_note"] and "same launch" in npu["preview_note"]
    assert "active_threads/instructions_executed" in npu["preview_note"]
    assert "sample-weighted" in npu["preview_note"].lower()
    assert "successful issue" not in npu["preview_note"]
    table = _table(tmp_path, *opts)
    assert "GM_util(%)" in table and "0x10 0 8 128 16 2 3.125 ?" in table
    assert "UB_peak=" not in table and table.count("successful issue") == 1
    selected = call(tmp_path, *opts, "--address", "0x20", "--brief")["runs"]
    assert [r["counts"] for r in selected] == [5, 9]
    assert selected[1]["instructions"][0]["source_counter"][MEAN] is None
    table = _table(tmp_path, *opts, "--address", "0x20")
    assert "exec>0" in table and "UB_peak=ub_bank_conflict (per-PC maximum)" in table
    assert "sample-weighted" not in table.lower()


def test_pc_missing_sampling_and_conflicting_units(tmp_path):
    obj = tmp_path / "visualize_data.bin"
    obj.write_bytes(code(instruction("0x10"), declared=False))
    create(
        tmp_path,
        COUNTERS
        + """
        INSERT INTO SourceCounter VALUES (16,8,128,NULL,3.125,0);
        CREATE TABLE FieldUnitMap(field_name,unit);
        INSERT INTO FieldUnitMap VALUES ('avg_cache_line_utilization','%'),
            ('avg_cache_line_utilization',NULL), ('active_threads','%'), ('ub_bank_conflict','%');
        """,
    )
    opts = ("inspect", obj, tmp_path / "summary.db", "--view", "pc")
    table = _table(tmp_path, *opts)
    assert "sampling=not_declared waits=? Active=?" in table
    assert "sampling=missing_table waits=?" in table and "GM_util(unknown)" in table
    assert "unit_issues" in table and "0x10 ? 8 128 ? ? 3.125 0" in table
    assert "UB_peak=" not in table and "threads/warp=" not in table
    runs = call(tmp_path, *opts, "--brief")["runs"]
    assert all(run["instructions"][0]["counts"] is None for run in runs)
    assert "0=recorded zero" not in runs[0]["preview_note"]
    assert runs[1]["source_counter"]["units"][UTIL] == "unknown"
    for text in (table, *(r["preview_note"] for r in runs)):
        assert "wait samples" not in text and "successful issue" not in text
        assert "sample-weighted" not in text.lower() and "SIMT mean" not in text


def test_pc_conflicting_launches_have_separate_notes(tmp_path):
    create(
        tmp_path,
        """
        CREATE TABLE PcSampling(address, others, launchId);
        INSERT INTO PcSampling VALUES (16,2,1);
        CREATE TABLE SourceCounter(address, ub_bank_conflict, launchId);
        INSERT INTO SourceCounter VALUES (16,15,2);
        """,
    )
    opts = ("inspect", tmp_path, "--view", "pc")
    result = call(tmp_path, *opts, "--brief")
    assert result["status"] == "ambiguous" and "preview_note" not in result
    sampling, counter = result["tables"]
    assert "wait samples" in sampling["preview_note"]
    assert "wait samples" not in counter["preview_note"]
    table = _table(tmp_path, *opts)
    assert "conflicting launch identities" in table and "same launch" not in table
    assert "UB_peak=" in table and "0x10 ? ? ? ? ? ? 15" in table


def test_table_empty_and_untrusted_instruction_text(tmp_path):
    obj = tmp_path / "visualize_data.bin"
    obj.write_bytes(code())
    assert "empty" in _table(tmp_path, "inspect", obj, "--view", "pc")
    row = instruction("0x10")
    row["Source"] = "X\ud800"
    obj.write_bytes(code(row))
    assert call(tmp_path, "inspect", obj, "--view", "pc")["instruction_count"] == 1
    assert "\\ud800" in _table(tmp_path, "inspect", obj, "--view", "pc")


def test_counter_only_and_mixed_sources(tmp_path):
    db = tmp_path / "summary_123.db"
    with closing(sqlite3.connect(db)) as c:
        c.executescript("""
        CREATE TABLE SourceCounter(address, instructions_executed, active_threads,
            avg_cache_lines_num, avg_cache_line_utilization, ub_bank_conflict);
        INSERT INTO SourceCounter VALUES(12,16,256,NULL,NULL,0);
        """)
    assert (
        "pc" in call(tmp_path, "inspect", db, "--deep")["objects"][0]["candidate_views"]
    )
    table = _table(tmp_path, "inspect", tmp_path, "--address", "0xc")
    assert "0xc ? 16 256 16 ? ? 0" in table
    assert "UB_peak=ub_bank_conflict (per-PC maximum)" in table
    assert "same launch" not in table and "sample-weighted" not in table.lower()
    (tmp_path / "PcSampling.csv").write_text("address,ibuf_empty\n12,20\n")
    assert call(tmp_path, "inspect", tmp_path, "--view", "pc")["candidate_count"] == 2
    item = call(
        tmp_path, "inspect", tmp_path, "--member", "summary_123.db", "--address", 12
    )
    assert item["source_counter"]["rows"] == 1 and item["selection"]["matches"] == 1
    assert item["annotation_issues"]


def test_marker_pair_inferred_and_preview(tmp_path):
    f = tmp_path / "time_stamp_core_9.csv"
    f.write_text(
        "打点标识,Cycle,Cycle间隔,PC指针\n65537,1,1,4\n50,2,1,4\n65538,8,6,8\n"
    )
    assert "markers" in call(tmp_path, "inspect", f)["objects"][0]["candidate_views"]
    d = call(
        tmp_path, "inspect", tmp_path, "--pair", 65537, 65538, "--core", 9, "--brief"
    )
    assert d["records_omitted"] and d["stats"]["median"] == 7
    assert "65537 -> 65538" in _table(
        tmp_path, "inspect", tmp_path, "--pair", 65537, 65538
    )
    n = 2**53 + 1
    exact = summarize([n, n])
    assert all(
        exact[k] == n for k in ("median", "mean", "min", "max", "p25", "p75", "p95")
    )


def test_simulation_overview_selects_record(tmp_path):
    file = database(tmp_path / "record/a.db")
    assert (
        "sim-coverage"
        in call(tmp_path, "inspect", file, "--deep")["objects"][0]["candidate_views"]
    )
    opts = ("--view", "sim-coverage", "--member", "record/a.db", "--core", 1)
    data = call(tmp_path, "inspect", tmp_path, *opts, "--brief")
    assert data["launch_count"] == 1 and data["launches"][0]["member"] == "record/a.db"
    table = _table(tmp_path, "inspect", tmp_path, *opts)
    assert "sim-coverage" in table and "ExecutedInstructions" in table


@pytest.mark.parametrize(
    "opts",
    [
        ("--address", "2", "--view", "pipes"),
        ("--pair", "1", "2", "--view", "pc"),
        ("--address", "1", "--pair", "1", "2"),
        ("--table", "--view", "markers", "--deep"),
        ("--view", "markers", "--member", "item"),
    ],
)
def test_conflicting_views(tmp_path, opts):
    assert call(tmp_path, "inspect", tmp_path, *opts, code=2)["status"] == "failed"
