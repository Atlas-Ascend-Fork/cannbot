# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Original-PC joins, counter units and ambiguity within npu-compute leaves."""

import json
import sqlite3
from contextlib import closing

import pytest
from prof_archive import Archive
from prof_pc import read_pc

COUNTERS = """
    CREATE TABLE SourceCounter(address INTEGER, instructions_executed INTEGER,
        active_threads INTEGER, avg_cache_lines_num REAL, avg_cache_line_utilization REAL,
        ub_bank_conflict INTEGER);
"""
SAMPLING = """
    CREATE TABLE PcSampling(address, ibuf_empty, nop_cycles, scoreboard_not_ready,
        register_bank_conflict, resource_conflict, warp_level_sync,
        divergence_stack_spill, others);
"""
MEAN = "mean_active_threads_per_warp_execution"
UTIL = "avg_cache_line_utilization"


def create(path, sql):
    with closing(sqlite3.connect(path / "summary.db")) as db:
        db.executescript(sql)


def query(path, **kwargs):
    with Archive(path) as archive:
        (leaf,) = archive.leaves
        return read_pc(leaf, "summary.db", **kwargs)


def create_partially_overlapping_counters(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + SAMPLING
        + """
        INSERT INTO SourceCounter VALUES
            (0,16,NULL,NULL,NULL,NULL), (744,1024,32768,1,1,NULL),
            (800,1024,16384,16,0.03125,NULL), (896,128,4096,1,1,NULL);
        INSERT INTO PcSampling VALUES
            (744,0,10,0,0,0,0,0,0), (800,0,0,0,0,0,0,0,0), (904,25,0,0,0,0,0,0,0);
        CREATE TABLE FieldUnitMap(field_name,unit);
        INSERT INTO FieldUnitMap VALUES ('avg_cache_line_utilization',NULL),
            ('active_threads','count'), ('unused','ms');
        """,
    )


def test_union_includes_zero_wait_no_wait_and_sampling_only(tmp_path):
    create_partially_overlapping_counters(tmp_path)
    report = query(tmp_path)
    assert report["provider"] == "npu-compute"
    assert report["status"] == "available"
    assert report["pcs"] == 3 and report["counts"] == 35
    assert report["instruction_count"] == 5
    assert report["instruction_coverage"] == {
        "sampling": 3,
        "source_counter": 4,
        "both": 2,
        "positive_line": 0,
        "disassembly": 0,
    }
    assert report["source_counter"]["producer_units"] == {
        UTIL: None,
        "active_threads": "count",
    }
    assert report["source_counter"]["units"][UTIL] == "ratio"
    assert report["hotspots"][0]["pc"] == "0x388"
    rows = {r["pc"]: r for r in report["instructions"]}
    assert list(rows) == ["0x2e8", "0x320", "0x380", "0x388", "0x0"]
    assert rows["0x2e8"]["source_counter"][MEAN] == 32
    assert rows["0x2e8"]["source_counter"]["avg_cache_lines_num"] == 1
    assert rows["0x320"]["source_counter"][MEAN] == 16
    assert rows["0x320"]["source_counter"]["avg_cache_lines_num"] == 16
    assert rows["0x320"]["source_counter"][UTIL] == 0.03125
    assert rows["0x320"]["counts"] == 0 and rows["0x320"]["distribution"]["others"] == 0
    assert rows["0x380"]["counts"] is rows["0x380"]["distribution"] is None
    assert rows["0x388"]["source_counter"] is None
    assert rows["0x0"]["source_counter"][MEAN] is None
    assert query(tmp_path, limit=3)["instructions"] == list(rows.values())[:3]

    for pc in (0, 744, 800, 896, 904, 905):
        single = query(tmp_path, limit=1, address=pc)
        assert single["selection"] == {
            "address": hex(pc),
            "matches": int(hex(pc) in rows),
        }
        assert single["instructions"] == [
            row for row in rows.values() if row["pc"] == hex(pc)
        ]
        assert single["hotspots"] == [
            row for row in report["hotspots"] if row["pc"] == hex(pc)
        ]
        for key in ("counts", "coverage", "instruction_count", "instruction_coverage"):
            assert single[key] == report[key]


