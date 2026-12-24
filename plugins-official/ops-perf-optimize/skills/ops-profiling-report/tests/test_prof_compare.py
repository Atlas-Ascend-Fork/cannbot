# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Contradictory and missing performance observations remain individually visible."""

import json
import subprocess
import sys
from pathlib import Path

import prof_compare
import pytest

FIELD = "aiv_mte3_time(us)"


def _capture(folder, values):
    root = folder / "OPPROF_trial"
    root.mkdir(parents=True)
    (root / "PipeUtilization.csv").write_text(
        f"block_id,sub_block_id,{FIELD}\n"
        + "".join(f"{n},vector0,{val}\n" for n, val in enumerate(values))
    )
    (root / "OpBasicInfo.csv").write_text(
        "Op Name,Task Duration(us),Device Id,Pid,Block Dim\nTest,3,0,777,4\n"
    )
    return root


def _trace(root):
    path = root / "trace.json"
    path.write_text(
        json.dumps(
            {
                "traceEvents": [
                    {
                        "name": "MTE3",
                        "ph": "X",
                        "pid": f"core{i}.veccore0",
                        "tid": "MTE3",
                        "ts": 2.5,
                        "dur": 1.125,
                    }
                    for i in range(2)
                ]
            }
        )
    )
    return path


def test_conflicting_realms_and_shared_labels(tmp_path):
    d1, d2 = tmp_path / "first", tmp_path / "check"
    raw = _capture(d1, [0, "NA", 0])
    _trace(raw)
    _capture(d2, [1, 2, 3])
    (d1 / "log").write_text(
        "[777] Warm Up enabled. times:5\n[WARN] may lose dynamic instrumentation data\n"
    )
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    before = {p: p.read_bytes() for p in files}
    r = prof_compare.query([d1, d2], labels=["small"], limit=1)
    assert r["status"] == "ok" and r["performance_eligible"] is False
    a, b = r["runs"]
    assert a["label"] == b["label"] == "small"
    assert (
        a["samples"][0]["duration_us"] == 3
        and a["samples"][0]["conditions"]["warmup"] == 5
    )
    assert a["warnings"][0]["line"] == 2
    assert (
        a["pmu"]["pipes"][FIELD]["zero"] == 2
        and a["pmu"]["pipes"][FIELD]["missing"] == 1
    )
    assert a["timeline"]["pipe_channels"]["MTE3"] == 2
    assert a["timeline"]["clock_scope"] == "subcore"
    assert "timeline" not in b and b["pmu"]["pipes"][FIELD]["nonzero"] == 3
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_no_implicit_first_leaf_or_label_pooling(tmp_path):
    _capture(tmp_path / "a", [2])
    _capture(tmp_path / "b", [5])
    run = prof_compare.query([tmp_path], limit=1)["runs"][0]
    assert run["status"] == "ambiguous" and run["candidate_count"] == 2
    assert "pmu" not in run and "samples" not in run
    b = prof_compare.query([tmp_path], member="b/OPPROF_trial")["runs"][0]
    assert b["pmu"]["pipes"][FIELD]["min"] == 5
    with pytest.raises(ValueError, match="label"):
        prof_compare.query([tmp_path], labels=["extra", "labels"])


def test_explicit_log_trace_and_failed_inputs(tmp_path):
    path = _trace(tmp_path)
    error = tmp_path / "error.log"
    error.write_text("WARN dropped data\n")
    script = Path(prof_compare.__file__).with_name("prof.py")
    run = subprocess.run(
        [sys.executable, "-IB", script, "compare", path, error, tmp_path / "missing"],
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(run.stdout)
    a, b, c = result["runs"]
    assert result["status"] == "partial"
    assert a["timeline"]["pipe_channels"] == {"MTE3": 2}
    assert b["warnings"][0]["path"] == str(error)
    assert c["status"] == "unavailable" and c["issues"]


def test_zero_nonnumeric_and_invalid_sibling_trace(tmp_path):
    leaf = _capture(tmp_path, ["NA", "broken", 0])
    (leaf / "trace.json").write_text("{")
    run = prof_compare.query([leaf])["runs"][0]
    assert run["status"] == "partial"
    row = run["pmu"]["pipes"][FIELD]
    assert row["zero"] == row["valid"] == row["nonnumeric"] == row["missing"] == 1
    assert row["nonzero"] == 0
    assert "timeline" not in run and run["issues"]


def test_standalone_arithmetic_and_specialist(tmp_path):
    arith = tmp_path / "ArithmeticUtilization.csv"
    arith.write_text("block_id,sub_block_id,aic_cube_total_instr_number\n0,cube0,100\n")
    leaf = _capture(tmp_path / "other", [2])
    import report_contract

    report = report_contract.backend({"provider": "msopprof"}).tools.build_report(
        leaf, "example", None, tmp_path / "report"
    )
    a, b = prof_compare.query([arith, Path(report["report"])])["runs"]
    assert a["pmu"]["pipes"]["aic_cube_total_instr_number"]["max"] == 100
    assert b["samples"][0]["duration_us"] == 3
    assert b["samples"][0]["verified"] is False


def test_numbered_pmu_database_in_manifest_and_direct_evidence(tmp_path):
    import sqlite3
    from contextlib import closing

    leaf = tmp_path / "capture"
    leaf.mkdir()
    (leaf / "OpBasicInfo_1234.csv").write_text(
        "Op Name,Device Id,Pid,Task Duration(us)\nA,0,12,3\n"
    )
    with closing(sqlite3.connect(leaf / "summary_1234.db")) as conn:
        conn.executescript("""
            CREATE TABLE ArithmeticUtilization(block_id,sub_block_id,aiv_simt_instructions);
            INSERT INTO ArithmeticUtilization VALUES(1,'vector0',99);
        """)
    manifest = tmp_path / "cases.csv"
    manifest.write_text("case,path\nalpha,capture\n")
    result = prof_compare.batch(tmp_path, manifest, view="evidence")
    counter = "aiv_simt_instructions"
    assert result["observations"][0]["pmu"]["activity"][counter]["positive"] == 1
    assert prof_compare.query([leaf])["runs"][0]["pmu"]["pipes"][counter]["max"] == 99
