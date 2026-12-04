# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import hashlib
import json
from pathlib import Path
import shlex
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from campaign_foundation.device_profile import DeviceProfilePlan, _summary, collect
from campaign_foundation.operator_identity import registered_callable
from campaign_foundation.state import Campaign
from test_foundation import source_fixture, valid_report, FakeSteps


def test_device_profile_summary_extracts_one_operator_and_pipe_counters(tmp_path):
    output = tmp_path / "capture" / "PROF_1" / "mindstudio_profiler_output"
    output.mkdir(parents=True)
    csv = output / "op_summary_1.csv"
    csv.write_text(
        "OP Type,Task Duration(us),Block Num,aiv_vec_ratio,aiv_scalar_ratio,"
        "aiv_mte2_ratio,aiv_mte3_ratio\n"
        "Transfer,20,40,0,0,0.1,0.2\n"
        "Exp,760,40,0.09,0.06,0.99,0.98\n"
    )
    result = _summary(tmp_path / "capture", "Exp", "level1/exp_5", 763.8, "a" * 64)
    assert result["profiled_kernel_us"] == 760
    assert result["official_elapsed_us"] == 763.8
    assert result["pipe_utilization"]["mte2"] == pytest.approx(0.99)
    assert result["pipe_utilization"]["vec"] == pytest.approx(0.09)
    assert result["block_count"] == 40
    assert result["profile_csv_sha256"] == hashlib.sha256(csv.read_bytes()).hexdigest()


def test_profile_callable_accepts_extension_registration_without_a_python_export():
    def gelu():
        return "registered"

    package = SimpleNamespace()
    torch = SimpleNamespace(ops=SimpleNamespace(cann_bench=SimpleNamespace(gelu=gelu)))
    assert registered_callable(package, torch, "gelu")() == "registered"
    with pytest.raises(AttributeError, match="gelu_v2"):
        registered_callable(package, torch, "gelu_v2")


def test_device_profile_manifest_reuses_same_source_after_remeasurement(tmp_path):
    cfg = source_fixture(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("same source")
    campaign = Campaign(tmp_path / "campaign", cfg)
    cid = campaign.submit(source)
    campaign.run_next(FakeSteps(valid_report(cfg)))
    first = campaign.candidates()[0]
    plan = DeviceProfilePlan(("level1/exp_1",))
    plan_record = {"case_ids": list(plan.case_ids), "timeout_s": plan.timeout_s}
    plan_id = hashlib.sha256(
        json.dumps(plan_record, sort_keys=True).encode()
    ).hexdigest()[:16]
    directory = campaign.root / "device_profile" / cid / plan_id
    directory.mkdir(parents=True)
    summary = directory / "summary.json"
    summary.write_text("{}")

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    manifest = directory / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "candidate": cid,
                "source_sha256": first["sha256"],
                "official_report": first["report"],
                "official_report_sha256": digest(Path(first["report"])),
                "plan": plan_record,
                "cases": [
                    {"summary_path": str(summary), "summary_sha256": digest(summary)}
                ],
            }
        )
    )
    second = valid_report(cfg)
    second["diagnostic_note"] = "fresh measurement"
    campaign.run_next(FakeSteps(second), remeasure_for=cid)
    assert collect(campaign, cid, plan) == manifest


@pytest.mark.parametrize("completed", [True, False])
def test_profile_installed(tmp_path, monkeypatch, completed):
    cfg = source_fixture(tmp_path)
    source = tmp_path / "source"
    source.mkdir()
    (source / "kernel.cpp").write_text("passing kernel")
    campaign = Campaign(tmp_path / "run", cfg)
    campaign.host_lock = tmp_path / "host.lock"
    campaign.host_marker = tmp_path / "host.json"
    candidate_id = campaign.submit(source)
    dist = campaign.root / "work" / candidate_id / "dist"
    dist.mkdir(parents=True)
    with ZipFile(dist / "candidate.whl", "w") as wheel:
        wheel.writestr("cann_bench/_C.abi3.so", b"candidate extension")
    monkeypatch.setattr(
        "campaign_foundation.device_profile.pinned_operator_symbol",
        lambda config: "exp",
    )
    is_file = Path.is_file
    monkeypatch.setattr(
        Path, "is_file", lambda path: path.name == "msprof" or is_file(path)
    )
    calls = []

    def msprof(runner, stage, command, cwd, timeout):
        calls.append((runner.candidate_id, stage, timeout))
        output = Path(
            next(arg for arg in command if arg.startswith("--output=")).split("=", 1)[1]
        )
        app = shlex.split(
            next(arg for arg in command if arg.startswith("--application=")).split(
                "=", 1
            )[1]
        )
        runtime = Path(app[app.index("--runtime") + 1])
        assert (
            runtime / "cann_bench/_C.abi3.so"
        ).read_bytes() == b"candidate extension"
        assert (
            app[app.index("--extension-sha256") + 1]
            == hashlib.sha256(b"candidate extension").hexdigest()
        )
        if completed:
            Path(app[app.index("--result-path") + 1]).write_text(
                json.dumps({"case_id": 1, "symbol": "exp"})
            )
        reports = output / "PROF_1" / "mindstudio_profiler_output"
        reports.mkdir(parents=True)
        (reports / "op_summary_1.csv").write_text(
            "OP Type,Task Duration(us),Block Num,aiv_vec_ratio,aiv_scalar_ratio,"
            "aiv_mte2_ratio,aiv_mte3_ratio\nExp,100,1,0.2,0.1,0.8,0.6\n"
        )
        return output

    monkeypatch.setattr("campaign_foundation.device_profile.ProcessRunner.run", msprof)
    captures = []
    plan = DeviceProfilePlan(("level1/exp_1",), 30)

    def after_success(cid):
        if completed:
            captures.append(collect(campaign, cid, plan, already_installed=True))
        else:
            with pytest.raises(RuntimeError, match="msprof target did not complete"):
                collect(campaign, cid, plan, already_installed=True)

    campaign.run_next(FakeSteps(valid_report(cfg)), after_success=after_success)
    assert calls == [(candidate_id, "device_profile_level1_exp_1", 30)]
    if not completed:
        return
    manifest = json.loads(captures[0].read_text())
    assert manifest["candidate"] == candidate_id
    assert manifest["source_sha256"] == campaign.candidates()[0]["sha256"]
    assert collect(campaign, candidate_id, plan) == captures[0]
