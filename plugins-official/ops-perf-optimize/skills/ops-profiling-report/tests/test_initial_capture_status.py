# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Offline evidence for the initial capture CLI. No profiler or device is run."""

import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import initial_capture as init
import pytest
import report_contract
from report_common import operation, receipt

INVENTORY = (
    "Device_id,stream_id,task_id,task_start(us),kernel_name,kernel_type,task_time(us)\n"
    "0,7,1,10,Add,KERNEL_AIVEC,3\n"
)


def load(path):
    return json.loads(path.read_text())


@pytest.fixture
def work(tmp_path, monkeypatch):
    root = tmp_path / "initial"
    plan = SimpleNamespace(calls=[], outcome="ok", root=root, stage=root / "msprof")

    def launch(argv, **kwargs):
        plan.calls.append(argv[0])
        if plan.outcome == "spawn":
            raise FileNotFoundError("test missing executable")
        if plan.outcome == "interrupt":
            raise KeyboardInterrupt
        raw = Path(next(a[9:] for a in argv if a.startswith("--output=")))
        raw.mkdir()
        if plan.outcome == "bad_csv":
            (raw / "task_time.csv").write_text("bad header")
        elif plan.outcome == "ok":
            if argv[0] == "msprof":
                (raw / "task_time.csv").write_text(INVENTORY)
            else:
                (raw / "OpBasicInfo.csv").write_text(
                    "Op Name,Op Type,Task Duration(us),Device Id,Pid\n"
                    "Add,vector,3,0,42\n"
                )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(init.device_context, "probe", lambda *a: {"physical_device": 0})
    monkeypatch.setattr(init.device_lease, "lease", lambda *a: nullcontext())
    monkeypatch.setattr(init.subprocess, "run", launch)
    backend = report_contract.backend
    monkeypatch.setattr(
        backend({"provider": "msprof"}).tools, "find_tool", lambda: "msprof"
    )
    monkeypatch.setattr(
        backend({"provider": "msopprof"}).tools, "find_tool", lambda: ["msopprof"]
    )
    ctx = {
        "case_id": "case",
        "runner": ["/bin/true"],
        "cwd": str(tmp_path),
        "application_device": 0,
    }

    def run(inventory=True, analysis=None):
        return init.initialize(ctx, root, backend, analysis, inventory_only=inventory)

    plan.run = run
    return plan


def test_launch_error_is_distinct_from_interruption(work):
    work.outcome = "spawn"
    for _ in range(2):
        with pytest.raises(
            ValueError, match="launch failed.*test missing executable.*recovered/"
        ):
            work.run()
    assert work.calls == ["msprof"]
    state = load(work.stage / "command.json")
    assert "returncode" not in state and state["capture_seconds"] >= 0
    assert "test missing executable" in state["launch_error"]


def test_interrupted_capture_does_not_claim_launch_failure(work):
    work.outcome = "interrupt"
    with pytest.raises(KeyboardInterrupt):
        work.run()
    with pytest.raises(ValueError, match="interrupted"):
        work.run()
    assert work.calls == ["msprof"]
    assert "launch_error" not in load(work.stage / "command.json")


def test_empty_output_does_not_parse_or_relaunch_and_accepts_recovery(
    work, monkeypatch
):
    work.outcome = "no_output"
    tool = report_contract.backend({"provider": "msprof"}).tools
    with monkeypatch.context() as m:
        m.setattr(tool, "launch_inventory", lambda *a: pytest.fail("no CSV"))
        for _ in range(2):
            with pytest.raises(ValueError, match="without CSV output.*new directory"):
                work.run()
    command = work.stage / "command.json"
    state = load(command)
    original = receipt(command)
    assert state["returncode"] == 0
    failure = load(work.stage / "parse-status.json")
    assert failure["status"] == "missing_output" and failure["command"] == original

    recovered = work.stage / "recovered"
    raw = recovered / "raw"
    raw.mkdir(parents=True)
    (raw / "task_time.csv").write_text(INVENTORY)
    (recovered / "run.log").write_text("manual capture")
    state["basis"] = "same application and options"
    state["argv"] = [
        f"--output={raw}" if arg.startswith("--output=") else arg
        for arg in state["argv"]
    ]
    init.save(recovered / "command.json", state)
    assert work.run()["launch_count"] == 1
    assert work.calls == ["msprof"]
    assert receipt(command) == original
    assert load(work.stage / "parse-status.json") == failure
    assert load(recovered / "parse-status.json")["status"] == "parsed"


