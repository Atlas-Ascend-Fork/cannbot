# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline PMU views of board CSVs, SQLite and nested captures."""

import json
import sqlite3
from contextlib import closing

import pytest
from prof_metrics import query
from test_prof_archive import pack

HEADER = "block_id,aiv_time(us),aiv_scalar_time(us),aiv_scalar_ratio,aiv_vec_time(us),aiv_vec_ratio,aic_cube_ratio,\n"
ROWS = "0,1,0.9,0.9,0,0,NA,\n1,9,0.9,0.1,NA,NA,NA,\n"


def test_pipe_denominators_include_real_zero_not_na(tmp_path):
    path = tmp_path / "PipeUtilization.csv"
    path.write_text(HEADER + ROWS)
    summary = tmp_path / "summary.jsonl"
    summary.write_text(
        '{"category":"PipeUtilization","aiv_scalar_ratio":0.181}\n'
        '{"category":"PerformanceHints","hints":["PH02"]}\n'
    )
    report = query(tmp_path, view="pipes")
    assert report["status"] == "available"
    assert report["producer_hints"] == ["PH02"]
    assert report["row_count"] == 2
    assert report["no_valid_values"] == ["aic_cube"]
    assert report["pipes"]["aiv_scalar"] == {
        "mean_of_ratios_pct": 50,
        "ratio_of_sums_pct": 18,
        "summary_pct": 18.1,
        "active_us": 1.8,
        "total_us": 10,
        "ratio_rows": 2,
        "time_rows": 2,
    }
    vector = report["pipes"]["aiv_vec"]
    assert vector["time_rows"] == vector["ratio_rows"] == 1
    assert vector["ratio_of_sums_pct"] == vector["mean_of_ratios_pct"] == 0
    # A direct CSV query cannot inherit a sibling's annotations.
    assert query(path, view="pipes")["producer_hints"] == []
    summary.write_text("bad input")
    partial = query(tmp_path, view="pipes")
    assert partial["status"] == "partial"
    assert partial["issues"]
    assert partial["pipes"]["aiv_scalar"]["ratio_of_sums_pct"] == 18


def test_time_units_and_missing_values_do_not_become_zero(tmp_path):
    path = tmp_path / "PipeUtilization_2023.csv"
    path.write_text(
        "aic_time(ns),aic_cube_time(us),aic_cube_ratio(%),aiv_vec_ratio\n"
        "0,0,NA,0.5\n4000,1,25,NA\nNA,NA,NA,NaN\n"
    )
    result = query(tmp_path, view="pipes")
    assert result["status"] == "partial"
    assert result["row_count"] == 3
    assert result["pipes"]["aic_cube"]["ratio_of_sums_pct"] == 25
    assert result["pipes"]["aic_cube"]["mean_of_ratios_pct"] == 25
    assert result["pipes"]["aic_cube"]["total_us"] == 4
    assert result["pipes"]["aiv_vec"]["ratio_of_sums_pct"] is None
    assert result["pipes"]["aiv_vec"]["mean_of_ratios_pct"] == 50
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "content,status",
    [
        (HEADER, "empty"),
        (HEADER + "1,NA,NA,NA,NA,NA,NA,\n", "no_valid_rows"),
        ("aic_vec_ratio,aic_vec_ratio\n1,2\n", "unavailable"),
        ("name,other\nx,0\n", "missing_columns"),
        ("Op Name,aiv_vec_ratio\nA,0.2\nB,0.3\n", "ambiguous"),
    ],
)
def test_non_numeric_or_mixed_input(tmp_path, content, status):
    path = tmp_path / "input.csv"
    path.write_text(content)
    assert query(path, view="pipes")["status"] == status


