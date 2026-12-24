# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Block queries use explicit row identities and raw units, never array position."""

import json
import sqlite3
from contextlib import closing

import pytest
from prof_blocks import query
from test_prof_archive import pack


def write(path, name, rows):
    (path / f"{name}.csv").write_text("block_id,sub_block_id," + rows)


@pytest.fixture
def raw(tmp_path):
    write(
        tmp_path,
        "PipeUtilization",
        "aic_time(us),aic_cube_ratio,aiv_time(us),\n"
        "1,cube0,8,0.5,NA,\n0,cube0,4,0.25,NA,\n0,vector0,NA,NA,3,\n2,cube0,5,0,NA,\n",
    )
    write(
        tmp_path,
        "ArithmeticUtilization",
        "aic_cube_total_instr_number,aic_cube_ratio\n"
        "0,vector0,NA,NA\n2,cube0,0,0\n0,cube0,18,0.25\n1,cube0,92,0.50\n",
    )
    write(
        tmp_path,
        "Memory",
        "GM_to_L1_datas(KB)\n0,cube0,100\n1,cube0,150\n2,cube0,0\n0,vector0,NA\n",
    )
    return tmp_path


def test_cross_table_statistics_before_limit(raw):
    report = query(
        raw,
        where=["aic_cube_total_instr_number>0", "sub_block_id~cube"],
        columns="block_id,aic_time(us),aic_cube_ratio,GM_to_L1_datas(KB)",
        stats="min,max,mean,median,count,sum,std,p25,p95",
        sort="-aic_cube_ratio",
        limit=1,
    )
    assert report["status"] == "available" and report["truncated"]
    assert (report["total"], report["matched"]) == (4, 2)
    (selected,) = report["rows"]
    assert selected["block_id"] == 1 and selected["sub_block_id"] == "cube0"
    assert selected["sources"] == {
        "PipeUtilization": 2,
        "ArithmeticUtilization": 5,
        "Memory": 3,
    }
    assert selected["values"]["GM_to_L1_datas(KB)"] == 150
    assert report["units"] == {
        "aic_time(us)": "us",
        "aic_cube_ratio": None,
        "GM_to_L1_datas(KB)": "KB",
    }
    assert sorted(report["column_sources"]["aic_cube_ratio"]) == [
        "ArithmeticUtilization",
        "PipeUtilization",
    ]
    stats = report["groups"][0]["stats"]["GM_to_L1_datas(KB)"]
    assert stats == pytest.approx(
        {
            "valid": 2,
            "missing": 0,
            "nonnumeric": 0,
            "count": 2,
            "min": 100,
            "max": 150,
            "mean": 125,
            "median": 125,
            "sum": 250,
            "std": 35.355339,
            "p25": 112.5,
            "p95": 147.5,
        }
    )
    assert report["distribution"]["aic_cube_ratio"]["nonzero"] == 2
    assert report["distribution"]["aic_cube_ratio"]["max_block"] == {
        "block_id": 1,
        "sub_block_id": "cube0",
    }


def test_conditions_use_unknown_separate_from_false(raw):
    expr = "aic_cube_total_instr_number>0"
    report = query(raw, columns="aic_time(us)", group_by=expr)
    groups = {g["key"][expr]: g for g in report["groups"]}
    assert {k: v["count"] for k, v in groups.items()} == {True: 2, None: 1, False: 1}
    assert groups[True]["stats"]["aic_time(us)"]["mean"] == 6
    assert groups[None]["stats"]["aic_time(us)"]["mean"] is None
    assert query(raw, where=["aic_cube_total_instr_number!=0"])["matched"] == 2
    assert query(raw, where=["aic_cube_total_instr_number=NA"])["matched"] == 1
    assert query(raw, where=["aic_cube_total_instr_number=0"])["matched"] == 1
    assert query(raw, where=['sub_block_id=="vector0"'])["matched"] == 1
    assert query(raw, where=["block_id>=2", "block_id<=1"])["matched"] == 0
    assert query(raw, group_by="sub_block_id,block_id", limit=1)["group_count"] == 4