def test_counter_only_and_objdump_line_scope(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + """
        INSERT INTO SourceCounter VALUES (888,256,8192,NULL,NULL,0),
            (904,256,8192,NULL,NULL,15), (912,4,NULL,NULL,NULL,NULL),
            (920,4,NULL,NULL,NULL,NULL);
    """,
    )
    (tmp_path / "objdump.txt").write_text(
        "00000378 <ub_simt_entry>:\n/tmp/ub.asc:20\n  378: LDS.b32\n"
        "/tmp/ub.asc:21\n  388: LDS.b32\n/tmp/ub.asc:0\n  390: END\n"
        "ub.asc:10\n00000398 <next>:\n  398: MOV\n"
    )
    report = query(tmp_path)
    assert report["status"] == "available" and report["table"] == "SourceCounter"
    assert report["sampling_status"] == "missing_table" and "counts" not in report
    assert report["annotation_issues"] == ["missing symbolizer.json"]
    a, b, c, d = report["instructions"]
    assert [r["source_counter"]["ub_bank_conflict"] for r in (a, b)] == [0, 15]
    assert [r["source"][0]["line"] for r in (a, b)] == [20, 21]
    assert a["source_origin"] == "objdump.txt"
    assert a["disassembly"]["function"] == "ub_simt_entry"
    assert "source" not in c and "source" not in d
    assert report["instruction_coverage"]["positive_line"] == 2
    assert all(r["counts"] is None for r in report["instructions"])


def test_negative_nonfinite_zero_and_missing_denominator(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + """
        INSERT INTO SourceCounter VALUES (0,0,0,0,0,0), (4,3,0,NULL,NULL,NULL),
            (8,-1,32,1e999,-0.125,-1), (12,NULL,16,NULL,NULL,0),
            (16,2,-1,2.5,NULL,NULL), (20,1.5,'NA',1,NULL,NULL);
    """,
    )
    report = query(tmp_path)
    json.dumps(report, allow_nan=False)
    assert report["status"] == "partial"
    assert report["source_counter"]["failures"] == {"invalid_values": 3}
    records = {r["pc"]: r["source_counter"] for r in report["instructions"]}
    assert records["0x0"][MEAN] is None and records["0x0"][UTIL] == 0
    assert records["0x4"][MEAN] == 0 and records["0x4"][UTIL] is None
    bad = records["0x8"]
    assert set(bad["invalid_fields"]) == {
        "instructions_executed",
        "avg_cache_lines_num",
        UTIL,
        "ub_bank_conflict",
    }
    assert all(bad[k] is None for k in bad["invalid_fields"])
    assert bad["active_threads"] == 32
    assert records["0x10"]["avg_cache_lines_num"] == 2.5
    assert all(records[k][MEAN] is None for k in ("0x8", "0xc", "0x10", "0x14"))


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("", "unknown"),
        ("INSERT INTO FieldUnitMap VALUES ('avg_cache_line_utilization','%');", "%"),
        (
            "INSERT INTO FieldUnitMap VALUES ('avg_cache_line_utilization','%'), ('avg_cache_line_utilization',NULL);",
            "unknown",
        ),
    ],
)
def test_units_are_reported_without_rescaling(tmp_path, sql, expected):
    create(
        tmp_path,
        """
        CREATE TABLE SourceCounter(address,active_threads,avg_cache_line_utilization);
        INSERT INTO SourceCounter VALUES (0,16,3.125);
        CREATE TABLE FieldUnitMap(field_name,unit);
    """
        + sql,
    )
    report = query(tmp_path)
    assert report["source_counter"]["units"][UTIL] == expected
    row = report["instructions"][0]["source_counter"]
    assert row[UTIL] == 3.125 and row[MEAN] is None
    assert "instructions_executed" in report["source_counter"]["missing_columns"]
    if "NULL" in sql:
        assert report["source_counter"]["unit_issues"]


def test_duplicate_addresses_do_not_suppress_other_table(tmp_path):
    create(
        tmp_path,
        """
        CREATE TABLE SourceCounter(address, instructions_executed);
        INSERT INTO SourceCounter VALUES (16,2), (16,NULL), (32,8), (-1,2), (48,4);
        CREATE TABLE pc_sampling(pc_offset,others);
        INSERT INTO pc_sampling VALUES ('10',3), ('20',4), ('0x20',5), ('30',6);
    """,
    )
    report = query(tmp_path)
    assert report["status"] == "partial" and report["counts"] == 9
    assert report["source_counter"]["failures"] == {
        "duplicate_pc": 1,
        "invalid_pc": 1,
        "no_valid_values": 1,
    }
    rows = {r["pc"]: r for r in report["instructions"]}
    assert rows["0x10"]["source_counter"] is None
    assert rows["0x20"]["counts"] is None
    assert rows["0x30"]["source_counter"]["instructions_executed"] == 4
    assert rows["0x30"]["counts"] == 6


@pytest.mark.parametrize("second", ["(8,5,2)", "(8,5,1),(12,8,2)"])
def test_conflicting_launch_tables_are_read_separately(tmp_path, second):
    create(
        tmp_path,
        f"""
        CREATE TABLE SourceCounter(address, active_threads, "Launch Id");
        INSERT INTO SourceCounter VALUES {second};
        CREATE TABLE PcSampling(address, others, launchId);
        INSERT INTO PcSampling VALUES (8,10,1);
    """,
    )
    (tmp_path / "objdump.txt").write_text("8: MOV\n")
    report = query(tmp_path)
    assert report["status"] == "ambiguous" and "instructions" not in report
    sampling, source = report["tables"]
    assert sampling["counts"] == 10
    assert "disassembly" not in sampling["instructions"][0]
    if "),(" in second:
        assert source["status"] == "ambiguous"
    else:
        assert source["instructions"][0]["source_counter"]["active_threads"] == 5
        assert source["instructions"][0]["counts"] is None


