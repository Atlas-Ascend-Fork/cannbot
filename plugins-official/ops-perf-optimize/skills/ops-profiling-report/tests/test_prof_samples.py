# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Device sample statistics stay separate from collector costs and release decisions."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import report_contract
from prof_archive import HEAD, LAYOUTS, MAGIC
from prof_samples import query
from prof_stats import summarize


def basic(root, values, *, pid=11, mix=2, name="OpBasicInfo.csv"):
    root.mkdir(exist_ok=True, parents=True)
    f = root / name
    f.write_text(
        "Op Name,Pid,Device Id,Block Dim,Mix Block Dim,Current Freq,Rated Freq,Task Duration(us)\n"
        + "".join(f"Add_f16,{pid},0,1,{mix},1650,1650,{v}\n" for v in values)
    )
    return f


def network(root, value, name="op_summary.csv"):
    (root / "host").mkdir(exist_ok=True, parents=True)
    (root / "host/info.json").write_text('{"pid": 55}')
    (root / "device_0").mkdir(exist_ok=True)
    p = root / name
    p.write_text(
        "Device_id,Task ID,Stream ID,Op Name,Task Start Time(us),Task Duration(us)\n"
        f"0,3,9,Relu,1794904812628183.913,{value}\n"
    )
    return p


def test_statistics():
    assert summarize([], ["min", "mean", "std", "sum", "count"]) == {
        "min": None,
        "mean": None,
        "std": None,
        "sum": None,
        "count": 0,
    }
    assert summarize([42])["std"] is None
    a = summarize(
        [30, 10, 20], ["n", "mean", "std", "median", "p05", "p95", "p100", "sum"]
    )
    assert a == {
        "n": 3,
        "mean": 20,
        "std": 10,
        "median": 20,
        "p05": 11,
        "p95": 29,
        "p100": 30,
        "sum": 60,
    }
    with pytest.raises(ValueError, match="unknown statistic"):
        summarize([], ["p101"])


def test_single_and_many(tmp_path):
    src = [
        basic(tmp_path / f"OPPROF_{i}", [v], pid=10 + i)
        for i, v in enumerate([6.005, 5.677, 6.071, 5.674, 16.518])
    ]
    assert query([tmp_path])["group_count"] == 5
    q = query(src, labels=["small"], limit=1)
    assert q["truncated"] and len(q["samples"]) == 1
    (g,) = q["groups"]
    assert g["sample_count"] == 5 and g["capture_count"] == 5
    st = g["stats_us"]
    assert (st["median"], st["max"], st["n"]) == (6.005, 16.518, 5)
    assert not q["performance_eligible"]
    assert "classification" not in g
    assert query(src, labels=["s", "s", "s", "m", "m"])["group_count"] == 2
    with pytest.raises(ValueError, match="label"):
        query(src, labels=["s", "m"])


def test_diagnostics_and_warmup(tmp_path):
    a, b, c, d = [tmp_path / r for r in "abcd"]
    for path in [a, b, c, d]:
        basic(path / "OPPROF_1", [1], mix=4 if path == d else 2)
    (a / "log").write_text("[11] Warm Up enabled. times:0\n")
    (b / "log").write_text("[22] Warm Up enabled. times:5\n")
    (c / "OPPROF_1" / "PipeUtilization.csv").touch()
    q = query([a, b, c, d], labels=["sample"])
    assert q["group_count"] == 4
    cond = [s["conditions"] for s in q["samples"]]
    assert cond[0]["warmup"] == 0 and cond[1]["warmup"] is None
    assert cond[2]["coverage"] == "pmu_or_trace"
    assert cond[2]["cache"] is None
    assert q["samples"][-1]["mix_block_dim"] == 4


def test_unrelated_metrics_not_used(tmp_path):
    for i in (1, 2):
        basic(tmp_path, [1], name=f"OpBasicInfo_{i}.csv")
    (tmp_path / "PipeUtilization_2.csv").touch()
    q = query([tmp_path], member="OpBasicInfo_1.csv")
    assert q["samples"][0]["conditions"]["observed"] == []