def test_database_read_units_and_pc_scope(tmp_path):
    path = tmp_path / "summary.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE PipeUtilization(aiv_time REAL, aiv_scalar_time REAL, aiv_scalar_ratio REAL);
            INSERT INTO PipeUtilization VALUES (10,2,0.2), (8,NULL,NULL);
            CREATE TABLE FieldUnitMap(field_name,unit);
            INSERT INTO FieldUnitMap VALUES ('aiv_time','us'),('aiv_scalar_time','us');
        """)
    snapshot = path.read_bytes()
    assert query(path, view="pc")["status"] == "missing_table"
    assert query(path, view="pipes")["pipes"]["aiv_scalar"]["total_us"] == 10
    inputs = tmp_path / "PipeUtilization.csv"
    inputs.write_text(HEADER + ROWS)
    assert query(tmp_path, view="pipes")["file"] == inputs.name
    assert query(tmp_path, view="pipes", member=path.name)["file"] == path.name
    assert path.read_bytes() == snapshot
    (tmp_path / "summary.db-wal").write_bytes(b"busy")
    assert query(path, view="pipes")["status"] == "unavailable"


def test_nested_selections_are_independent(tmp_path):
    path = tmp_path / "data.npu-rep"
    a = pack(("PipeUtilization.csv", 4, (HEADER + ROWS).encode()))
    b = pack(
        ("PipeUtilization.csv", 4, HEADER.encode()),
        ("pc_sampling.csv", 4, b"pc_offset,ibuf_empty\n0x123,7\n"),
    )
    path.write_bytes(pack(("a", 1, a), ("b", 1, b)))
    root = query(path, view="pipes", limit=1)
    assert root["candidate_count"] == 2
    assert root["status"] == "ambiguous"
    assert len(root["candidates"]) == 1
    member = root["candidates"][0]
    assert query(path, view="pipes", member=member)["row_count"] == 2
    assert query(path, view="pipes", member="b")["status"] == "empty"
    assert query(path, view="pipes", member="unknown")["status"] == "missing"
    assert query(path, view="pc")["counts"] == 7
    assert list(tmp_path.iterdir()) == [path]


def test_unmatched_task_summary_does_not_contaminate_selected_csv(tmp_path):
    summary = tmp_path / "summary.jsonl"
    summary.write_text(
        '{"category":"PipeUtilization","aiv_scalar_ratio":0.99}\n'
        '{"category":"PerformanceHints","hints":["PH02"]}\n'
    )
    for number in ("1", "2"):
        (tmp_path / f"PipeUtilization_{number}.csv").write_text(HEADER + ROWS)
    choice = query(tmp_path, view="pipes")
    assert choice["candidate_count"] == 2
    single = query(tmp_path, view="pipes", member=choice["candidates"][1])
    assert single["status"] == "partial"
    assert single["summary_file"] == "summary.jsonl"
    assert single["pipes"]["aiv_scalar"]["ratio_of_sums_pct"] == 18
    assert single["pipes"]["aiv_scalar"]["summary_pct"] is None
    assert not single["producer_hints"]
    assert "not attributed" in single["issues"][0]

    (tmp_path / "PipeUtilization_1.csv").unlink()
    with summary.open("a") as stream:
        stream.write('{"category":"OpInfoSummary"}\n' * 2)
    other = query(tmp_path, view="pipes")
    assert "multiple task" in other["issues"][0]
    assert other["pipes"]["aiv_scalar"]["summary_pct"] is None


@pytest.mark.parametrize("name", ["metrics", "misnamed.csv"])
def test_sqlite_signature_is_stronger_than_file_extension(tmp_path, name):
    path = tmp_path / name
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
             CREATE TABLE PipeUtilization(aiv_scalar_ratio);
             INSERT INTO PipeUtilization VALUES(0.50);
             CREATE TABLE PcSampling(address,others);
             INSERT INTO PcSampling VALUES(8,12);
        """)
    assert query(path, view="pipes")["pipes"]["aiv_scalar"]["mean_of_ratios_pct"] == 50
    assert query(path, view="pc")["counts"] == 12


def test_pipe_percent_units_and_conflicting_summary_identity(tmp_path):
    path = tmp_path / "PipeUtilization.csv"
    path.write_text("Op Name,aiv_vec_ratio (%)\nA,25\nA,35\n")
    (tmp_path / "summary.jsonl").write_text(
        '{"category":"PipeUtilization","aiv_vec_ratio":0.99}\n'
        '{"category":"PerformanceHints","hints":["PH02"]}\n'
        '{"category":"OpInfoSummary","op_name":"B"}\n'
    )
    result = query(tmp_path, view="pipes")
    assert result["status"] == "partial"
    assert result["identity"] == {"op_name": "A"}
    assert result["pipes"]["aiv_vec"]["mean_of_ratios_pct"] == 30
    assert result["pipes"]["aiv_vec"]["summary_pct"] is None
    assert "op_name conflict" in result["issues"][0]
    assert not result["producer_hints"]


def test_unclosed_quote_is_not_a_valid_pipe_record(tmp_path):
    path = tmp_path / "PipeUtilization.csv"
    path.write_text('aiv_scalar_ratio\n"0.60')
    assert query(path, view="pipes")["status"] == "unavailable"
