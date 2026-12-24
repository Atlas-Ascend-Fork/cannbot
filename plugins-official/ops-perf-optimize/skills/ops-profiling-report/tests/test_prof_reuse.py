# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Protect prior reports and expose overlaps without merging launch identities."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import prof_reuse
import profile_report
import pytest
import report_common
from msprof_fixture import FIXTURE, NAMES

ROOT = Path(__file__).resolve().parents[1]
OP = ROOT / "tools/tool-msopprof/scripts/msopprof_tools.py"
NETWORK = ROOT / "tools/tool-msprof/scripts/msprof_tools.py"
MOTHER = ROOT / "scripts/profile_report.py"
REPORT = "profile-report.json"
MARKDOWN = "性能分析报告.md"


def invoke(*args, code=0):
    result = subprocess.run(
        [sys.executable, "-I", "-B", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def snapshot(out):
    return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in out.iterdir()}


def basic(root):
    root.mkdir()
    path = root / "OpBasicInfo.csv"
    path.write_text("Op Name,Task Duration(us),Device Id,Pid\nAdd,3,0,11\nAdd,7,0,11\n")
    return path


def network(root, pid):
    (root / "device_1").mkdir(parents=True)
    (root / "host").mkdir()
    (root / "host/info.json").write_text(json.dumps({"pid": pid}))
    shutil.copyfile(FIXTURE / "op_summary.csv", root / "op_summary.csv")


def test_reuse_is_opt_in_and_preserves_edits_and_unfinished_outputs(tmp_path):
    root, out = tmp_path / "raw", tmp_path / "report"
    basic(root)
    args = [OP, "report", root, "--case-id", "first", "--out", out, "--occurrence", 0]
    invoke(*args)
    original = snapshot(out)
    invoke(*args, code=2)
    result = invoke(*args, "--brief", "--reuse")
    assert result["publication"] == {"status": "reused"}
    assert result["selection"]["selected"] == 1
    assert snapshot(out) == original

    # A different row of the same CSV is a different selection.
    conflict = invoke(*args[:-1], 1, "--reuse", code=2)
    assert "selectors" in conflict["reason"] and "report-2" in conflict["reason"]
    assert snapshot(out) == original
    (tmp_path / "report-2").mkdir()
    extra = root / "other.csv"
    extra.write_text("a,b\n1,2\n")
    conflict = invoke(*args, "--reuse", code=2)
    assert "evidence" in conflict["reason"] and "report-3" in conflict["reason"]
    extra.unlink()
    assert snapshot(out) == original

    (out / MARKDOWN).write_text("local notes")
    edited = snapshot(out)
    invoke(*args, "--reuse", code=2)
    assert snapshot(out) == edited
    (out / REPORT).unlink()
    assert "missing" in invoke(*args, "--reuse", code=2)["reason"]
    assert snapshot(out) == {MARKDOWN: edited[MARKDOWN]}


def test_msprof_and_mother_recheck_their_inputs(tmp_path):
    raw, out = tmp_path / "raw", tmp_path / "network"
    network(raw, 123)
    identity = tmp_path / "identity.json"
    identity.write_text('{"kernels":"all"}')
    args = [
        NETWORK,
        "report",
        raw,
        "--case-id",
        "a",
        "--out",
        out,
        "--identity",
        identity,
        "--reuse",
    ]
    assert invoke(*args)["publication"]["status"] == "created"
    original = snapshot(out)
    assert invoke(*args, "--brief")["publication"]["status"] == "reused"
    assert snapshot(out) == original

    analysis = tmp_path / "analysis.json"
    analysis.write_text('{"findings":["a"]}')
    combined = tmp_path / "combined"
    merge = [
        MOTHER,
        "--report",
        out / REPORT,
        "--out",
        combined,
        "--analysis",
        analysis,
        "--reuse",
    ]
    assert invoke(*merge)["publication"]["status"] == "created"
    old = snapshot(combined)
    assert invoke(*merge)["publication"]["status"] == "reused"
    analysis.write_text('{"findings":["b"]}')
    assert "findings" in invoke(*merge, code=2)["reason"]
    assert snapshot(combined) == old
    csv = raw / "op_summary.csv"
    csv.write_text(csv.read_text().replace("5.415", "5.416"))
    assert "evidence" in invoke(*args, code=2)["reason"]
    invoke(*merge, code=2)
    assert snapshot(out) == original and snapshot(combined) == old


def test_reuse_requires_compatible_versions_and_regular_files(tmp_path, monkeypatch):
    with report_common.report_reuse(True):
        report_common.write_report_files(tmp_path, {}, ["first"])
    prior = snapshot(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(prof_reuse, "PUBLICATION_VERSION", "parser=3 renderer=1")
        with (
            report_common.report_reuse(True),
            pytest.raises(ValueError, match="version"),
        ):
            report_common.write_report_files(tmp_path, {}, ["first"])
    assert snapshot(tmp_path) == prior
    path = tmp_path / REPORT
    path.rename(tmp_path / "other")
    path.symlink_to("other")
    with (
        report_common.report_reuse(True),
        pytest.raises(ValueError, match="non-regular"),
    ):
        report_common.write_report_files(tmp_path, {}, ["first"])
    assert path.is_symlink()


def overlapping_reports(tmp_path):
    raw = tmp_path / "raw"
    network(raw / "a", 111)
    network(raw / "b", 222)  # Equal CSV bytes, two separate sources.
    reports = []
    for i, (folder, targets) in enumerate(
        [
            (raw / "a", "all"),
            (raw / "b", "all"),
            (
                raw,
                [
                    {"name": NAMES[0], "occurrence": 0},
                    {"name": NAMES[1], "occurrence": 1},
                ],
            ),
        ]
    ):
        dest = tmp_path / f"child{i}"
        args = tmp_path / "identity.json"
        args.write_text(json.dumps({"kernels": targets}))
        invoke(
            NETWORK,
            "report",
            folder,
            "--identity",
            args,
            "--out",
            dest,
            "--case-id",
            str(i),
        )
        reports.append(dest / REPORT)
    return reports


def test_report_overlap_distinguishes_references_and_copies(tmp_path):
    reports = overlapping_reports(tmp_path)
    combined = tmp_path / "combined"
    result = profile_report.consolidate(reports, combined)
    info = result["overlap"]
    assert info["report_refs"] == info["distinct_reports"] == 3
    assert info["measurement_refs"] == 12 and info["selected_refs"] == 8
    assert info["distinct_measurement_rows"] == info["distinct_selected_rows"] == 6
    assert len(info["shared_rows"]) == 6
    assert len(info["possible_source_copies"]) == 1
    assert sum(r["selected"] for r in result["measurements"]) == 8
    assert len(result["invocations"]) == 3
    assert "来源交叠" in (combined / MARKDOWN).read_text()
    copy = tmp_path / "copy.json"
    shutil.copyfile(reports[2], copy)
    result = profile_report.consolidate(
        [reports[2], reports[2], copy], tmp_path / "again"
    )
    info = result["overlap"]
    assert info["duplicate_reports"] == [{"path": str(reports[2]), "reports": [1, 2]}]
    assert len(info["possible_report_copies"]) == 1
    assert info["selected_refs"] == 6 and info["distinct_selected_rows"] == 2
    assert len(result["invocations"]) == 3


def test_offline_csv_choices_are_not_identical_even_with_same_evidence(tmp_path):
    path = basic(tmp_path / "raw")
    reports = []
    for line in [2, 3]:
        dest = tmp_path / str(line)
        invoke(OP, "report", path, "--line", line, "--case-id", "a", "--out", dest)
        reports.append(dest / REPORT)
    result = profile_report.consolidate(reports, tmp_path / "combined")
    assert result["overlap"]["selected_refs"] == 2
    assert result["overlap"]["distinct_selected_rows"] == 2
    assert not result["overlap"]["shared_rows"]
    assert result["invocations"] == []


@pytest.mark.parametrize("different", [True, False])
def test_observed_alignment_does_not_combine_reused_pids(tmp_path, different):
    runtime = tmp_path / "runtime"
    network(runtime, 111)
    (runtime / "task_time.csv").write_text(
        "Device_id,stream_id,task_id,task_start(us),kernel_name\n"
        "1,61,6,1794904812628183.913,AddKernel\n"
    )
    detail = tmp_path / "detail"
    for i, capture in enumerate(["OPPROF_A", "OPPROF_B" if different else "OPPROF_A"]):
        folder = detail / capture / "AddKernel" / str(i)
        folder.mkdir(parents=True)
        (folder / "OpBasicInfo.csv").write_text(
            "Op Name,Task Duration(us),Device Id,Pid\nAddKernel,2,1,77\n"
        )
    reports = []
    for tool, root in [(NETWORK, runtime), (OP, detail)]:
        out = tmp_path / tool.stem
        invoke(tool, "report", root, "--case-id", "case", "--out", out)
        reports.append(out / REPORT)
    request = {
        "case_id": "case",
        "runtime": "msprof",
        "detail": "msopprof",
        "basis": "same input",
    }
    result = profile_report.consolidate(
        reports, tmp_path / "combined", {"kernel_alignment": request}
    )
    aligned = result["kernel_alignment"][0]
    assert aligned["names"]["msopprof"] == (None if different else "AddKernel")
    assert ("via" in aligned) == (not different)
    if different:
        explicit = {
            "case_id": "case",
            "names": {"msprof": NAMES[0], "msopprof": "AddKernel"},
            "basis": "same input",
        }
        with pytest.raises(ValueError, match="ambiguous"):
            profile_report.consolidate(
                reports, tmp_path / "ambiguous", {"kernel_alignment": [explicit]}
            )
    else:
        assert aligned["sources"]["msopprof"]["launches"] == 2


@pytest.mark.parametrize("with_preview", [False, True])
def test_old_bound_report_without_invocation_keeps_exact_selection(
    tmp_path, monkeypatch, with_preview
):
    from msopprof_fixture import captured

    _, _, _, child = captured(tmp_path, monkeypatch, kernel="A", occurrence=1)
    del child["invocation"]
    if not with_preview:
        child.pop("selection", None)
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(child))
    result = profile_report.consolidate([path], tmp_path / "combined")
    assert result["overlap"]["selected_refs"] == 1
    assert [r["selected"] for r in result["measurements"]] == [False, True]
    assert not result["invocations"]
    child["selected_record"] = child["records"][0]
    path.write_text(json.dumps(child))
    with pytest.raises(ValueError, match="frozen selected record"):
        profile_report.consolidate([path], tmp_path / "forged")