def test_conflicting_file_locations_preserved_separately(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + SAMPLING
        + """
        INSERT INTO SourceCounter VALUES (16,2,32,NULL,NULL,NULL);
    """,
    )
    (tmp_path / "symbolizer.json").write_text(
        '[{"Address":16,"Symbol":[{"FunctionName":"kernel","FileName":"k.asc","Line":2}]}]'
    )
    (tmp_path / "objdump.txt").write_text("k.asc:3\n 10: MOV\n")
    report = query(tmp_path)
    assert report["sampling_status"] == "empty"
    row = report["instructions"][0]
    assert row["source_origin"] == "symbolizer.json"
    assert row["functions"] == ["kernel"]
    assert row["source"] == [{"file": "k.asc", "line": 2}]
    assert row["disassembly"]["source"] == {"file": "k.asc", "line": 3}
    assert any("locations differ" in msg for msg in report["annotation_issues"])


def test_counter_units_conflict_blocks_derived_mean_only(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + """
        INSERT INTO SourceCounter VALUES (8,2,64,NULL,NULL,0);
        CREATE TABLE FieldUnitMap(field_name,unit);
        INSERT INTO FieldUnitMap VALUES ('active_threads','%');
    """,
    )
    report = query(tmp_path)
    assert report["status"] == "partial" and report["source_counter"]["unit_issues"]
    row = report["instructions"][0]["source_counter"]
    assert (
        row["active_threads"] == 64
        and row[MEAN] is None
        and row["ub_bank_conflict"] == 0
    )


def test_all_null_or_invalid_counter_rows_do_not_claim_coverage(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + SAMPLING
        + """
        INSERT INTO SourceCounter VALUES (0,NULL,NULL,NULL,NULL,NULL),
            (8,NULL,-1,NULL,NULL,NULL);
        INSERT INTO PcSampling VALUES (0,0,0,0,0,0,0,0,0);
    """,
    )
    report = query(tmp_path)
    assert report["status"] == "partial"
    assert report["source_counter"]["rows"] == 2
    assert report["source_counter"]["status"] == "no_valid_rows"
    assert report["source_counter"]["failures"]["no_valid_values"] == 2
    assert report["instruction_count"] == 1
    assert report["instruction_coverage"]["both"] == 0
    assert report["instruction_coverage"]["source_counter"] == 0
    assert report["instructions"][0]["source_counter"] is None
    assert report["instructions"][0]["counts"] == 0
    create(tmp_path, "UPDATE SourceCounter SET active_threads = 0 WHERE address = 0;")
    report = query(tmp_path)
    assert report["instruction_coverage"]["both"] == 1
    assert report["instruction_coverage"]["source_counter"] == 1
    assert report["instructions"][0]["source_counter"]["active_threads"] == 0


def test_module_aliases_and_symbolizer_must_agree(tmp_path):
    create(
        tmp_path,
        COUNTERS
        + SAMPLING
        + """
        ALTER TABLE SourceCounter ADD COLUMN module_name TEXT;
        ALTER TABLE PcSampling ADD COLUMN module TEXT;
        INSERT INTO SourceCounter VALUES (0,1,32,NULL,NULL,NULL,'other.o');
        INSERT INTO PcSampling VALUES (0,0,0,1,0,0,0,0,0,'PmSamplingOriginal.o');
    """,
    )
    (tmp_path / "symbolizer.json").write_text(
        '[{"Address":0,"ModuleName":"PmSamplingOriginal.o","Symbol":[{"FileName":"k.asc","Line":2}]}]'
    )
    (tmp_path / "objdump.txt").write_text("k.asc:2\n 0: MOV\n")
    report = query(tmp_path)
    assert report["status"] == "ambiguous"
    assert all(t["instruction_coverage"]["both"] == 0 for t in report["tables"])
    create(tmp_path, "UPDATE PcSampling SET module = 'other.o';")
    report = query(tmp_path)
    row = report["instructions"][0]
    assert report["instruction_coverage"]["both"] == 1
    assert report["coverage"]["symbols"]["pcs"] == 0
    assert "module" not in row and "source" not in row and "disassembly" not in row
    assert any("conflicts" in reason for reason in report["annotation_issues"])
    create(
        tmp_path,
        """
        UPDATE PcSampling SET module = 'PmSamplingOriginal.o';
        UPDATE SourceCounter SET module_name = 'PmSamplingOriginal.o';
    """,
    )
    row = query(tmp_path)["instructions"][0]
    assert row["module"] == "PmSamplingOriginal.o" and row["source"][0]["line"] == 2