def test_filter_and_invalid(tmp_path):
    f = basic(tmp_path, [0, "NA", 8])
    assert query([f], name="Add")["candidate_names"] == ["Add_f16"]
    a = query([f], name="Add_f16", occurrence=2)
    assert a["samples"][0]["line"] == 4
    b = query([f, f, tmp_path / "missing"], labels=["small"])
    assert b["status"] == "partial" and b["sample_count"] == 3
    assert b["groups"][0]["stats_us"]["n"] == 1


def test_report_preserves_selected_ordinal(tmp_path):
    f = basic(tmp_path / "raw", [3, 4])
    tools = report_contract.backend({"provider": "msopprof"}).tools
    report = tools.build_report(
        f, "x", None, tmp_path / "out", occurrence=1, publish=False
    )
    p = tmp_path / "profile-report.json"
    p.write_text(json.dumps(report))
    (r,) = query([p], occurrence=1)["samples"]
    assert (r["duration_us"], r["line"], r["verified"]) == (4, 3, False)


def test_reports_keep_conditions(tmp_path):
    paths = []
    for i, preset in enumerate(("default", "full")):
        f = basic(tmp_path / f"raw{i}", [1])
        tools = report_contract.backend({"provider": "msopprof"}).tools
        report = tools.build_report(
            f,
            "x",
            None,
            tmp_path / "out",
            publish=False,
            protocol={"set": preset, "warmup": 0, "replay_mode": "kernel"},
        )
        p = tmp_path / f"report{i}.json"
        p.write_text(json.dumps(report))
        paths.append(p)
    q = query(paths, labels=["trial"])
    assert q["group_count"] == 2
    assert q["samples"][1]["conditions"]["set"] == "full"


def test_multi_source(tmp_path):
    a = network(tmp_path / "a", 2)
    b = network(tmp_path / "b", 4)
    q = query([tmp_path], labels=["x"])
    assert q["groups"][0]["stats_us"]["median"] == 3
    assert query([tmp_path], capture="b")["samples"][0]["source"] == str(b)
    assert query([tmp_path], capture="a")["samples"][0]["source"] == str(a)


@pytest.mark.parametrize("as_dir", [False, True])
def test_duplicate_export(tmp_path, as_dir):
    a = network(tmp_path, 2)
    b = network(tmp_path, 2, "op_summary_b.csv")
    dirs = [tmp_path] if as_dir else [a, b]
    q = query(dirs, labels=["x"])
    assert q["status"] == "partial" and q["groups"][0]["stats_us"]["n"] == 1
    network(tmp_path, 3, "op_summary_b.csv")
    assert query(dirs, labels=["x"])["groups"][0]["stats_us"]["n"] == 0


def test_packed_jsonl(tmp_path):
    text = b'{\n{"category":"OpInfoSummary","Op Name":"X","Task Duration(us)":2,"Device Id":0}\n'
    entry = LAYOUTS[160][0]
    start = HEAD.size + entry.size
    payload = (
        HEAD.pack(MAGIC, 65536, 1, HEAD.size, 1, entry.size, 0, start + len(text))
        + entry.pack(MAGIC, b"summary.jsonl", 3, 0, 0, len(text), start)
        + text
    )
    p = tmp_path / "sample.npu-rep"
    p.write_bytes(payload)
    q = query([p], member="summary.jsonl")
    assert q["status"] == "partial"
    (r,) = q["samples"]
    assert r["member"] == "summary.jsonl" and r["line"] == 2 and r["duration_us"] == 2
    assert p.read_bytes() == payload


def test_offline_cli(tmp_path):
    paths = [basic(tmp_path / str(i), [i]) for i in (1, 2)]
    script = Path(__file__).resolve().parents[1] / "scripts/prof.py"
    raw = subprocess.check_output(
        [
            sys.executable,
            "-BI",
            script,
            "inspect",
            *paths,
            "--view",
            "samples",
            "--label",
            "common",
        ],
        cwd=tmp_path,
        env={},
    )
    assert json.loads(raw)["groups"][0]["stats_us"]["median"] == 1.5
