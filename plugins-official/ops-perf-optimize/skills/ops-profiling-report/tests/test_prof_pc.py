# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""PC sampling, address schemas and coverage of optional annotations."""

import csv
import json
import sqlite3
from contextlib import closing

import pytest
from prof_archive import Archive
from prof_pc import read_pc


def read(path, name="summary.db", limit=20):
    with Archive(path) as archive:
        (leaf,) = archive.leaves
        return read_pc(leaf, name, limit=limit)


def create_db(tmp_path, sql):
    with closing(sqlite3.connect(tmp_path / "summary.db")) as db:
        db.executescript(sql)


@pytest.mark.parametrize(
    ("table", "addr", "pc"),
    [
        ("pc_sampling", "pc_offset TEXT", "'268'"),
        ("PcSampling", "address INTEGER", "616"),
    ],
)
def test_legacy_and_modern_waits_are_counts(tmp_path, table, addr, pc):
    create_db(
        tmp_path,
        f"""
        CREATE TABLE {table} ({addr}, IBuf_Empty, Nop_Cycles, Scoreboard_Not_Ready,
              Register_bank_conflict, resource_conflict, warp_level_sync,
              divergence_stack_spill, others, instructions_executed);
        INSERT INTO {table} VALUES({pc},0,202,15302,0,0,0,0,0,1000000);
        INSERT INTO {table} VALUES(0,1,0,0,0,0,0,0,0,90000);
        INSERT INTO {table} VALUES(4,0,0,0,0,0,0,0,0,80000);
    """,
    )
    (tmp_path / "objdump.txt").write_text("header\n    268:\t2c34\tSTG.C.NMFV.b32\n")
    symbols = [
        {
            "Address": "0x268",
            "ModuleName": "sample.o",
            "Symbol": [
                {"FileName": "caller.asc", "Line": 0},
                {"FileName": "kernel.asc", "Line": 39},
            ],
        },
        {"Address": "0x0", "Symbol": []},
    ]
    (tmp_path / "symbolizer.json").write_text(json.dumps(symbols))
    result = read(tmp_path, limit=1)
    assert result["status"] == "available"
    assert result["table"] == table
    assert result["counts"] == 15505
    assert result["pcs"] == 3 and result["nonzero_pcs"] == 2
    assert len(result["distribution"]) == 8
    (hit,) = result["hotspots"]
    assert (hit["pc"], hit["counts"], hit["module"]) == ("0x268", 15504, "sample.o")
    assert hit["source"] == [{"file": "kernel.asc", "line": 39}]
    assert hit["disassembly"]["line"] == 2
    assert result["coverage"]["positive_line"] == {"pcs": 1, "counts": 15504}
    assert result["coverage"]["missing_positive_line"] == {"pcs": 2, "counts": 1}
    assert result["coverage"]["symbols"]["pcs"] == 2
    assert read(tmp_path / "summary.db")["coverage"]["symbols"]["pcs"] == 0


@pytest.mark.parametrize(
    ("sql", "status"),
    [
        ("CREATE TABLE Other(address, active_threads);", "missing_table"),
        ("CREATE TABLE SourceCounter(address, active_threads);", "empty"),
        ("CREATE TABLE PcSampling(address, active_threads);", "missing_columns"),
        ("CREATE TABLE PcSampling(ibuf_empty);", "missing_columns"),
        ("CREATE TABLE PcSampling(address, others);", "empty"),
        (
            "CREATE TABLE PcSampling(address, others);INSERT INTO PcSampling VALUES(0,NULL);",
            "no_valid_rows",
        ),
    ],
)
def test_absence_does_not_imply_zero(tmp_path, sql, status):
    create_db(tmp_path, sql)
    result = read(tmp_path)
    assert result["status"] == status and "counts" not in result


def test_both_schemas_are_separate(tmp_path):
    create_db(
        tmp_path,
        """
        CREATE TABLE PcSampling(address, others);
        INSERT INTO PcSampling VALUES(1,9);
        CREATE TABLE pc_sampling(pc_offset, others);
        INSERT INTO pc_sampling VALUES('0x1',9);
    """,
    )
    result = read(tmp_path)
    assert result["status"] == "multiple_tables" and "counts" not in result
    assert [r["counts"] for r in result["tables"]] == [9, 9]


def test_partial_csv_and_bad_symbols(tmp_path):
    name = "PcSampling.csv"
    (tmp_path / name).write_text(
        "address,ibuf_empty,others,extra\n12,2,0,100\n14,NA,9,100\n16,-1,,100\n"
    )
    (tmp_path / "symbolizer.json").write_text("[")
    (tmp_path / "objdump.txt").write_text("e: MOV\ne: LD\n")
    result = read(tmp_path, name)
    assert result["status"] == "partial"
    assert result["distribution"] == {"ibuf_empty": 2, "others": 9}
    assert result["counts"] == 11
    assert len(result["missing_columns"]) == 6
    assert result["failures"]["incomplete_counts"] == 2
    assert result["hotspots"][0]["pc"] == "0xe"
    assert "disassembly" not in result["hotspots"][0]
    assert len(result["annotation_issues"]) == 2


