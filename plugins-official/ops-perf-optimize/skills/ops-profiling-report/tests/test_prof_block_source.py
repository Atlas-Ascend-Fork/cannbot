# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Check launch boundaries and raw values before joining block metrics."""

import sqlite3
from contextlib import closing

import pytest
from prof_block_source import TABLES, read
from test_prof_archive import pack

HEADER = "block_id,sub_block_id,aic_time(us),\n"
DATA = HEADER + "0,cube0,0.00,\n1,vector0,NA,\n2,cube0,,\n"


def test_timestamped_csv_preserves_raw_values_and_source_lines(tmp_path):
    for key in TABLES:
        (tmp_path / f"{key}_20261223.csv").write_text(DATA, encoding="utf-8-sig")
    (tmp_path / "OpBasicInfo.csv").write_text("Op Name,Device Id,Pid,\nfoo,0,42,\n")
    result = read(tmp_path, limit=1)
    assert result["status"] == "available"
    assert result["identity"] == {"op_name": "foo", "device_id": "0", "pid": "42"}
    assert set(result["tables"]) == set(TABLES)
    for key, table in result["tables"].items():
        assert table["file"] == f"{key}_20261223.csv"
        assert table["fields"] == ["block_id", "sub_block_id", "aic_time(us)"]
        assert table["units"] == {"aic_time(us)": "us"}
        assert table["lines"] == [2, 3, 4]
        assert [row["aic_time(us)"] for row in table["rows"]] == ["0.00", "NA", ""]


