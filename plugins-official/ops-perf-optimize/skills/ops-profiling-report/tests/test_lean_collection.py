# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""No hardware is accessed in these tests."""

import json
from types import SimpleNamespace
from pathlib import Path

import pytest

import capture_history
import device_lease
import initial_capture
import report_contract


def test_known_single_uses_one_tool_and_resumes(tmp_path, monkeypatch):
    calls = []

    def run(cmd, cwd, stdout, stderr):
        calls.append(cmd)
        dest = Path(cmd[1])
        dest.mkdir()
        (dest / "raw.csv").write_text("raw")
        return SimpleNamespace(returncode=0)

    op = SimpleNamespace(
        find_tool=lambda: "op",
        build_command=lambda tool, runner, raw, **opts: [tool, str(raw)],
        analysis_blocks=lambda log: [],
        inspect_collection=lambda raw: {
            "records": [
                {
                    "op_name": "hot",
                    "block_dim": 3,
                    "duration_us": 1,
                    "pid": 2,
                    "device_id": 4,
                    "source": {"path": str(raw / "raw.csv")},
                    "line": 2,
                }
            ]
        },
    )

    def backend(q):
        assert q["provider"] == "msopprof"
        return SimpleNamespace(tools=op)

    from contextlib import nullcontext

    monkeypatch.setattr(device_lease, "lease", lambda *args: nullcontext())
    monkeypatch.setattr(initial_capture.subprocess, "run", run)
    monkeypatch.setattr(
        initial_capture.device_context, "probe", lambda *a: {"physical_device": 4}
    )
    ctx = dict(
        cwd=str(tmp_path),
        case_id="x",
        application_device=0,
        runner=["/bin/true"],
        measurement="kernel_timing",
        known_target={"report_op_name": "hot", "basis": "single"},
    )
    for _ in range(2):
        r = initial_capture.initialize(ctx, tmp_path / "known", backend)
        assert r["status"] == "ready"
        assert (
            json.loads(Path(r["report"]).read_text())["kernel_alignment"][0]["scope"]
            == "target"
        )
    assert len(calls) == 1
    ctx["known_target"]["block_dim"] = 4
    with pytest.raises(ValueError, match="target mismatch"):
        initial_capture.initialize(ctx, tmp_path / "bad", backend)


def test_compete_and_release(tmp_path, monkeypatch):
    monkeypatch.setattr(
        device_lease,
        "observe",
        lambda d: {"pids": [1], "active_percent": int(d == 65401)},
    )
    log = tmp_path / "state"
    with device_lease.lease(65400, log):
        with device_lease.reserve([65400, 65401, 65402], log) as chosen:
            assert chosen == 65402
        with pytest.raises(BlockingIOError):
            with device_lease.reserve([65400, 65401], log):
                pytest.fail("all devices busy")
    with device_lease.lease(65400, log):
        pass


def test_optional_hints_are_local(tmp_path, monkeypatch):
    monkeypatch.setenv("CANNBOT_PROJECT_ROOT", str(tmp_path))
    f = capture_history.cache()
    f.parent.mkdir()
    f.write_text("{broken data}\n")
    capture_history.remember(
        "npusim",
        "record",
        2.5,
        "ok",
        soc="Ascend950",
        workload="mix",
        features="/private/path",
        fingerprint="abc",
    )
    (row,) = capture_history.recent(soc="Ascend950", fingerprint="abc")
    assert row["seconds"] == 2.5 and "features" not in row
    assert capture_history.recent(fingerprint="other") == []
    monkeypatch.setenv("CANNBOT_PROJECT_ROOT", str(tmp_path / "other"))
    assert capture_history.recent() == []


def test_protocol_settings_and_statistic():
    b = {"protocol": {"profiler": "msopprof", "replay_mode": "kernel", "warmup": 3}}
    report_contract.check_standard(b, {"warmup": 3, "cache": "clear_l2"})
    for other in [
        {"measurement": "invocation_timing"},
        {"warmup": 5},
        {"cache": "preserve"},
    ]:
        with pytest.raises(ValueError):
            report_contract.check_standard(b, other)
    assert [
        report_contract.reduce_samples([2, 3, 7], stat)
        for stat in ("min", "median", "mean")
    ] == [2, 3, 4]


def test_external_activity_and_nested_lease(tmp_path, monkeypatch):
    snapshots = iter([{"pids": [1]}, {"pids": [1, 2]}])
    monkeypatch.setattr(device_lease, "observe", lambda d: next(snapshots))
    log = tmp_path / "lease"
    with device_lease.reserve([65405], log) as device:
        with device_lease.lease(device, log):
            pass
    assert json.loads(log.read_text().splitlines()[-1])["review"]


def test_measurement_override_and_retired_request(monkeypatch):
    def prep(ctx):
        return {
            "protocol": {
                "profiler": "msopprof",
                "warmup": ctx.get("warmup"),
                "replay_mode": "kernel",
            }
        }

    monkeypatch.setattr(
        report_contract, "report_adapter", lambda name: SimpleNamespace(prepare=prep)
    )
    q = report_contract.prepare(
        {
            "performance_standard": {"measurement": "kernel_timing", "warmup": 7},
        }
    )
    assert q["protocol"]["warmup"] == 7
    for context in ({"batch": True}, {"per_tool": {"msopprof": {"batch": True}}}):
        with pytest.raises(ValueError, match="batch timing was removed"):
            report_contract.prepare(context)


def test_probe_cache_is_scoped_and_sensitive_to_changes(tmp_path, monkeypatch):
    from report_common import receipt

    exe = tmp_path / "prof"
    exe.write_text("v1")
    calls = []

    def discovery(path):
        calls.append(path)
        return {"tool": receipt(path), "options": []}

    mod = SimpleNamespace(
        __name__="test", find_tool=lambda _: exe, capabilities=discovery
    )
    with device_lease.probe_session():
        value = report_contract.capabilities(mod, None)
        value["options"].append("pollution")
        assert not report_contract.capabilities(mod, None)["options"]
        assert len(calls) == 1
        exe.write_text("v2")
        report_contract.capabilities(mod, None)
        monkeypatch.setenv("ASCEND_HOME_PATH", "/different")
        report_contract.capabilities(mod, None)
        assert len(calls) == 3
    report_contract.capabilities(mod, None)
    assert len(calls) == 4
