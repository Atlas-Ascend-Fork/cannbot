# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise offline diagnostic publication and revalidation against raw launch artifacts."""

import copy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import npu_compute_tools as tool
import profile_report
import report_contract
from report_common import receipt


def write_launch(path):
    path.mkdir(parents=True)
    summary = [
        {"category": "L2Cache", "l2_hit_rate": 0.4},
        {"category": "PerformanceHints", "hints": ["DO_NOT_FORWARD"]},
        {"category": "ArithmeticUtilization", "aiv_simt_vf_ipc": 0.5},
        {"category": "PmSampling", "stall": 22},
        {
            "category": "OpInfoSummary",
            "PmSamplingContexts": [1],
            "Op Name": "OneHot",
            "Task Duration(us)": 4.6,
            "Device Id": 0,
            "Block Dim": 1,
            "Pid": 832,
        },
    ]
    (path / "summary.jsonl").write_text("\n".join(json.dumps(item) for item in summary))
    with sqlite3.connect(path / "summary.db") as db:
        db.executescript("""
            CREATE TABLE SourceCounter(address INTEGER, avg_cache_lines_num REAL,
                avg_cache_line_utilization REAL, ub_bank_conflict INTEGER,
                instructions_executed INTEGER, active_threads INTEGER);
            INSERT INTO SourceCounter VALUES(40, 3.5, 0.25, NULL, 2, 30),
                                            (72, NULL, NULL, 4, 3, 0),
                                            (80, 0, 0, 0, 0, NULL);
            CREATE TABLE FieldUnitMap(field_name TEXT PRIMARY KEY, unit TEXT);
            INSERT INTO FieldUnitMap VALUES('address', NULL), ('ub_bank_conflict','count');
            CREATE TABLE PcSampling(address INTEGER PRIMARY KEY, ibuf_empty INTEGER, nop_cycles INTEGER,
                scoreboard_not_ready INTEGER, register_bank_conflict INTEGER, resource_conflict INTEGER,
                warp_level_sync INTEGER, divergence_stack_spill INTEGER, others INTEGER);
            INSERT INTO PcSampling VALUES(40,0,0,3,0,0,1,0,0);
            INSERT INTO PcSampling VALUES(72,2,0,0,3,0,0,0,2);
        """)
    (path / "objdump.txt").write_text(
        "Disassembly of section .text:\n  28: 00 01 GMLOAD R0\n  48: 00 02 STUB R1\n"
    )
    (path / "symbolizer.json").write_text(
        json.dumps(
            [
                {
                    "Address": "0x28",
                    "Symbol": [
                        {"FunctionName": "OneHot", "FileName": "op.cpp", "Line": 30}
                    ],
                },
                {"Address": "0x48", "Symbol": []},
            ]
        )
    )
    groups = {"aicore_id": 1, "subcore_id": 0}
    events = [
        {
            "cat": "SIMT VF",
            "ph": "X",
            "pid": 1,
            "tid": -1,
            "ts": 2,
            "dur": 1,
            "args": {**groups, "start_syscnt": "2081"},
        },
        {
            "cat": "SIMT Warp",
            "ph": "X",
            "pid": 1,
            "tid": 1,
            "ts": 2.1,
            "dur": 0.2,
            "args": {**groups, "vf_start_syscnt": "2081"},
        },
        {
            "cat": "SIMT Warp",
            "ph": "X",
            "pid": 1,
            "tid": 0,
            "ts": 2,
            "dur": 0.9,
            "args": {**groups, "vf_start_syscnt": "2081"},
        },
        {
            "cat": "SIMT Warp",
            "ph": "X",
            "pid": 2,
            "tid": 0,
            "ts": 100,
            "dur": 1000,
            "args": {**groups, "clock_frequency_source": "unavailable_raw_ticks"},
        },
    ]
    (path / "SimtWarpOccupancy.json").write_text(
        json.dumps(
            {
                "traceEvents": events,
                "alignmentMode": "partial_same_replay_syscnt",
                "syscntFrequencyMHz": 50,
                "alignedWarpCount": 2,
                "unalignedWarpCount": 1,
            }
        )
    )
    return path


