# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read-only sample manifests and compatibility with offline reports."""

import json

import prof_manifest as m
import pytest
import report_contract


def raw(root, value=1, pid=42):
    root.mkdir(parents=True, exist_ok=True)
    f = root / "OpBasicInfo.csv"
    f.write_text(
        "Op Name,Op Type,Pid,Device Id,Block Dim,Task Duration(us)\nA,cube,"
        + str(pid)
        + ",0,8,"
        + str(value)
        + "\n"
    )
    (root / "dump").mkdir()
    (root / "dump/op_basic_info.txt").write_text(
        f"Op Name=A\nPid={pid}\nDevice Id=0\nBlock Dim=8\nStream Id=51\n"
    )
    return f


def spec(root, text):
    path = root / "cases.csv"
    path.write_text(text)
    return m.read(root, path)


def test_paths_and_mismatch(tmp_path):
    d = tmp_path / "raw"
    f = raw(d / "a")
    (d / "log").touch()
    rows, issues = spec(
        tmp_path, "case,path_under_raw,log_under_raw\nalpha,a,log\nbeta,missing,\n"
    )
    assert (
        len(issues) == 1 and rows[0]["path"] == f.parent and rows[0]["log"] == d / "log"
    )
    assert m.read(d, tmp_path / "cases.csv")[0][0]["path"] == f.parent
    (g,) = m.summarize(rows, brief=True)["groups"]
    assert g["streams"] == [51] and g["manifest_lines"] == [2]
    (d / "a/dump/op_basic_info.txt").write_text("Op Name=A\nStream Id=51\nPid=2")
    result = m.summarize(rows)
    assert result["issues"] and result["samples"][0]["stream"] is None


def test_block_escape_and_bad_paths(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    raw(tmp_path / "private")
    (root / "outside").symlink_to(tmp_path / "private")
    entries, issues = spec(root, "path,label\noutside,A\n../private,B\n,C\n")
    assert not entries and len(issues) == 3
    with pytest.raises(ValueError):
        spec(root, "case,case\n1,2\n")


def test_conditions_and_missing(tmp_path):
    for i in range(1, 6):
        raw(tmp_path / str(i), i)
    rows, issues = spec(
        tmp_path,
        "case_id,path,purpose,warmup\nc,1,timing,5\nc,2,timing,5\nc,3,timing,0\nc,4,diagnostic,5\nd,5,timing,5\n",
    )
    assert not issues
    result = m.summarize(rows)
    assert result["group_count"] == 4
    assert result["groups"][0]["stats_us"]["median"] == 1.5
    assert result["samples"][3]["purpose"] == "diagnostic"
    assert result["samples"][0]["source"] == "1/OpBasicInfo.csv"
    assert result["samples"][0]["line"] == 2
    assert m.summarize(rows, limit=1, brief=True)["groups"][0]["stats_us"]["n"] == 2
    assert not result["performance_eligible"]


def test_repeated_rows(tmp_path):
    raw(tmp_path / "run")
    rows, _ = spec(tmp_path, "path,label\nrun,A\nrun/OpBasicInfo.csv,A\n")
    report = m.summarize(rows)
    assert report["status"] == "partial" and report["sample_count"] == 1
    assert report["samples"][0]["manifest_line"] == 2
    rows[1]["label"] = "B"
    report = m.summarize(rows)
    assert (
        report["issues"] and report["samples"][0]["conflict"] and not report["groups"]
    )


def test_duplicate_task_across_labels(tmp_path):
    (tmp_path / "host").mkdir()
    (tmp_path / "host/info.json").write_text('{"pid":24}')
    (tmp_path / "device_0").mkdir()
    for i in range(2):
        (tmp_path / f"op_summary_{i}.csv").write_text(
            "Device_id,Task ID,Stream ID,Op Name,Task Start Time(us),Task Duration(us)\n0,1,2,A,10,20\n"
        )
    rows, _ = spec(tmp_path, "path,label\nop_summary_0.csv,A\nop_summary_1.csv,B\n")
    result = m.summarize(rows)
    assert result["issues"] and not result["groups"]


def test_reports_and_mixed_type(tmp_path):
    tool = report_contract.backend({"provider": "msopprof"}).tools
    for i in range(2):
        f = raw(tmp_path / f"run{i}")
        report = tool.build_report(f, "x", None, tmp_path / "unused", publish=False)
        (tmp_path / f"report{i}.json").write_text(json.dumps(report))
    entries, _ = spec(tmp_path, "path,label\nreport0.json,A\nreport1.json,A\n")
    result = m.summarize(entries)
    assert [r["manifest_line"] for r in result["samples"]] == [2, 3]
    assert result["groups"][0]["capture_count"] == 2
    with f.open("a") as stream:
        stream.write("A,vector,42,0,8,2\n")
    entries, _ = spec(tmp_path, "path,label\nrun1,A\n")
    result = m.summarize(entries, brief=True)
    assert [g["op_type"] for g in result["groups"]] == ["cube", "vector"]
    assert all("streams" not in g for g in result["groups"])