def test_outer_join_partial_conflicts_and_duplicates(tmp_path):
    write(
        tmp_path,
        "PipeUtilization",
        "value\n1,cube0,4\n2,cube0,1\n3,vector0,2\n3,vector0,5\n",
    )
    write(tmp_path, "Memory", "value\n0,cube0,3\n1,cube0,2\n3,vector0,9\n")
    data = query(tmp_path, columns="Memory.value,PipeUtilization.value", stats="sum")
    assert data["total"] == 4 and data["status"] == "partial"
    assert data["tables"]["PipeUtilization"]["joined"] == 2
    assert data["tables"]["Memory"]["absent"] == 1
    assert any("duplicate" in err and "[4, 5]" in err for err in data["issues"])
    assert data["rows"][0]["values"] == {
        "Memory.value": 3,
        "PipeUtilization.value": None,
    }
    assert data["rows"][1]["values"] == {"Memory.value": 2, "PipeUtilization.value": 4}
    assert data["groups"][0]["stats"]["PipeUtilization.value"]["sum"] == 5
    assert query(tmp_path, columns="value")["status"] == "invalid_query"
    assert "Memory.value" in query(tmp_path, columns="value")["reason"]
    assert "value" not in data["columns"]


def test_na_zero_and_invalid_numbers(tmp_path):
    write(
        tmp_path,
        "PipeUtilization",
        "x(us)\n1,1,1\n2,0,broken\n0,1,0\n1,0,NA\n3,0,inf\n",
    )
    report = query(
        tmp_path, columns="x(us)", stats="min,max,std", sort="-block_id,sub_block_id"
    )
    assert report["status"] == "partial"
    stats = report["groups"][0]["stats"]["x(us)"]
    assert (stats["valid"], stats["nonnumeric"], stats["missing"]) == (2, 1, 2)
    assert stats["min"] == 0 and stats["max"] == 1
    assert report["distribution"]["x(us)"]["nonnumeric"] == 1
    assert [(r["block_id"], r["sub_block_id"]) for r in report["rows"]] == [
        (3, 0),
        (2, 0),
        (1, 0),
        (1, 1),
        (0, 1),
    ]
    assert query(tmp_path, where=["sub_block_id=1"])["matched"] == 2
    assert query(tmp_path, where=["sub_block_id!=1"])["matched"] == 3
    json.dumps(report, allow_nan=False)


def test_single_db_and_archive(tmp_path):
    path = tmp_path / "a.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE FieldUnitMap(field_name,unit);
            INSERT INTO FieldUnitMap VALUES('aiv_time','us');
            CREATE TABLE PipeUtilization(block_id,sub_block_id,aiv_time);
            INSERT INTO PipeUtilization VALUES(0,'vector0',4),(2,'vector0',5);
            CREATE TABLE Memory(block_id,sub_block_id,v);
            INSERT INTO Memory VALUES(2,'vector0',44),(0,'vector0',0);
        """)
    archive = tmp_path / "a.npu-rep"
    archive.write_bytes(
        pack(("node.npu.rep", 1, pack(("summary.db", 5, path.read_bytes()))))
    )
    for file in (path, archive):
        raw = file.read_bytes()
        report = query(file, columns="*", where=["v>0"], stats="std,count")
        assert report["status"] == "available"
        assert report["groups"][0]["stats"]["v"]["std"] is None
        assert report["rows"][0]["values"] == {"aiv_time(us)": 5, "v": 44}
        assert report["rows"][0]["sources"] == {"PipeUtilization": 2, "Memory": 1}
        assert file.read_bytes() == raw


@pytest.mark.parametrize(
    "bad",
    [
        {"columns": "nonexistent"},
        {"where": ["aic_cube_ratio>XX"]},
        {"group_by": "__import__('sys')"},
        {"sort": "+unknown"},
        {"stats": "p101"},
    ],
)
def test_typo_and_invalid_filter_return_catalog(raw, bad):
    data = query(raw, **bad)
    assert data["status"] == "invalid_query"
    assert "aic_cube_ratio" in data["columns"]
    assert data["issues"]