def test_pc_metrics_preserve_sql_semantics_and_identity(tmp_path):
    p = write_launch(tmp_path / "raw")
    report = tool.report(p, "st2", sections=list(tool.SECTIONS))
    assert report["status"] == "diagnostic_valid"
    assert report["measurements"] == [] and not report["performance_eligible"]
    assert report["source"] == "Unknown"
    source = report["diagnostics"]["SourceCounter"]
    pcs = {r["address"]: r for r in source["instructions"]}
    assert pcs[40]["mean_active_threads_per_warp_execution"] == 15
    assert pcs[40]["avg_cache_lines_num"] == 3.5  # already sample-weighted by producer
    assert pcs[72]["ub_bank_conflict"] == 4  # producer maximum at this PC
    assert pcs[72]["avg_cache_line_utilization"] is None
    assert (
        pcs[80]["avg_cache_line_utilization"] == 0 and pcs[80]["ub_bank_conflict"] == 0
    )
    assert pcs[80]["mean_active_threads_per_warp_execution"] is None
    assert pcs[72]["mean_active_threads_per_warp_execution"] == 0
    assert pcs[40]["disassembly"][0]["line"] == 2
    assert "symbolizer" not in pcs[40]
    assert source["producer_units"] == {"ub_bank_conflict": "count", "address": None}
    assert list(report["diagnostics"]) == ["SourceCounter", "Occupancy"]
    tool.validate_report(report)


def test_warp_clocks_and_comparable_finishes(tmp_path):
    p = write_launch(tmp_path / "raw")
    occupancy = tool.report(p, "x")["diagnostics"]["Occupancy"]
    assert occupancy["event_counts"] == {"SIMT VF": 1, "SIMT Warp": 3}
    assert [t["unit"] for t in occupancy["timelines"]] == ["us", "ticks"]
    tails = occupancy["largest_aligned_finish_spreads"]
    assert len(tails) == 1 and tails[0]["finish_spread_us"] == pytest.approx(0.6)
    assert (
        tails[0]["first_finishing_warp_event_index"],
        tails[0]["last_finishing_warp_event_index"],
    ) == (1, 2)


def test_cache_line_utilization_uses_producer_unit(tmp_path):
    p = write_launch(tmp_path / "raw")
    with sqlite3.connect(p / "summary.db") as db:
        db.execute("INSERT INTO FieldUnitMap VALUES('avg_cache_line_utilization', '%')")
        db.execute(
            "UPDATE SourceCounter SET avg_cache_line_utilization="
            "CASE WHEN address=40 THEN 3.125 ELSE NULL END"
        )
    report = tool.report(p, "gather")
    assert any("3.125%" in observation for observation in report["observations"])


def test_mixed_capture_names_choose_leaf_and_reject_escape(tmp_path):
    root = tmp_path / "raw"
    first = write_launch(root / "collection-p832-0001")
    second = write_launch(root / "collection-p832-0002")
    (second / "symbolizer.json").unlink()
    assert len(tool.inspect(root)["launches"]) == 2
    with pytest.raises(ValueError, match="ambiguous launch"):
        tool.report(root, "x")
    selected = tool.report(root, "x", second.name)
    assert selected["launch"] == second.name
    assert all(Path(e["path"]).parent == second for e in selected["evidence"])
    with pytest.raises(ValueError, match="inside the collection"):
        tool.report(first, "x", "../collection-p832-0002")


def test_tamper_recomputed_diagnostics_and_raw(tmp_path):
    p = write_launch(tmp_path / "raw")
    r = tool.report(p, "x")
    bad = copy.deepcopy(r)
    bad["diagnostics"]["SourceCounter"]["instructions"][0]["active_threads"] = 99
    with pytest.raises(ValueError, match="raw evidence"):
        tool.validate_report(bad)
    (p / "objdump.txt").write_text("28: CHANGED")
    with pytest.raises(ValueError, match="raw evidence"):
        tool.validate_report(r)


def test_missing_short_and_unknown_columns(tmp_path):
    p = write_launch(tmp_path / "raw")
    with sqlite3.connect(p / "summary.db") as db:
        db.execute("DROP TABLE SourceCounter")
    report = tool.report(p, "x", sections=["SourceCounter"])
    assert report["status"] == "incomplete"
    assert report["diagnostics"]["SourceCounter"]["status"] == "missing_table"
    assert list(tool.report(p, "x")["diagnostics"]) == ["Occupancy"]
    with sqlite3.connect(p / "summary.db") as db:
        db.execute(
            "CREATE TABLE SourceCounter(address INTEGER, instructions_executed INTEGER)"
        )
        db.execute("INSERT INTO SourceCounter VALUES(256, 12)")
    report = tool.report(p, "x", sections=["SourceCounter"])
    info = report["diagnostics"]["SourceCounter"]
    assert "active_threads" in info["missing_columns"]
    assert info["status"] == "missing_columns" and report["status"] == "incomplete"
    with sqlite3.connect(p / "summary.db") as db:
        db.execute("ALTER TABLE SourceCounter ADD COLUMN active_threads INTEGER")
    assert tool.report(p, "x")["diagnostics"]["SourceCounter"]["status"] == "empty"
    with sqlite3.connect(p / "summary.db") as db:
        db.execute("UPDATE SourceCounter SET active_threads=0")
    source = tool.report(p, "x")["diagnostics"]["SourceCounter"]
    assert source["instructions"][0]["mean_active_threads_per_warp_execution"] == 0


