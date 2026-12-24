# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read-only inventory, multiple profiles and negative coverage checks."""

import gzip
import json
import sqlite3
from contextlib import closing

import pytest
from prof_index import inspect_path
from test_prof_archive import pack


def large_archive_manifest():
    return json.dumps(
        {
            "objects": [
                {"name": "KernelInfo", "file": "KernelInfo.csv", "row_count": 2},
                {"name": "DispatchTime", "file": "DispatchTime.csv", "row_count": 42},
            ]
        }
    ).encode()


def test_look_inside_large_archive_without_reading_all(tmp_path):
    path = tmp_path / "run.data"
    ops = large_archive_manifest()
    leaf = pack(
        ("manifest.json", 2, ops),
        ("KernelInfo.csv", 4, b"name\nA\n"),
        ("TraceBubbles.csv", 4, b"bubble\n"),
        ("PipeUtilizationHist.csv", 4, b"PipeName,Utilization\n"),
        ("blob", 6, b"x" * 1024 * 1024),
    )
    path.write_bytes(
        pack(
            ("sim.npu.rep", 1, leaf),
            ("other.npu.rep", 1, pack(("summary.db", 5, b"bad"))),
        )
    )
    report = inspect_path(path)
    assert report["status"] == "ok"
    assert report["object_count"] == 2 and report["member_count"] == 6
    assert report["index_bytes"] == 36 * 3 + 160 * 8 + len(ops)
    assert report["source"] == "Unknown" and not report["performance_eligible"]
    first, second = report["objects"]
    assert first["profile"] == "emulate" and second["profile"] == "unknown"
    assert first["manifest"]["missing_positive"] == 1
    assert first["manifest"]["missing"] == ["DispatchTime.csv"]
    assert first["manifest"]["extra_csv"] == [
        "PipeUtilizationHist.csv",
        "TraceBubbles.csv",
    ]
    assert (
        first["candidate_views"] == ["hotspots", "sim-coverage"]
        and not second["candidate_views"]
    )
    assert "details" not in first
    deep = inspect_path(path, member="sim.npu.rep", deep=True)
    assert deep["status"] == "partial" and deep["object_count"] == 1
    fields = deep["objects"][0]["details"]
    assert (
        fields["KernelInfo.csv"]["declared_rows"] == 2
        and fields["KernelInfo.csv"]["rows"] == 1
    )
    assert fields["TraceBubbles.csv"]["rows"] == 0
    one = inspect_path(path, member="sim.npu.rep/TraceBubbles.csv", deep=True)
    assert one["object_count"] == one["member_count"] == 1
    assert inspect_path(path, member="absent")["issues"]


def test_unknown_signature_and_disguised_input(tmp_path):
    path = tmp_path / "upstream.npu-rep"
    path.write_bytes(b"visualize")
    result = inspect_path(path)
    assert result["kind"] == "unknown" and result["issues"]
    path.write_bytes(b"cann-rep")
    assert inspect_path(path)["kind"] == "cann-rep"
    path.write_bytes(b"npu-rep\0")
    assert inspect_path(path)["status"] == "partial"


def test_table_signals_are_independent_of_names(tmp_path):
    db = tmp_path / "summary.db"
    with closing(sqlite3.connect(db)) as c, c:
        c.executescript("""
            CREATE TABLE FieldUnitMap(field_name TEXT,unit TEXT);
            INSERT INTO FieldUnitMap VALUES ('aiv_time','us');
            CREATE TABLE PipeUtilization(aiv_time REAL, ratio REAL);
            INSERT INTO PipeUtilization VALUES (0,NULL);
            INSERT INTO PipeUtilization VALUES (1,NULL);
            CREATE TABLE "odd""name" ("a""b");
        """)
    root = tmp_path / "run.npu-rep"
    root.write_bytes(
        pack(
            ("summary.db", 5, db.read_bytes()),
            ("summary.jsonl", 3, b'{"category":"OpInfoSummary","Op Name":"relu"}\n'),
            ("PipeUtilization.csv", 4, b"aiv_time(us),ratio,\n0.000,NA,\n1,NA,\n"),
        )
    )
    view = inspect_path(root, deep=True)["objects"][0]
    assert view["profile"] == "compute" and view["candidate_views"] == ["pipes"]
    assert view["op_info"]["Op Name"] == "relu"
    tables = view["details"]["summary.db"]["tables"]
    assert tables['odd"name']["rows"] == 0
    fields = tables["PipeUtilization"]["fields"]
    assert fields["aiv_time"] == {"unit": "us", "zero": 1, "non_null": 2}
    assert fields["ratio"] == {"zero": 0, "non_null": 0}
    assert (
        fields["aiv_time"]
        == view["details"]["PipeUtilization.csv"]["fields"]["aiv_time(us)"]
    )
    db.rename(tmp_path / "unnamed")
    assert inspect_path(tmp_path / "unnamed", deep=True)["kind"] == "sqlite"


@pytest.mark.parametrize(
    "name,document,report_type",
    [
        (
            "kernel-inventory.json",
            {"reviewed": False, "target_layout": None, "kernel_alignment": []},
            "inventory",
        ),
        (
            "profile-report.json",
            {"reviewed": True, "kernel_alignment": []},
            "initial_alignment",
        ),
        (
            "profile-report.json",
            {"provider": "msprof", "measurements": []},
            "specialist",
        ),
        (
            "report.json",
            {"kind": "consolidated_profile_report", "children": []},
            "consolidated",
        ),
    ],
)
def test_report_uses_content(tmp_path, name, document, report_type):
    path = tmp_path / name
    path.write_text(json.dumps(document))
    report = inspect_path(path)
    assert report["kind"] == "report"
    assert report["objects"][0]["descriptions"][name]["report_type"] == report_type


