# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Exercise the public entry point outside a CANN environment and the source tree."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[1] / "scripts/prof.py"


def call(tmp_path, *options, code=0):
    result = subprocess.run(
        [sys.executable, "-I", "-B", str(ENTRY), *map(str, options)],
        cwd=tmp_path,
        env={"PATH": str(tmp_path), "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
        check=False,
        timeout=12,
    )
    assert result.returncode == code, result
    return json.loads(result.stdout)


def test_cli_does_not_require_installation_or_generate_files(tmp_path):
    result = call(tmp_path, "tools")
    assert {"msprof", "msopprof", "npu-compute", "npusim"} <= result["tools"].keys()
    report = tmp_path / "OpBasicInfo.csv"
    report.write_text("Op Name,Device Id,Pid,Task Duration(us)\nA,0,12,2\nA,0,12,5\n")
    assert call(tmp_path, "inspect", report)["kind"] == "csv"
    selected = call(tmp_path, "inspect", report, "--occurrence", "1")["selected"]
    assert selected["line"] == 3 and selected["duration_us"] == 5
    assert list(tmp_path.iterdir()) == [report]


@pytest.mark.parametrize(
    "options",
    [
        ("--limit", "0"),
        ("--limit", str(2**64)),
        ("--view", "pipes", "--occurrence", "0"),
        ("--view", "pc", "--core", "0"),
        ("--view", "launches", "--member", "nonexistent"),
    ],
)
def test_misapplied_filters_do_not_return_unfiltered_results(tmp_path, options):
    result = call(tmp_path, "inspect", tmp_path, *options, code=2)
    assert result["status"] == "failed" and result["reason"]


def test_empty_and_missing_inputs(tmp_path):
    assert call(tmp_path, "inspect", tmp_path)["status"] == "empty"
    assert call(tmp_path, "inspect", tmp_path / "absent", code=2)["reason"]


def test_combined_view_and_inventory(tmp_path):
    path = tmp_path / "pc_sampling.csv"
    path.write_text("pc_offset,scoreboard_not_ready\n0x20,6\n")
    result = call(tmp_path, "inspect", path, "--deep", "--view", "pc")
    assert result["inventory"] == call(tmp_path, "inspect", path, "--deep")
    assert result["counts"] == 6


def test_block_stats_and_missing_panel(tmp_path):
    table = tmp_path / "PipeUtilization.csv"
    table.write_text("block_id,sub_block_id,aiv_time(us)\n0,vector0,1\n1,vector0,3\n")
    bad = tmp_path / "missing.csv"
    svg = tmp_path / "blocks.svg"
    opts = [
        "compare",
        bad,
        table,
        "--view",
        "blocks",
        "--stats",
        "mean",
        "--limit",
        "1",
        "--svg",
        svg,
        "--label",
        "missing-input",
        "--label",
        "ok-input",
    ]
    result = call(tmp_path, *opts)
    assert result["status"] == "partial" and result["runs"][0]["status"] == "failed"
    prior = svg.read_bytes()
    assert b"missing-input" in prior and b"ok-input" in prior
    run = result["runs"][1]
    assert run["matched"] == 2 and len(run["rows"]) == 1
    assert run["groups"][0]["stats"]["aiv_time(us)"]["mean"] == 2
    retry = call(tmp_path, *opts, "--brief", code=2)
    assert retry["svg_error"] and svg.read_bytes() == prior
    assert retry["runs"][1]["groups"] == run["groups"]
    assert retry["runs"][1]["rows_omitted"]


def test_samples_only_pool_when_requested(tmp_path):
    files = []
    for i, t in enumerate([1, 5]):
        path = tmp_path / f"OPPROF_{i}" / "OpBasicInfo.csv"
        path.parent.mkdir()
        path.write_text(f"Op Name,Device Id,Pid,Task Duration(us)\nA,0,12,{t}\n")
        files.append(path)
    args = ["inspect", *files, "--view", "samples"]
    assert call(tmp_path, *args)["group_count"] == 2
    result = call(tmp_path, *args, "--label", "same", "--brief")
    assert result["groups"][0]["stats_us"]["median"] == 3
    assert [x["duration_us"] for x in result["samples"]] == [1, 5]


def test_batch_compare_retains_mixed_observations_and_incomplete_inputs(tmp_path):
    d = tmp_path / "OPPROF_s1"
    d.mkdir()
    (d / "OpBasicInfo.csv").write_text(
        "Op Name,Task Duration(us),Device Id,Pid,Block Dim,Op Type\nDemo,7,0,20,2,vector\n"
    )
    (d / "ArithmeticUtilization.csv").write_text(
        "block_id,sub_block_id,aiv_simt_instructions\n0,vector0,0\n1,vector0,12\n"
    )
    (d / "PipeUtilization.csv").write_text(
        "block_id,sub_block_id,aiv_time(us),aiv_mte3_time(us)\n"
        "1,vector0,6,0\n0,vector0,5,0\n"
    )
    (d / "trace.json").write_text(
        '{"traceEvents":[{"name":"MTE3","ph":"X","pid":"core0.veccore0","tid":"MTE3","ts":0,"dur":1}]}'
    )
    (tmp_path / "capture.log").write_text("[WARN] may lose data\n")
    manifest = tmp_path / "cases.csv"
    manifest.write_text(
        "case,path,log,purpose\nfoo,OPPROF_s1,capture.log,diagnostic\nbar,missing,,timing\n"
    )
    args = [tmp_path, "--manifest", manifest]
    result = call(tmp_path, "compare", *args, "--brief")
    assert result["status"] == "partial" and "line 3" in result["issues"][0]
    assert (
        result["groups"][0]["values_us"] == [7] and not result["performance_eligible"]
    )
    (obs,) = result["observations"]
    assert obs["manifest_line"] == 2 and obs["warnings"][0]["line"] == 1
    assert obs["timelines"][0]["pipe_channels"]["MTE3"] == 1
    assert obs["pmu"]["pipe_stats"]["aiv_mte3_time(us)"] == [2, 0, 0, 0]
    field = "aiv_simt_instructions"
    assert obs["pmu"]["activity"][field]["positive"] == 1
    assert obs["pmu"]["activity"][field]["zero_time"]["aiv_time(us)"] == [1, 5, 5, 5]
    full = call(tmp_path, "inspect", d, "--view", "activity")
    assert full["activity"][field]["positive_blocks"] == {"vector0": "1"}
    assert (
        call(tmp_path, "inspect", d, "--view", "activity", "--brief")["activity"]
        == obs["pmu"]["activity"]
    )
    samples = call(tmp_path, "inspect", *args)
    assert "observations" not in samples and samples["samples"][0]["manifest_line"] == 2
    (d / "trace.json").write_text("{")
    broken = call(tmp_path, "compare", *args)
    assert broken["observations"][0]["timelines"][0]["status"] == "failed"
    assert broken["groups"][0]["stats_us"]["median"] == 7


def test_batch_query_does_not_ignore_other_selectors(tmp_path):
    manifest = tmp_path / "empty.csv"
    manifest.write_text("case,path\n")
    for opts in (
        (),
        ("--view", "pc"),
        ("--name", "K"),
        ("--label", "all"),
        ("--where", "x>0"),
        (tmp_path,),
    ):
        data = call(
            tmp_path, "inspect", tmp_path, *opts, "--manifest", manifest, code=2
        )
        assert data["status"] == "failed" and (data.get("reason") or data.get("issues"))


def _table(tmp_path, *options):
    return subprocess.run(
        [sys.executable, "-IB", str(ENTRY), *map(str, options), "--table"],
        check=True,
        cwd=tmp_path,
        text=True,
        capture_output=True,
    ).stdout


def test_table_shows_independent_groups_and_exact_observations(tmp_path):
    for number, duration in enumerate((1.000005, 11.2)):
        path = tmp_path / f"OPPROF_{number}"
        path.mkdir()
        (path / "OpBasicInfo.csv").write_text(
            f"Op Name,Device Id,Pid,Task Duration(us),Block Dim,Op Type\nK,0,{12 + number},{duration},4,vector\n"
        )
        (path / "PipeUtilization.csv").write_text(
            "block_id,sub_block_id,aiv_simt_instructions,aiv_time(us),aiv_mte3_time(us),aiv_vec_ratio\n"
            "0,vector0,10,2,0,0.25\n1,vector0,11,NA,0,0.75\n2,vector0,0,1,0,NA\n3,vector0,NA,1,NA,NA\n"
        )
    manifest = tmp_path / "index.csv"
    manifest.write_text("case,path,purpose\ns,OPPROF_0,timing\ns,OPPROF_1,timing\n")
    args = [tmp_path, "--manifest", manifest]
    output = _table(tmp_path, "compare", *args)
    assert "1.000005,11.2" in output and "12,13" in output
    assert output.count("aiv_simt_instructions 2/3 vector0=0-1") == 2
    assert "sum=21" in output and "us=2[n=1] zero_us=1" in output
    assert "vec_ratio=0.5" in output and "aiv_mte3_time(us)=0/3,0..0" in output
    assert "truncated" in _table(tmp_path, "compare", *args, "--limit", "1")
    timing = _table(tmp_path, "inspect", *args)
    assert "1.000005,11.2" in timing and "aiv_simt_instructions" not in timing
    one = _table(
        tmp_path, "inspect", "OPPROF_0", "--view", "activity", "--label", "X\nY"
    )
    assert "X\\nY" in one and "aiv_simt_instructions 2/3" in one
    assert "sum=21" in one and "OPPROF_0" in one
    (tmp_path / "OPPROF_0" / "PipeUtilization.csv").write_text(
        "block_id,sub_block_id,aiv_simt_instructions,aiv_time(us)\n0,vector0,0,6\n"
    )
    zero = _table(tmp_path, "inspect", tmp_path / "OPPROF_0", "--view", "activity")
    assert "0/1 zero_us=6" in zero
    assert call(tmp_path, "inspect", *args, "--table", "--deep", code=2)["reason"]
    assert call(tmp_path, "inspect", tmp_path, "--table", code=2)["reason"]


def test_table_ambiguous_and_broken_captures(tmp_path):
    for i in (1, 2):
        leaf = tmp_path / f"OPPROF_{i}"
        leaf.mkdir()
        (leaf / "ArithmeticUtilization.csv").write_text(
            "block_id,sub_block_id,aic_cube_total_instr_number\n0,cube0,2\n"
        )
    output = _table(tmp_path, "inspect", tmp_path, "--view", "activity")
    assert "ambiguous" in output and "OPPROF_1" in output and "OPPROF_2" in output
    assert "sum=2" not in output
    mixed = _table(tmp_path, "inspect", "bad", "OPPROF_2", "--view", "activity")
    assert "failed" in mixed and "sum=2" in mixed and "partial" in mixed