def test_sqlite_unsettled_and_malformed(tmp_path):
    p = write_launch(tmp_path / "raw")
    wal = p / "summary.db-wal"
    wal.write_bytes(b"uncheckpointed")
    with pytest.raises(ValueError, match="finish writing"):
        tool.report(p, "x")
    wal.unlink()
    with sqlite3.connect(p / "summary.db") as db:
        db.execute("INSERT INTO SourceCounter VALUES(40, NULL,NULL,NULL,5,20)")
    with pytest.raises(ValueError, match="unique"):
        tool.report(p, "x")


def test_bound_capture_elf_context_and_case(tmp_path):
    p = write_launch(tmp_path / "raw")
    elf = tmp_path / "test.o"
    log = tmp_path / "command.log"
    elf.write_bytes(b"ELF test")
    log.write_text("captured")
    meta = {
        "kind": "npu_compute_capture",
        "status": "ok",
        "provider": "npu-compute",
        "source": "Board",
        "identity": {"device_elf": receipt(elf), "report_op_name": "OneHot"},
        "collection_root": str(p),
        "case_id": "x",
        "conditions": {"l2_flush_verified": False},
        "sections": ["SourceCounter"],
        "evidence": [receipt(log)],
    }
    context = tmp_path / "capture-receipt.json"
    context.write_text(json.dumps(meta))
    report = tool.report(p, "x", context_path=context)
    assert report["source"] == "Board"
    assert receipt(elf) in report["evidence"]
    with pytest.raises(ValueError, match="not requested"):
        tool.report(p, "x", sections=["Occupancy"], context_path=context)
    with pytest.raises(ValueError, match="case_id"):
        tool.report(p, "another-case", context_path=context)
    log.write_text("altered")
    with pytest.raises(ValueError, match="evidence changed"):
        tool.validate_report(report)


def test_cli_no_overwrite_and_missing_sections(tmp_path, capsys):
    p = write_launch(tmp_path / "raw")
    out = tmp_path / "report"
    argv = ["report", "--collection", str(p), "--out", str(out), "--case-id", "example"]
    assert tool.main(argv) == 0
    first = (out / "profile-report.json").read_bytes()
    assert json.loads(capsys.readouterr().out)["status"] == "diagnostic_valid"
    assert tool.main(argv) == 2 and first == (out / "profile-report.json").read_bytes()
    (p / "summary.db").unlink()
    argv[4] = str(tmp_path / "partial")
    assert tool.main(argv + ["--section", "SourceCounter"]) == 2
    assert (
        json.loads((tmp_path / "partial/profile-report.json").read_bytes())["status"]
        == "incomplete"
    )


def test_partial_capture_preserves_marker_and_usable_rows(tmp_path):
    p = write_launch(tmp_path / "raw")
    (p / "collection-status.json").write_text(
        json.dumps({"complete": False, "issues": ["lost sections"]})
    )
    r = tool.report(p, "x")
    assert r["status"] == "incomplete"
    assert r["diagnostics"]["SourceCounter"]["row_count"] == 3
    assert any("不完整" in note for note in r["limitations"])
    tool.validate_report(r)


def test_bound_block_and_logical_device(tmp_path):
    raw = write_launch(tmp_path / "raw")
    path = tmp_path / "context.json"
    ctx = {"identity": {"block_dim": 8}}
    path.write_text(json.dumps(ctx))
    with pytest.raises(ValueError, match="Block Dim"):
        tool.report(raw, "case", context_path=path)
    ctx = {
        "conditions": {"device_binding": {"application_device": 2}},
        "protocol": {"report_device_namespace": "application"},
    }
    path.write_text(json.dumps(ctx))
    with pytest.raises(ValueError, match="Device Id"):
        tool.report(raw, "case", context_path=path)