@pytest.mark.parametrize("wrapped", [False, True])
def test_trace_content_and_gzip(tmp_path, wrapped):
    p = tmp_path / "sample.json"
    events = [{"ph": "X", "ts": 1, "dur": 2}, {"ph": "i", "ts": 3}]
    p.write_text(json.dumps({"traceEvents": events} if wrapped else events))
    assert inspect_path(p)["kind"] == "trace"
    gz = tmp_path / "copy.json.gz"
    gz.write_bytes(gzip.compress(p.read_bytes()))
    r = inspect_path(gz, deep=True)
    assert r["kind"] == "trace"
    assert r["objects"][0]["details"][gz.name]["complete_events"] == 1


def test_target_file_never_scans_siblings(tmp_path, monkeypatch):
    folder = tmp_path / "PROF_01" / "out"
    folder.mkdir(parents=True)
    csv = folder / "op_summary_0.csv"
    csv.write_text("Task ID,Stream ID,Op Name\n1,2,Relu\n")
    (folder / "profile-report.json").write_text("{")
    report = inspect_path(tmp_path)
    assert report["status"] == "partial"
    assert report["objects"][0]["capture"] == "PROF_01"
    monkeypatch.setattr("os.scandir", lambda path: pytest.fail("unexpected scan"))
    row = inspect_path(csv, deep=True)["objects"][0]
    assert row["profile"] == "msprof" and row["op_names"] == ["Relu"]
    assert row["members"] == [csv.name]


def test_large_trace_does_not_report_incomplete_when_expanded(tmp_path):
    path = tmp_path / "example.trace.json"
    path.write_text(json.dumps([{"ph": "X", "ts": x, "dur": 3} for x in range(5500)]))
    assert inspect_path(path)["status"] == "partial"
    deep = inspect_path(path, deep=True)
    assert deep["status"] == "ok" and deep["kind"] == "trace"
    assert deep["objects"][0]["details"][path.name]["events"] == 5500


def test_manifest_alone_does_not_prove_missing_siblings(tmp_path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "objects": [
                    {"name": "KernelInfo", "file": "KernelInfo.csv", "row_count": 2}
                ]
            }
        )
    )
    assert inspect_path(manifest)["objects"][0]["manifest"] == {
        "named": 1,
        "members_checked": False,
    }
    assert inspect_path(tmp_path)["objects"][0]["manifest"]["missing_positive"] == 1


def test_multiple_summary_candidates_keep_identity_unknown(tmp_path):
    p = tmp_path / "summary.jsonl"
    p.write_text(
        '{"category":"OpInfoSummary","Op Name":"a"}\n{"category":"OpInfoSummary","Op Name":"b"}'
    )
    result = inspect_path(p)
    item = result["objects"][0]
    assert result["source"] == "Unknown" and item["op_count"] == 2
    assert [r["Op Name"] for r in item["op_candidates"]] == ["a", "b"]
    assert "op_info" not in item


def test_mixed_layout_and_missing_member(tmp_path):
    p = tmp_path / "report.npu-rep"
    p.write_bytes(
        pack(
            ("summary.jsonl", 3, b'{"category":"OpInfoSummary"}\n'),
            ("manifest.json", 2, b'{"profile":"emulate","schemaVersion":1}'),
        )
    )
    result = inspect_path(p)
    assert result["source"] == "Unknown" and result["objects"][0]["profile"] == "mixed"
    assert inspect_path(p, member="absent")["candidates"] == ["."]


def test_failed_member_leaves_valid_rows_available(tmp_path):
    p = tmp_path / "report.npu-rep"
    p.write_bytes(
        pack(
            ("summary.db", 5, b""),
            ("bad.csv", 4, b'field\n"unterminated\n'),
            ("good.csv", 4, b"field\n0\n"),
        )
    )
    result = inspect_path(p, deep=True)
    assert result["status"] == "partial"
    details = result["objects"][0]["details"]
    assert "empty database" in details["summary.db"]["issue"]
    assert "issue" in details["bad.csv"] and details["good.csv"]["rows"] == 1
    with pytest.raises(ValueError, match="limit"):
        inspect_path(p, deep=True, limit=2**79)


@pytest.mark.parametrize("variant", ["selected", "single", "invocation", "multiple"])
def test_saved_selection_is_only_a_preview(tmp_path, variant):
    p = tmp_path / "profile-report.json"
    path = "x" * 1024 + "/2/OpBasicInfo.csv"
    row = {"source": {"path": path}, "duration_us": 2.5, "line": 2}
    saved = {"provider": "msopprof", "measurements": [], "records": [{}, {}, row]}
    if variant == "selected":
        saved["selected_record"] = row
    elif variant == "single":
        saved.update(records=[row], timing={"duration_us": 2.5})
    else:
        count = 2 if variant == "multiple" else 1
        saved.update(invocation={"records": [row] * count, "duration_us": 2.5 * count})
    p.write_text(json.dumps(saved))
    result = inspect_path(p)
    info = result["objects"][0]["descriptions"][p.name]
    assert info["verified"] is False
    if variant == "multiple":
        assert info["selected_count"] == 2 and info["duration_us"] == 5
        assert "selected_path" not in info
    else:
        assert info["selected_count"] == 1 and info["duration_us"] == 2.5
        assert info["line"] == 2 and info["selected_path"] == path[-512:]
        assert info["path_truncated"]
