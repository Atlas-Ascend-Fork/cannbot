# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline row selection, exact-name hints and cross-capture identity."""

import copy
import json
import subprocess
import sys
from pathlib import Path

import prof_launches
import pytest
from msopprof_fixture import backend, captured

tools = backend.tools
NAME = "Add_FLOAT16_high_performance_9"


def basic(path, name=NAME, durations=(1,), pid=9):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "Op Name,Task Duration(us),Device Id,Pid\n"
        + "".join(f"{name},{us},0,{pid}\n" for us in durations)
    )
    return path


def cli(*argv, code=0):
    run = subprocess.run(
        [sys.executable, "-I", tools.__file__, *argv],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == code, run.stdout + run.stderr
    return json.loads(run.stdout)


@pytest.fixture
def numeric_launches(tmp_path):
    root = tmp_path / "raw"
    source = []
    for i in range(11):
        path = root / "OPPROF_1" / "sym" / str(i) / f"OpBasicInfo_{100 - i}.csv"
        source.append(basic(path, durations=(10 + i,)))
    return root, source


def test_realistic_name_order_and_location(tmp_path, numeric_launches):
    root, source = numeric_launches
    raw = tools.inspect_collection(root)
    assert raw["records"][2]["duration_us"] == 20
    query = prof_launches.query(root, name=NAME, occurrence=2)
    assert query["selected"]["source"] == str(source[2])
    assert query["selected"]["line"] == 2
    assert query["selected"]["runtime"] == "sym"
    assert query["selected"]["group_size"] == 11
    assert query["selected"]["occurrence"] == 2
    assert query["selected"]["duration_us"] == 12
    short = cli("inspect", root, "--launches", "--name", "Add", "--occurrence", "2")
    assert short["status"] == "ambiguous" and "selected" not in short
    assert short["launches"][0]["name"] == NAME
    for args in [("--op-name", "Add", "--brief"), ("--op-name", "Add", "--launches")]:
        found = cli("inspect", root, *args)
        assert found["name_candidates"][NAME][0] == str(source[0])
    msg = cli(
        "report",
        root,
        "--case-id",
        "bad",
        "--op-name",
        "Add",
        "--occurrence",
        "2",
        "--out",
        tmp_path / "wrong",
        code=2,
    )
    assert NAME in msg["reason"] and not (tmp_path / "wrong").exists()
    assert raw == tools.inspect_collection(root)


def test_exact_name_report_and_replay(tmp_path, numeric_launches):
    root, source = numeric_launches
    raw = tools.inspect_collection(root)
    query = prof_launches.query(root, name=NAME, occurrence=2)
    valid = cli(
        "report",
        root,
        "--case-id",
        "ok",
        "--op-name",
        NAME,
        "--occurrence",
        "2",
        "--brief",
        "--out",
        tmp_path / "report",
    )
    summary = valid["selection"]
    assert (summary["available"], summary["selected"]) == (11, 1)
    assert summary["locations"][0]["occurrence"] == 2
    stored = json.loads(Path(valid["report"]).read_text())
    assert stored["records"] == [raw["records"][3]]
    assert stored["selection"] == summary
    assert not stored["performance_eligible"] and "invocation" not in stored
    backend.validate_report(stored)
    md = (tmp_path / "report/性能分析报告.md").read_text()
    assert "组内序号 2" in md and str(source[2]) + ":2" in md
    assert cli("inspect", root, "--occurrence", "2")["records"] == stored["records"]
    assert (
        cli(
            "report",
            root,
            *query["report_args"],
            "--out",
            tmp_path / "replay",
            "--case-id",
            "ok",
        )["records"]
        == stored["records"]
    )
    assert raw == tools.inspect_collection(root)
    forged = copy.deepcopy(stored)
    forged["selection"]["locations"][0]["source"] = str(source[10])
    with pytest.raises(ValueError, match="selection"):
        backend.validate_report(forged)


def test_group_local_occurrence_and_cross_capture_pid_reuse(tmp_path):
    root = tmp_path / "raw"
    for cap in ["OPPROF_a", "OPPROF_b"]:
        basic(root / cap / "OpBasicInfo.csv", durations=(10, 20, 30))
    shown = prof_launches.query(root, occurrence=2, limit=1)
    assert (
        shown["status"] == "ambiguous" and shown["matched"] == 2 and shown["truncated"]
    )
    assert "selected" not in shown
    assert len(cli("inspect", root, "--brief")["kernels"]) == 2
    with pytest.raises(ValueError, match="Multiple launch groups"):
        tools.build_report(root, "ambiguous", None, tmp_path / "bad", occurrence=2)
    good = tools.build_report(
        root, "x", None, tmp_path / "ok", occurrence=2, capture="OPPROF_b"
    )
    assert good["selection"]["locations"][0]["capture"] == str(root / "OPPROF_b")
    assert good["records"][0]["line"] == 4
    assert good["timing"]["duration_us"] == 30
    for idx in (-1, 3):
        with pytest.raises(ValueError, match="occurrence"):
            tools.build_report(
                root, "x", None, tmp_path / "bad", occurrence=idx, capture="OPPROF_b"
            )
    assert prof_launches.query(root, capture="missing")["status"] == "no_match"
    assert not (tmp_path / "bad").exists()


def test_one_csv_and_partial_input_do_not_guess_missing_ordinal(tmp_path, monkeypatch):
    root = tmp_path / "raw"
    p = basic(root / "sym/0/OpBasicInfo.csv", durations=(10, 20, 30))
    broken = root / "sym/1/OpBasicInfo.csv"
    broken.parent.mkdir()
    broken.write_text("broken\n")
    view = prof_launches.query(root, occurrence=1)
    assert "selected" not in view and view["status"] == "partial"
    assert str(broken) in str(view["issues"])
    monkeypatch.setattr(Path, "rglob", lambda *_: pytest.fail("No sibling traversal"))
    selected = prof_launches.query(p, occurrence=1)["selected"]
    assert selected["line"] == 3 and selected["order"] == "line"
    report = tools.build_report(p, "case", None, tmp_path / "report", line=3)
    assert report["selection"]["available"] == 3
    assert report["selection"]["locations"][0]["line"] == 3
    with pytest.raises(ValueError, match="line or an occurrence"):
        tools.build_report(p, "case", None, tmp_path / "bad", line=3, occurrence=1)


def test_mixed_providers_catalog_keeps_both(tmp_path):
    basic(tmp_path / "op/OpBasicInfo.csv")
    profile = tmp_path / "net/PROF_test"
    (profile / "host").mkdir(parents=True)
    (profile / "device_0").mkdir()
    (profile / "host/info.json").write_text('{"pid": 10}')
    (profile / "op_summary.csv").write_text(
        "Device_id,Task ID,Stream ID,Op Name,Task Start Time(us),Task Duration(us)\n"
        "0,1,1,Mul,120,3\n"
    )
    view = prof_launches.query(tmp_path)
    assert {item["provider"] for item in view["launches"]} == {"msopprof", "msprof"}
    assert "selected" not in view
    assert prof_launches.query(tmp_path, name="Mul")["selected"]["duration_us"] == 3
    assert prof_launches.query(tmp_path, name=NAME)["selected"]["duration_us"] == 1
    with pytest.raises(ValueError, match="positive"):
        prof_launches.query(tmp_path, limit=0)


def test_bound_summary_targets_the_selected_row_and_old_report_is_accepted(
    tmp_path, monkeypatch
):
    _, _, _, report = captured(tmp_path, monkeypatch, kernel="A", occurrence=1)
    brief = tools.overview(report)
    selected = brief["selection"]["locations"][0]
    assert selected["line"] == 3 and selected["occurrence"] == 1
    assert brief["selection"]["available"] == 2
    assert report["selected_record"] == report["records"][1]
    assert "（选中）" in (tmp_path / "report/性能分析报告.md").read_text()
    legacy = copy.deepcopy(report)
    legacy.pop("selection")
    backend.validate_report(legacy)
    report["selection"]["locations"][0]["line"] = 2
    with pytest.raises(ValueError, match="selection"):
        backend.validate_report(report)


def test_identity_is_metadata_and_no_bound_invocation_is_invented(tmp_path):
    p = basic(tmp_path / "raw/OpBasicInfo.csv", durations=(12, 13))
    report = tools.build_report(
        p, "x", None, tmp_path / "out", identity={"occurrence": 1}
    )
    assert "metadata" in report["selection_note"]
    assert len(report["records"]) == 2
    assert "selection" not in report and "invocation" not in report
    assert "metadata" in (tmp_path / "out/性能分析报告.md").read_text()


def test_partial_name_after_line_and_capture_filters(tmp_path):
    root = tmp_path / "raw"
    csv = basic(root / "OPPROF_both/OpBasicInfo.csv", name="A")
    with csv.open("a") as stream:
        stream.write("B,9,0,9\n")
    basic(root / "OPPROF_b/OpBasicInfo.csv", name="B")
    args = ["--op-name", "A", "--op-name", "B"]
    result = cli(
        "report",
        root,
        *args,
        "--capture",
        "OPPROF_b",
        "--case-id",
        "partial",
        "--out",
        tmp_path / "partial",
    )
    assert result["status"] == "incomplete"
    assert result["missing_op_names"] == ["A"]
    assert [r["op_name"] for r in result["records"]] == ["B"]
    for src, selector in [
        (csv, ["--line", "2"]),
        (root, ["--capture", "OPPROF_b", "--occurrence", "0"]),
    ]:
        failure = cli(
            "report",
            src,
            *args,
            *selector,
            "--case-id",
            "bad",
            "--out",
            tmp_path / "bad",
            code=2,
        )
        assert "missing" in failure["reason"]
        assert not (tmp_path / "bad").exists()


def test_occurrence_replayed_from_original_rows(tmp_path):
    source = basic(tmp_path / "raw/OpBasicInfo.csv", durations=(1, 2))
    report = tools.build_report(
        source.parent,
        "x",
        [NAME],
        tmp_path / "out",
        occurrence=0,
        capture=".",
        basic_info=source,
        device=0,
    )
    assert report["selector"] == {
        "op_names": [NAME],
        "capture": ".",
        "device": 0,
        "basic_info": str(source),
        "occurrence": 0,
    }
    backend.validate_report(report)
    report["selector"]["occurrence"] = 1
    report["selection"]["locations"][0]["occurrence"] = 1
    with pytest.raises(ValueError, match="selection"):
        backend.validate_report(report)


def test_partial_query_never_selects_requested_subset(tmp_path):
    path = basic(tmp_path / "raw/OpBasicInfo.csv", name="A")
    view = cli("inspect", path, "--launches", "--op-name", "A", "--op-name", "B")
    assert view["status"] == "partial"
    assert "selected" not in view and view["matched"] == 1