def test_single_database_and_csv_mirror_in_archive(tmp_path):
    path = tmp_path / "metrics"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE FieldUnitMap(field_name, unit);
            INSERT INTO FieldUnitMap VALUES ('aic_time','us'),('block_id',NULL);
            INSERT INTO FieldUnitMap VALUES ('task_start_time','ns');
            CREATE TABLE OpInfoSummary(op_name, task_start_time);
            INSERT INTO OpInfoSummary VALUES ('relu', 10000);
            CREATE TABLE PipeUtilization(block_id, sub_block_id, aic_time);
            INSERT INTO PipeUtilization VALUES (0,'cube0',0.0), (1,'vector0',NULL);
        """)
    source = path.read_bytes()
    database = read(path)
    assert database["identity"] == {"op_name": "relu", "task_start_time_us": "10"}
    direct = database["tables"]["PipeUtilization"]
    assert direct["lines"] == [1, 2]
    assert direct["units"] == {"aic_time(us)": "us"}
    assert [row["aic_time(us)"] for row in direct["rows"]] == [0.0, None]
    archive = tmp_path / "board.npu-rep"
    archive.write_bytes(
        pack(
            ("summary.db", 5, source),
            ("PipeUtilization.csv", 4, DATA.encode()),
            (
                "summary.jsonl",
                4,
                b'{"category":"PipeUtilization"}\n{"category":"OpInfoSummary","Op Name":"relu"}\n',
            ),
        )
    )
    result = read(archive)
    assert result["identity"] == {"op_name": "relu"}
    assert len(result["tables"]["PipeUtilization"]["rows"]) == 3
    mirror = read(archive, member="summary.db")
    assert mirror["identity"] == database["identity"]
    assert mirror["tables"]["PipeUtilization"]["rows"] == direct["rows"]
    assert path.read_bytes() == source


def test_nested_leaf_and_explicit_file_selection(tmp_path):
    path = tmp_path / "nested.npu-rep"
    a = pack(("Memory.csv", 4, DATA.encode()))
    b = pack(
        ("PipeUtilization.csv", 4, DATA.encode()), ("MemoryUB.csv", 4, DATA.encode())
    )
    path.write_bytes(pack(("root", 1, pack(("a", 1, a), ("b", 1, b)))))
    choice = read(path, limit=1)
    assert choice["status"] == "ambiguous"
    assert choice["candidate_count"] == 2 and choice["candidates"] == ["root!a"]
    assert not choice["tables"]
    assert set(read(path, "root!b")["tables"]) == {"PipeUtilization", "MemoryUB"}
    assert set(read(path, "root!b/MemoryUB.csv")["tables"]) == {"MemoryUB"}
    assert read(path, "other")["status"] == "missing"


@pytest.mark.parametrize(
    "other,body",
    [
        ("Memory.csv", DATA),
        ("Memory_2.csv", DATA),
        ("MemoryUB_2.csv", DATA),
        ("OpBasicInfo_2.csv", "Op Name\na\n"),
        ("OpBasicInfo.csv", "Op Name\na\na\n"),
        ("summary.jsonl", '{"category":"OpInfoSummary"}\n' * 2),
        ("MemoryUB.csv", "block_id,Launch Id\n0,99\n"),
        ("summary.jsonl", '{"launch_id":99}\n'),
    ],
)
def test_mixed_launches_require_explicit_file(tmp_path, other, body):
    name = "Memory_1.csv"
    (tmp_path / name).write_text("block_id,launch_id\n0,42\n")
    (tmp_path / other).write_text(body)
    choice = read(tmp_path)
    assert choice["status"] == "ambiguous"
    assert not choice["tables"] and name in choice["candidates"]
    assert read(tmp_path, name)["identity"] == {"launch_id": "42"}


def test_internal_launch_conflict_cannot_be_overridden(tmp_path):
    path = tmp_path / "Memory.csv"
    path.write_text("block_id,Op Name\n0,A\n1,B\n")
    assert read(path)["status"] == "ambiguous"
    assert read(tmp_path, path.name)["status"] == "ambiguous"


def test_multiple_metadata_files_do_not_identify_a_single_leaf(tmp_path):
    (tmp_path / "Memory.csv").write_text(DATA)
    (tmp_path / "OpBasicInfo.csv").write_text("Op Name\nfoo\n")
    (tmp_path / "summary.jsonl").write_text('{"Op Name":"bar"}\n')
    assert read(tmp_path)["status"] == "ambiguous"
    selected = read(tmp_path, "Memory.csv")
    assert selected["status"] == "partial" and not selected["identity"]
    assert "Memory" in selected["tables"]


def test_missing_empty_partial_and_duplicate_columns(tmp_path):
    assert read(tmp_path)["status"] == "missing"
    good = tmp_path / "PipeUtilization.csv"
    good.write_text(HEADER)
    assert read(tmp_path)["status"] == "empty"
    good.write_text(HEADER + "bad\n0,cube0,0,\n")
    (tmp_path / "Memory.csv").write_text("block_id,block_id\n0,1\n")
    partial = read(tmp_path)
    assert partial["status"] == "partial"
    assert len(partial["issues"]) == 2
    assert partial["tables"]["PipeUtilization"]["lines"] == [3]


@pytest.mark.parametrize(
    "left,right",
    [
        ("Block Dim", "block_dim"),
        ("Mix Block Num", "mix_block_dim"),
        ("Task Start Time(us)", "task_start_time_us"),
        ("Task Duration(us)", "task_duration(us)"),
        ("Task End Time(us)", "task_end_time_us"),
        ("Device Id", "device_id"),
        ("Task ID", "task_id"),
        ("Process ID", "Pid"),
        ("StreamId", "stream_id"),
    ],
)
def test_launch_conflicts_exclude_the_whole_join(tmp_path, left, right):
    (tmp_path / "Memory.csv").write_text(f"block_id,{left}\n0,10\n")
    (tmp_path / "PipeUtilization.csv").write_text(f"block_id,{right}\n0,11\n")
    result = read(tmp_path)
    assert result["status"] == "ambiguous" and not result["tables"]
    assert set(result["candidates"]) == {"Memory.csv", "PipeUtilization.csv"}
    assert read(tmp_path, "Memory.csv")["status"] == "available"


def test_precise_task_time_and_basic_info_cross_check(tmp_path):
    (tmp_path / "Memory.csv").write_text(
        "block_id,Task Start Time(us),Block Dim\n0,1794904812641613.636,8\n"
    )
    other = tmp_path / "PipeUtilization.csv"
    other.write_text(
        "block_id,task_start_time(ns),aic_time(us)\n0,1794904812641613636,0.9\n"
    )
    (tmp_path / "OpBasicInfo.csv").write_text(
        "Op Name,Block Dim,Mix Block Dim\nfoo,8,NA\n"
    )
    result = read(tmp_path)
    assert result["status"] == "available"
    assert result["identity"] == {
        "block_dim": "8",
        "op_name": "foo",
        "task_start_time_us": "1794904812641613.636",
    }
    other.write_text("block_id,task_start_time(ns)\n0,1794904812641613637\n")
    assert read(tmp_path)["status"] == "ambiguous"
    other.write_text("block_id,task_start_time\n0,1794904812641613.636\n")
    assert read(tmp_path)["status"] == "ambiguous"


@pytest.mark.parametrize("limit", ["MAX_CELLS", "MAX_ROWS", "MAX_BYTES"])
def test_total_read_budget_never_returns_partial_statistics(
    tmp_path, monkeypatch, limit
):
    sizes = {"MAX_CELLS": 9, "MAX_ROWS": 3, "MAX_BYTES": len(DATA.encode())}
    size = sizes.get(limit)
    assert size is not None
    monkeypatch.setattr(f"prof_block_source.{limit}", size)
    for key in ("Memory", "PipeUtilization"):
        (tmp_path / f"{key}.csv").write_text(DATA)
    result = read(tmp_path)
    assert result["status"] == "partial" and not result["tables"]
    assert "--member" in result["issues"][0]
    assert read(tmp_path, result["candidates"][0])["status"] == "available"


@pytest.mark.parametrize("first", ["OpBasicInfo.csv", "OpBasicInfo_A.csv"])
def test_multiple_named_metadata_files(tmp_path, first):
    (tmp_path / "PipeUtilization.csv").write_text(DATA)
    (tmp_path / first).write_text("Op Name\nA\n")
    (tmp_path / "OpBasicInfo_B.csv").write_text("Op Name\nB\n")
    assert read(tmp_path)["status"] == "ambiguous"


@pytest.mark.parametrize("filename", ["OpBasicInfo_A.csv", "BasicInfoRun.csv"])
def test_named_metadata_stays_local_to_each_leaf(tmp_path, filename):
    for name in ("group_a", "group_b"):
        leaf = tmp_path / name
        leaf.mkdir()
        (leaf / "Memory.csv").write_text(DATA)
        (leaf / filename).write_text(f"Op Name\n{name}\n")
    assert read(tmp_path)["status"] == "ambiguous"
    for name in ("group_a", "group_b"):
        result = read(tmp_path, member=name)
        assert result["identity"] == {"op_name": name}
        assert result["status"] == "available"