def test_invalid_export_can_be_reparsed_without_replacing_command(work):
    work.outcome = "bad_csv"
    with pytest.raises(ValueError, match="parse_failed"):
        work.run()
    marker = work.stage / "parse-status.json"
    assert "task_time" in load(marker)["reason"]
    original = receipt(work.stage / "command.json")
    (work.stage / "raw/task_time.csv").write_text(INVENTORY)
    with operation() as costs:
        assert work.run()["status"] == "ready"
    assert load(marker) == {"command": original, "status": "parsed"}
    assert costs["reused_count"] == 1 and costs["capture_count"] == 0
    assert work.calls == ["msprof"]


def test_inventory_review_does_not_implicitly_review_detail(work, tmp_path):
    inventory = work.run()
    roles = tmp_path / "roles.json"
    inventory["kernel_alignment"][0].update(scope="target", basis="single launch")
    init.save(roles, inventory)
    assert work.run(analysis=roles)["reviewed"]
    detail = work.run(inventory=False)
    assert detail["inventory_reviewed"] and not detail["reviewed"]
    assert not detail["performance_eligible"]
    analysis = Path(detail["report"])
    rows = load(analysis)
    rows["kernel_alignment"][0]["basis"] = "partial attribution"
    init.save(roles, rows)
    assert not work.run(False, roles)["reviewed"]  # still unassigned
    assert not work.run(False)["reviewed"]
    assert load(analysis)["kernel_alignment"][0]["basis"] == "partial attribution"
    rows["kernel_alignment"][0].update(scope="target", basis="confirmed pair")
    init.save(roles, rows)
    assert work.run(False, roles)["reviewed"]
    resumed = work.run(False)
    assert resumed["inventory_reviewed"] and resumed["reviewed"]
    assert work.calls == ["msprof", "msopprof"]


def test_empty_ai_cpu_detail_retains_l0_inventory(work, monkeypatch):
    tool = report_contract.backend({"provider": "msopprof"}).tools
    monkeypatch.setattr(tool, "inspect_collection", lambda raw: {"records": []})
    inventory = work.run()
    # Use another root for the simulation so no frozen receipts are changed.
    root = work.root.with_name("cpu-test")
    tasks = [dict(inventory["kernel_alignment"][0]["msprof"], type="KERNEL_AICPU")]
    work.outcome = "no_output"
    root.mkdir()
    _, _, records, rows, _ = init.capture_details(
        tool, tasks, {}, root, 0, ["/bin/true"], root
    )
    assert records == [] and rows[0]["msprof"] == tasks[0]


@pytest.mark.parametrize("layout", ["unrelated", "empty_recovery", "header"])
@pytest.mark.parametrize("known", [True, False])
def test_missing_ai_core_rows_are_not_parsed(work, layout, known):
    tool = report_contract.backend({"provider": "msopprof"}).tools
    tasks = [] if known else [work.run()["kernel_alignment"][0]["msprof"]]
    stage = work.root / ("msopprof-2" if known else "msopprof-1")
    if layout == "empty_recovery":
        stage = stage / "recovered"
    raw = stage / "raw"
    raw.mkdir(parents=True)
    runner = ["/bin/true"]
    argv = tool.build_command(
        ["msopprof"],
        runner,
        raw,
        metrics="BasicInfo",
        warmup=3,
        replay_mode="kernel",
        launch_count=2 if known else 1,
    )
    init.save(
        stage / "command.json",
        {"returncode": 0, "basis": "fixture", "argv": argv, "cwd": str(work.root)},
    )
    (stage / "run.log").write_text("PASS\n")
    if layout == "unrelated":
        (raw / "other.csv").write_text("Other\n1\n")
    if layout == "header":
        (raw / "OpBasicInfo.csv").write_text(
            "Op Name,Op Type,Task Duration(us),Device Id,Pid\n"
        )
    marker = receipt(stage / "command.json")
    with operation() as totals, pytest.raises(ValueError, match="missing_output"):
        init.capture_details(tool, tasks, {}, work.root, 0, runner, work.root)
    assert totals["capture_count"] == 0
    assert load(stage / "parse-status.json")["status"] == "missing_output"
    assert receipt(stage / "command.json") == marker