def test_zero_counts_and_ambiguous_modules(tmp_path):
    create_db(
        tmp_path,
        "CREATE TABLE PcSampling(address, others); INSERT INTO PcSampling VALUES(0,0);",
    )
    symbols = [
        {
            "Address": "0x0",
            "ModuleName": name,
            "Symbol": [{"FileName": "a.c", "Line": 2}],
        }
        for name in ("a.o", "b.o")
    ]
    (tmp_path / "symbolizer.json").write_text(json.dumps(symbols))
    result = read(tmp_path)
    assert result["counts"] == 0
    assert result["distribution"] == {"others": 0}
    assert result["coverage"]["positive_line"]["pcs"] == 0
    assert "module" not in result["hotspots"][0]
    assert any("ambiguous" in s for s in result["annotation_issues"])


def test_duplicate_offsets_skip_only_ambiguous_pc(tmp_path):
    name = "pc_sampling.csv"
    (tmp_path / name).write_text(
        "pc_offset,others\n0x268,200\n268,33\n26a,22\ninvalid,8\n"
    )
    result = read(tmp_path, name)
    assert result["status"] == "partial"
    assert result["failures"] == {"duplicate_pc": 1, "invalid_pc": 1}
    assert result["counts"] == 22
    assert result["hotspots"][0]["pc"] == "0x26a"
    (tmp_path / name).write_text("address,others,others\n0,1,2\n")
    assert read(tmp_path, name)["status"] == "ambiguous_columns"


def test_reordered_duplicate_with_null_is_ambiguous(tmp_path):
    name = "PcSampling.csv"
    records = ["1,NULL", "1,15"]
    results = []
    for pairs in (records, records[::-1]):
        (tmp_path / name).write_text("address,others\n" + "\n".join(pairs))
        results.append(read(tmp_path, name))
    assert results[0] == results[1]
    assert results[0]["failures"] == {"duplicate_pc": 1, "incomplete_counts": 1}
    assert results[0]["status"] == "no_valid_rows" and "counts" not in results[0]


def test_csv_is_strict_unless_content_is_sqlite(tmp_path):
    name = "PcSampling.csv"
    (tmp_path / name).write_text('address,others\n1,"2')
    with pytest.raises(csv.Error):
        read(tmp_path, name)
    create_db(
        tmp_path,
        "CREATE TABLE PcSampling(address, others); INSERT INTO PcSampling VALUES(1,10);",
    )
    (tmp_path / "summary.db").replace(tmp_path / name)
    assert read(tmp_path / name, name)["counts"] == 10


@pytest.mark.parametrize(
    ("name", "scope", "key"),
    [
        ("PcSampling.csv", "Device Id", "device_id"),
        ("PcSampling.csv", "KernelName", "kernel_name"),
        ("PcSampling.csv", "launch_id", "launch_id"),
        ("summary.db", "Op Name", "op_name"),
        ("summary.db", "PID", "pid"),
        ("summary.db", "ModuleName", "module_name"),
    ],
)
def test_conflicting_sources_not_summed(tmp_path, name, scope, key):
    if name == "summary.db":
        create_db(
            tmp_path,
            f'CREATE TABLE PcSampling(address,others,"{scope}"); INSERT INTO PcSampling VALUES(0,1,10),(1,2,20);',
        )
    else:
        (tmp_path / name).write_text(f"address,others,{scope}\n0,1,10\n1,2,20\n")
    result = read(tmp_path, name)
    assert result["status"] == "ambiguous"
    assert result["conflicting_records"] == [{key: "10"}, {key: "20"}]
    assert "counts" not in result


def test_shared_annotations_not_matched_to_unrelated_pc_files(tmp_path):
    for i in (1, 2):
        (tmp_path / f"PcSampling_{i}.csv").write_text(f"address,others\n4,{i}\n")
    (tmp_path / "objdump.txt").write_text("4: STG\n")
    (tmp_path / "symbolizer.json").write_text(
        '[{"Address":4,"Symbol":[{"Line":1,"FileName":"a.c"}]}]'
    )
    result = read(tmp_path, "PcSampling_1.csv")
    assert result["counts"] == 1
    assert "multiple" in result["annotation_issues"][0]
    assert set(result["hotspots"][0]) == {"pc", "distribution", "counts"}


@pytest.mark.parametrize("name", ["PcSampling.csv", "summary.db"])
def test_launch_aliases_do_not_silently_override(tmp_path, name):
    columns = "address,others,launch_id,launchId"
    if name == "summary.db":
        create_db(
            tmp_path,
            f"CREATE TABLE PcSampling({columns});INSERT INTO PcSampling VALUES(1,8,0,1),(2,19,2,1);",
        )
    else:
        (tmp_path / name).write_text(f"{columns}\n1,8,0,1\n2,19,2,1\n")
    result = read(tmp_path, name)
    assert result["status"] == "ambiguous_columns"
    assert result["columns"] == ["launch_id", "launchid"]
    assert "counts" not in result


def test_csv_and_database_cannot_borrow_shared_annotations(tmp_path):
    create_db(
        tmp_path,
        "CREATE TABLE PcSampling(address,others); INSERT INTO PcSampling VALUES(8,1);",
    )
    (tmp_path / "PcSampling.csv").write_text("address,others\n8,5\n")
    (tmp_path / "objdump.txt").write_text("8: MOV\n")
    (tmp_path / "symbolizer.json").write_text(
        '[{"Address":8,"Symbol":[{"FileName":"a.asc","Line":2}]}]'
    )
    for name, counts in (("PcSampling.csv", 5), ("summary.db", 1)):
        report = read(tmp_path, name)
        assert report["counts"] == counts
        assert "multiple" in report["annotation_issues"][0]
        assert report["instruction_coverage"]["positive_line"] == 0
        assert "disassembly" not in report["instructions"][0]
