# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Runtime symbols and CSV names stay distinct, including repeated names."""

import json

import pytest

from device_fixture import bind_plan
from msopprof_fixture import backend, fake_tool

SYMBOL = "_Z10exp_kernelIDhEvPhS0_lljffj"


def capture(tmp_path, monkeypatch):
    monkeypatch.setenv("ASCEND_RT_VISIBLE_DEVICES", "4")
    tool = fake_tool(tmp_path)
    tool.write_text(
        tool.read_text()
        + f"""
print('[INFO]  Start analyze kernel on device: device4, kernel: {SYMBOL}, name is: 0')
print('  Op Name: B')
print('  Task Duration(us): 5.000000')
print('  Block Dim: 8')
print('  Device Id: 4')
print('  Pid:', os.getpid())
print('[INFO]  Start analyze kernel on device: device4, kernel: unrelated, name is: 1')
print('  Op Name: Unrelated')
"""
    )
    plan = backend.prepare({"tool": str(tool), "kernel_filter": "*exp_kernel*"})
    identity = {"runner": ["/unused/app"], "cwd": str(tmp_path)}
    identity["report_op_name"] = "B"
    plan.update(
        identities={"baseline": identity},
        frequency_policy="record_only",
        effect_case_id="case",
    )
    bind_plan(plan, physical=4)
    monkeypatch.setattr(
        backend.device_context, "probe", lambda *a: plan["device_binding"]
    )
    folder = tmp_path / "capture"
    folder.mkdir()
    attempt = backend.collect_attempt(
        plan,
        identity,
        {"variant": "baseline", "slot": 0, "sample_index": 0},
        folder,
    )
    return plan, identity, attempt


def bound_report(tmp_path, plan, attempt):
    plan_path, attempt_path = tmp_path / "plan.json", tmp_path / "attempt.json"
    plan_path.write_text(json.dumps(plan))
    attempt_path.write_text(json.dumps(attempt))
    return backend.build_bound_report(plan_path, attempt_path, tmp_path / "report")


def test_explicit_report_name_does_not_become_capture_filter(tmp_path, monkeypatch):
    plan, identity, attempt = capture(tmp_path, monkeypatch)
    assert attempt["status"] == "valid", attempt
    assert "--kernel-name=*exp_kernel*" in attempt["command"]
    report = bound_report(tmp_path, plan, attempt)
    assert report["identity"] == identity
    assert backend.validate_screening(report)["duration_us"] == 5


@pytest.mark.parametrize("name", ["", " ", None, "*exp_kernel*"])
def test_report_selector_rejects_empty_names_and_capture_patterns(name):
    with pytest.raises(ValueError, match="exact CSV Op Name"):
        backend.report_op_name({"report_op_name": name})


def test_explicit_wrong_report_name_has_no_implicit_alias(tmp_path, monkeypatch):
    plan, identity, attempt = capture(tmp_path, monkeypatch)
    explicit = {**identity, "report_op_name": "wrong"}
    data = backend.read_bound_records(tmp_path / "capture/output", explicit, plan)
    with pytest.raises(
        ValueError, match="0 matching launches.*expected CSV Op Name='wrong'"
    ):
        backend.select_record(data, explicit, plan)