@pytest.mark.parametrize(
    "section",
    [
        "L2Cache",
        "PmSampling",
        "PipeUtilization",
        "Pipeline",
        "ArithmeticUtilization",
        "PerformanceHints",
        "Communication",
        "Roofline",
    ],
)
def test_disallowed_sections_cannot_be_selected(tmp_path, section):
    raw = write_launch(tmp_path / "raw")
    with pytest.raises(ValueError, match="available diagnostic sections"):
        tool.report(raw, "case", sections=["SourceCounter", section])
    with pytest.raises(ValueError, match="available diagnostic sections"):
        report_contract.prepare({"tools": ["npu-compute"], "sections": [section]})


def test_mixed_archive_filter_and_consolidation(tmp_path):
    raw = write_launch(tmp_path / "raw")
    with sqlite3.connect(raw / "summary.db") as db:
        db.execute("ALTER TABLE SourceCounter ADD COLUMN L2_rubbish REAL")
    (raw / "L2Cache.csv").write_text("DO_NOT_FORWARD\n")
    (raw / "ArithmeticUtilization.csv").write_text("DO_NOT_FORWARD\n")
    (raw / "PipeTrace.json").write_text("DO_NOT_FORWARD")
    ctx = tmp_path / "receipt.json"
    ctx.write_text(
        json.dumps(
            {
                "sections": [
                    "L2Cache",
                    "ArithmeticUtilization",
                    "SourceCounter",
                    "PmSampling",
                    "Occupancy",
                ],
                "protocol": {"cache_control": "all"},
                "conditions": {"l2_flush": True},
                "identity": {"PerformanceHints": "DO_NOT_FORWARD"},
                "limitations": ["DO_NOT_FORWARD"],
            }
        )
    )
    manual = tool.report(raw, "case", sections=["SourceCounter"], context_path=ctx)
    assert list(manual["diagnostics"]) == ["SourceCounter"]
    assert "SimtWarpOccupancy.json" not in json.dumps(manual)
    child = tmp_path / "child"
    assert (
        tool.main(
            [
                "report",
                "--collection",
                str(raw),
                "--case-id",
                "case",
                "--out",
                str(child),
                "--context",
                str(ctx),
            ]
        )
        == 0
    )
    combined = tmp_path / "combined"
    merged = profile_report.consolidate([child / "profile-report.json"], combined)
    assert merged["status"] == "valid" and not merged["measurements"]
    assert merged["children"][0]["validation"] == "raw_verified"
    assert "平均活跃线程数" in (combined / "性能分析报告.md").read_text()
    for value in [
        json.dumps(tool.inspect(raw)),
        *(f.read_text() for root in (child, combined) for f in root.iterdir()),
    ]:
        for forbidden in (
            "DO_NOT_FORWARD",
            "PerformanceHints",
            "PmSampling",
            "PipeTrace",
            "L2Cache",
            "L2_rubbish",
            "l2_flush",
            "Task Duration",
            "aiv_simt_vf_ipc",
            "ArithmeticUtilization",
            "cache_control",
        ):
            assert forbidden not in value


def test_upstream_resolution_and_missing_optional_dependency(monkeypatch, tmp_path):
    binding = report_contract.prepare({"tools": ["npu-compute"]})
    skill = Path(binding["report_context"]["upstream_skill"])
    assert skill.is_file() and skill.name == "SKILL.md"
    with pytest.raises(ValueError, match="cache_control"):
        report_contract.prepare({"tools": ["npu-compute"], "cache_control": "all"})
    monkeypatch.setattr(
        tool, "ROOT", tmp_path / "skills/ops-profiling-report/tools/tool-npu-compute"
    )
    with pytest.raises(ValueError, match="missing cannbot-skills"):
        tool.upstream_skill()
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills/tool-npu-compute").symlink_to(skill.parent)
    assert tool.upstream_skill() == skill


