# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise the NPUSim boundary without CANN, hardware or a simulator."""

import copy
import json
from pathlib import Path
import shlex
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import npusim_tools as tool
import profile_report
import report_contract
from report_common import receipt
from select_simulator_db import copy_selection, inspect_db, inventory


def dump(path, value):
    path.write_text(json.dumps(value))
    return path


def load(path):
    return json.loads(path.read_text())


def database(root, name="0002_target.db", launch=2, kernel="ns::add", *, empty=False):
    root.mkdir(parents=True, exist_ok=True)
    db = root / name
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE KernelInfo(KernelInfoAttr TEXT, KernelInfoVal);
            CREATE TABLE ExecutedInstructions(ExecInstrCoreId,CoreTypeId,InstrTypeId,
                ExecInstrTickStart,ExecInstrTickEnd,ExecInstrName);
        """)
        meta = {
            "name": kernel,
            "launch_id": launch,
            "helper_version": "0.8.0",
            "contract_version": 7,
            "exec_time_ticks": 3,
            "instrs_exec_num": 1,
        }
        conn.executemany("INSERT INTO KernelInfo VALUES(?,?)", meta.items())
        if not empty:
            conn.execute("INSERT INTO ExecutedInstructions VALUES (0,1,2,0,3,'MMAD')")
    return db


def report_leaf(root, name="0002_ns::add_reports"):
    leaf = root / "results" / name
    core = leaf / "core_0"
    core.mkdir(parents=True)
    dump(
        leaf / "summary.json",
        {"kernel_info": {"kernel_total_clocks": 3, "kernel_instructions_executed": 1}},
    )
    dump(
        core / "trace_core0.json",
        {
            "traceEvents": [
                {
                    "ph": "M",
                    "pid": 1,
                    "name": "process_name",
                    "args": {"name": "AIC_CUBE (cube_instr)"},
                },
                {"ph": "X", "pid": 1, "name": "MMAD", "ts": 0, "dur": 2},
            ]
        },
    )
    return leaf


@pytest.fixture
def offline(tmp_path):
    raw = tmp_path / "npusim_example" / "record"
    database(raw, "0000_empty.db", 0, "warmup", empty=True)
    database(raw, "0001_setup.db", 1, "prepare")
    target = database(raw)
    leaf = report_leaf(tmp_path / "parsed")
    cmd = [
        "report",
        "--case-id",
        "test",
        "--model",
        "ca",
        "--soc",
        "Ascend950PR_957b",
        "--existing-report",
        str(tmp_path / "parsed"),
        "--record",
        str(raw),
        "--select",
        target.name,
        "--tool",
        "DO_NOT_LAUNCH",
    ]
    return target, leaf, cmd


def test_prepare_and_no_timing():
    adapter = report_contract.report_adapter("npusim")
    for sku, simulation in (
        ("Ascend950PR_957b", "Ascend950"),
        ("Ascend950DT_9581x", "Ascend950DT"),
        ("Ascend950DT", "Ascend950DT"),
        ("Ascend960B", "Ascend960B"),
    ):
        context = adapter.prepare({"target_soc": sku})["report_context"]
        assert context["target_soc"] == sku and context["sim_soc"] == simulation
    for bad in (
        {"target_soc": "Ascend910B"},
        {"target_soc": "Ascend9500"},
        {"target_soc": "Ascend950Bad"},
        {"chip": 2},
        {"case_dir": "ktest"},
    ):
        with pytest.raises(ValueError):
            adapter.prepare(bad)
    with pytest.raises(ValueError, match="diagnostic"):
        report_contract.backend({"provider": "npusim"})


def test_selector_copies_only_the_selected_db(offline, tmp_path):
    target, _, _ = offline
    root = target.parent
    rows = inventory(root)
    assert len(rows) == 3
    before = receipt(target)
    for bad in (["../0002_target.db"], ["0000_empty.db"], [target.name] * 2):
        with pytest.raises(ValueError):
            copy_selection(root, bad, tmp_path / "reject")
    dest = tmp_path / "work"
    assert copy_selection(root, [target.name], dest) == [before]
    copied = dest / target.name
    assert list(dest.iterdir()) == [copied] and not copied.samefile(target)
    copied.write_text("modified")
    assert receipt(target) == before
    with pytest.raises(FileExistsError):
        copy_selection(root, [target.name], dest)
    Path(str(target) + "-wal").write_text("pending")
    with pytest.raises(ValueError, match="finish writing"):
        inspect_db(target)


def test_offline_revalidation_and_tamper(offline, tmp_path):
    target, leaf, cmd = offline
    out = tmp_path / "analysis"
    assert tool.main(cmd + ["--out", str(out)]) == 0
    file = out / "profile-report.json"
    report = load(file)
    assert report["status"] == "diagnostic_valid"
    assert report["source"] == "Simulation" and not report["performance_eligible"]
    assert report["measurements"] == [] and "invocation" not in report
    (launch,) = report["diagnostics"]["launches"]
    assert launch["kernel_info"]["name"] == "ns::add"
    assert launch["db"] == str(target) and launch["reported_cores"] == [0]
    assert launch["pipeline_metrics"][0]["time_unit"] == "ticks"
    assert report["conditions"]["output_status"] == "unknown"
    merged = profile_report.consolidate([file], tmp_path / "parent")
    assert merged["children"][0]["validation"] == "raw_verified"
    assert merged["measurements"] == []
    with pytest.raises(ValueError, match="outside"):
        profile_report.consolidate([file], target.parent / "forbidden")
    altered = copy.deepcopy(report)
    altered["diagnostics"]["launches"][0]["pipeline_metrics"][0][
        "instruction_count"
    ] = 42
    with pytest.raises(ValueError, match="raw evidence"):
        tool.validate_report(altered)
    (leaf / "core_0/trace_core0.json").write_text("{}")
    with pytest.raises(ValueError, match="raw evidence"):
        tool.validate_report(report)
    assert tool.main(cmd + ["--out", str(tmp_path / "bad")]) == 2
    assert load(tmp_path / "bad/profile-report.json")["status"] == "incomplete"


def test_offline_golden_failure_and_empty_db(offline, tmp_path):
    target, _, cmd = offline
    checker = tmp_path / "verifier.log"
    checker.write_text("Mismatch")
    golden = dump(
        tmp_path / "golden.json",
        {"case_id": "test", "status": "FAIL", "evidence": [receipt(checker)]},
    )
    assert (
        tool.main(cmd + ["--golden", str(golden), "--out", str(tmp_path / "failed")])
        == 2
    )
    bad = load(tmp_path / "failed/profile-report.json")
    assert bad["conditions"]["output_status"] == "FAIL"
    assert bad["diagnostics"]["replay"]["status"] == "FAIL"
    tool.validate_report(bad)
    checker.write_text("rewritten")
    with pytest.raises(ValueError, match="evidence changed"):
        tool.validate_report(bad)
    cmd[cmd.index(target.name)] = "0000_empty.db"
    assert tool.main(cmd + ["--out", str(tmp_path / "empty")]) == 2
    assert load(tmp_path / "empty/profile-report.json")["status"] == "incomplete"


def test_trace_only_import_and_ambiguity(offline, tmp_path):
    _, leaf, cmd = offline
    cmd = cmd[: cmd.index("--record")]
    dump(
        leaf / "core_0/trace_core0_1.json",
        [{"ph": "X", "pid": 1, "name": "MMAD", "ts": 2, "dur": 1}],
    )
    assert tool.main(cmd + ["--out", str(tmp_path / "trace")]) == 0
    data = load(tmp_path / "trace/profile-report.json")
    (launch,) = data["diagnostics"]["launches"]
    assert launch["pipeline_metrics"][0]["time_unit"] == "us"
    assert len(launch["traces"][0]["parts"]) == 2
    report_leaf(tmp_path / "parsed", "0003_setup_reports")
    assert tool.main(cmd + ["--out", str(tmp_path / "ambiguous")]) == 2


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    # Only --help runs as a subprocess. Never launch an application in these tests.
    monkeypatch.setenv("ASCEND_TOOLKIT_HOME", str(tmp_path))
    monkeypatch.setenv("CAMODEL_SIM_RANK_SIZE", "8")
    monkeypatch.setenv("ASCEND_RT_VISIBLE_DEVICES", "5")
    monkeypatch.setenv("CANNSIM_HELPER_REGISTER_DELAY_MS", "1")
    model = tmp_path / "tools/simulator/Ascend950PR_9589/camodel"
    model.mkdir(parents=True)
    (model / "libcannsim_helper.so").touch()
    cli = tmp_path / "npusim"
    cli.write_text(
        '#!/bin/sh\n[ "$2" = "--help" ] || exit 19\necho --chip --sim_mode --feature-list --timeout --object-file\n'
    )
    cli.chmod(0o700)

    def run(argv, cwd, env, log):
        assert (
            "ASCEND_RT_VISIBLE_DEVICES" not in env
            and env["CAMODEL_SIM_RANK_SIZE"] == "1"
        )
        assert "-g" not in argv and "-c" not in argv
        out = Path(argv[argv.index("-o") + 1])
        if argv[1] == "record":
            assert argv[argv.index("--chip") + 1] == "1"
            archive = out / "npusim_123_demo"
            database(archive / "record")
            (archive / "npusim.log").write_text("CHECK_OK\n")
            log.write_text("USER_APP executed successfully")
        else:
            work = Path(argv[argv.index("-e") + 1]) / "0002_target.db"
            work.write_text("BiProf modifies working copy")
            report_leaf(out)
            log.write_text("reported")
        return 0

    monkeypatch.setattr(tool, "run_capture", run)
    return cli


def test_record_and_separate_report(fake_cli, tmp_path):
    raw = tmp_path / "raw"
    args = [
        "record",
        "--tool",
        str(fake_cli),
        "--soc",
        "Ascend950",
        "--case-id",
        "test",
        "--golden-marker",
        "CHECK_OK",
        "--cores",
        "all",
        "--timeout",
        "20",
        "--features",
        "vec-ipc",
        "--out",
        str(raw),
        "--",
        sys.executable,
        "has spaces.py",
        "$VALUE",
        "; echo",
    ]
    assert tool.main(args) == 0
    take = load(raw / "record-receipt.json")
    assert take["environment"]["CANNSIM_HELPER_REGISTER_DELAY_MS"] == "1"
    assert shlex.split(take["app"])[-3:] == ["has spaces.py", "$VALUE", "; echo"]
    assert (
        "--feature-list=vec-ipc" in take["command"] and "--sim_mode" in take["command"]
    )
    db = Path(take["collection_root"]) / "0002_target.db"
    before = receipt(db)
    out = tmp_path / "report"
    cmd = [
        "report",
        "--tool",
        str(fake_cli),
        "--record",
        str(raw),
        "--select",
        db.name,
        "--out",
        str(out),
    ]
    assert tool.main(cmd) == 0 and receipt(db) == before
    assert tool.main(cmd) == 2
    data = load(out / "profile-report.json")
    assert (
        data["conditions"]["recorded_cores"] == "all"
        and data["conditions"]["reported_cores"] == "0"
    )
    assert data["conditions"]["output_status"] == "PASS"
    tool.validate_report(data)
    db.write_text("changed")
    with pytest.raises(ValueError, match="evidence changed"):
        tool.validate_report(data)


def test_legacy_pv_has_no_timing_or_report_execution(fake_cli, tmp_path):
    fake_cli.write_text('#!/bin/sh\n[ "$2" = "--help" ] || exit 19\necho --chip --pv\n')
    cmd = [
        "record",
        "--tool",
        str(fake_cli),
        "--case-id",
        "x",
        "--soc",
        "Ascend950",
        "--model",
        "pv",
        "--golden-marker",
        "CHECK_OK",
    ]
    for option, value in (("--features", "bubble"), ("--timeout", "8")):
        out = tmp_path / value
        assert (
            tool.main(cmd + [option, value, "--out", str(out), "--", sys.executable])
            == 2
        )
        assert load(out / "record-receipt.json")["status"] == "failed"
    assert tool.main(cmd + ["--out", str(tmp_path / "pv"), "--", sys.executable]) == 0
    command = load(tmp_path / "pv/record-receipt.json")["command"]
    assert "--pv" in command and "--sim_mode" not in command
    assert (
        tool.main(
            [
                "report",
                "--record",
                str(tmp_path / "pv"),
                "--out",
                str(tmp_path / "analysis"),
            ]
        )
        == 0
    )
    data = load(tmp_path / "analysis/profile-report.json")
    assert data["conditions"]["model"] == "pv"
    assert data["diagnostics"]["launches"] == [] and data["measurements"] == []
    tool.validate_report(data)


def test_multi_launch_selection_and_model_mismatch(offline, tmp_path):
    target, _, cmd = offline
    second = database(target.parent, "0003_target.db", 3)
    report_leaf(tmp_path / "parsed", "kernel_0003_ns::add_reports")
    out = tmp_path / "multiple"
    assert tool.main(cmd + ["--select", second.name, "--out", str(out)]) == 0
    launches = load(out / "profile-report.json")["diagnostics"]["launches"]
    assert [item["kernel_info"]["launch_id"] for item in launches] == [2, 3]
    (target.parent.parent / "npusim.log").write_text(
        "CoreWrapper [DvcCore0] sim_type=PV (functional)"
    )
    assert tool.main(cmd + ["--out", str(tmp_path / "pv_wrong")]) == 2
    assert not (tmp_path / "pv_wrong/profile-report.json").exists()


def test_failed_process_retains_golden_and_raw_evidence(
    fake_cli, tmp_path, monkeypatch
):
    invoke = tool.run_capture

    def fails(argv, cwd, env, log):
        invoke(argv, cwd, env, log)
        if argv[1] == "record":
            log.write_text("USER_APP failed after 4s (exit=-11)")
            return 1
        return 0

    monkeypatch.setattr(tool, "run_capture", fails)
    destination = tmp_path / "failed_process"
    assert (
        tool.main(
            [
                "record",
                "--tool",
                str(fake_cli),
                "--case-id",
                "x",
                "--soc",
                "Ascend950",
                "--golden-marker",
                "CHECK_OK",
                "--out",
                str(destination),
                "--",
                sys.executable,
            ]
        )
        == 2
    )
    out = tmp_path / "diagnosis"
    assert (
        tool.main(
            [
                "report",
                "--tool",
                str(fake_cli),
                "--record",
                str(destination),
                "--select",
                "0002_target.db",
                "--out",
                str(out),
            ]
        )
        == 2
    )
    report = load(out / "profile-report.json")
    phases = report["diagnostics"]["replay"]["phases"]
    assert phases["output_validation"]["status"] == "PASS"
    assert phases["user_exit"] == {"status": "FAIL", "returncode": -11}
    assert phases["record"] == {"status": "FAIL", "returncode": 1}
    assert report["status"] == "incomplete"


def test_failed_report_preserves_db_and_receipt(
    fake_cli, offline, tmp_path, monkeypatch
):
    target, _, _ = offline
    original = receipt(target)

    def bad_helper(argv, cwd, env, log):
        assert argv[1] == "report"
        log.write_text(
            "Version mismatch on 0002_target.db: cannsim_helper 0.7.0 vs wheel 0.8.0"
        )
        return 1

    monkeypatch.setattr(tool, "run_capture", bad_helper)
    out = tmp_path / "bad_version"
    code = tool.main(
        [
            "report",
            "--record",
            str(target.parent),
            "--soc",
            "Ascend950",
            "--model",
            "ca",
            "--case-id",
            "x",
            "--select",
            target.name,
            "--out",
            str(out),
            "--tool",
            str(fake_cli),
        ]
    )
    assert code == 2
    failure = load(out / "report-receipt.json")
    assert failure["returncode"] == 1 and failure["status"] == "failed"
    assert failure["log"] == receipt(out / "report.log")
    assert receipt(target) == original
    partial = load(out / "profile-report.json")
    assert partial["status"] == "incomplete"
    assert partial["diagnostics"]["replay"]["phases"]["report"]["returncode"] == 1
    tool.validate_report(partial)


def test_identity_and_core_subset(fake_cli, tmp_path):
    raw = tmp_path / "id"
    payload = tmp_path / "inputs.bin"
    payload.write_bytes(b"frozen")
    identity = dump(
        tmp_path / "identity.json", {"case_id": "t", "evidence": [receipt(payload)]}
    )
    assert (
        tool.main(
            [
                "record",
                "--tool",
                str(fake_cli),
                "--case-id",
                "t",
                "--soc",
                "Ascend950",
                "--identity",
                str(identity),
                "--out",
                str(raw),
                "--",
                sys.executable,
            ]
        )
        == 0
    )
    assert tool.main(["inspect", "--record", str(raw)]) == 0
    cmd = [
        "report",
        "--record",
        str(raw),
        "--tool",
        str(fake_cli),
        "--select",
        "0002_target.db",
    ]
    assert tool.main(cmd + ["--cores", "all", "--out", str(tmp_path / "too_many")]) == 2
    assert tool.main(cmd + ["--out", str(tmp_path / "proc")]) == 0
    report = load(tmp_path / "proc/profile-report.json")
    assert report["identity"]["runner_identity"] == receipt(identity)
    payload.write_bytes(b"changed")
    with pytest.raises(ValueError, match="evidence changed"):
        tool.validate_report(report)