@pytest.mark.parametrize(
    "mode", ["per_subcore_clock", "partial_same_replay_syscnt", "same_replay_syscnt"]
)
def test_warp_alignment_is_scoped_by_core_clock_and_vf(tmp_path, mode):
    raw = write_launch(tmp_path / "raw")
    path = raw / "SimtWarpOccupancy.json"
    data = json.loads(path.read_text())
    data["alignmentMode"] = mode
    events = data["traceEvents"]
    events[2]["args"]["subcore_id"] = 1
    events[3]["args"]["vf_start_syscnt"] = "2081"
    events.append(
        {**events[1], "args": {**events[1]["args"], "vf_start_syscnt": "2082"}}
    )
    path.write_text(json.dumps(data))
    stats = tool.report(raw, "x", sections=["Occupancy"])["diagnostics"]["Occupancy"]
    assert stats["matched_warp_count"] == (0 if mode == "per_subcore_clock" else 1)
    assert not stats["largest_aligned_finish_spreads"]


def test_standalone_delta_or_unrelated_inventory(tmp_path):
    raw = write_launch(tmp_path / "raw")
    (raw / "summary.jsonl").unlink()
    (raw / "SimtWarpOccupancy.json").unlink()
    assert tool.report(raw, "x")["status"] == "diagnostic_valid"
    with sqlite3.connect(raw / "summary.db") as db:
        db.execute("DROP TABLE SourceCounter")
    result = tool.report(raw, "x")
    assert result["diagnostics"] == {} and result["status"] == "incomplete"
    assert result["evidence"] == [receipt(raw / "summary.db")]
    tool.validate_report(result)


def test_implicit_occupancy_with_unrelated_database_revalidates(tmp_path):
    raw = write_launch(tmp_path / "raw")
    with sqlite3.connect(raw / "summary.db") as db:
        db.execute("DROP TABLE SourceCounter")
    result = tool.report(raw, "x")
    assert list(result["diagnostics"]) == ["Occupancy"]
    tool.validate_report(result)


def test_source_install_prefers_sibling_from_independent_skills_checkout(tmp_path):
    skills = tmp_path / "project/.agents/skills"
    skills.mkdir(parents=True)
    mounted = skills / "ops-profiling-report"
    mounted.symlink_to(tool.ROOT.parents[1])
    upstream = tmp_path / "shared/tools/tool-npu-compute"
    (upstream / "scripts").mkdir(parents=True)
    (upstream / "SKILL.md").write_text("project skill")
    (upstream / "scripts/inspect_collection.py").write_text(
        """print('{"root_result":{"relative_path":".","recognized_files":[]},"collection_results":[]}')"""
    )
    (skills / "tool-npu-compute").symlink_to(upstream)
    cfg, out = tmp_path / "context.json", tmp_path / "binding.json"
    cfg.write_text('{"tools":["npu-compute"]}')
    command = [sys.executable, "-B", "-I"]
    subprocess.run(
        [
            *command,
            mounted / "scripts/report_contract.py",
            "--prepare",
            "--context",
            cfg,
            "--out",
            out,
        ],
        cwd=tmp_path,
        check=True,
    )
    binding = json.loads(out.read_text())["report_context"]
    assert Path(binding["upstream_skill"]).samefile(upstream / "SKILL.md")
    subprocess.run(
        [*command, binding["capture_script"], "--help"], cwd=tmp_path, check=True
    )
    script = binding["tool_script"]
    raw = write_launch(tmp_path / "raw")
    subprocess.run(
        [*command, script, "inspect", "--collection", raw], cwd=tmp_path, check=True
    )
    # Verify that reporting also uses this installation, even though a vendor checkout exists.
    (upstream / "scripts/inspect_collection.py").write_text(
        'raise SystemExit("project inspector")'
    )
    process = subprocess.run(
        [
            *command,
            script,
            "report",
            "--collection",
            raw,
            "--case-id",
            "case",
            "--out",
            tmp_path / "report",
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
    )
    assert process.returncode == 2 and "project inspector" in process.stdout


def test_generic_warp_timeline_has_no_supplemental_alignment(tmp_path):
    raw = write_launch(tmp_path / "raw")
    path = raw / "SimtWarpOccupancy.json"
    data = json.loads(path.read_text())
    del data["alignmentMode"]
    path.write_text(json.dumps(data))
    report = tool.report(raw, "case", sections=["Occupancy"])
    assert report["status"] == "incomplete"
    assert report["diagnostics"]["Occupancy"] == {"status": "missing_alignment"}


def test_other_launch_summary_does_not_block_selected_launch(tmp_path):
    raw = tmp_path / "collection"
    first = write_launch(raw / "collection-p832-0001")
    second = write_launch(raw / "collection-p832-0002")
    (second / "summary.jsonl").write_text("{")
    assert tool.report(raw, "case", first.name)["status"] == "diagnostic_valid"
