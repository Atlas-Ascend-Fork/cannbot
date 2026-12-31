# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Collector integration with a synthetic CLI boundary; never accesses an NPU."""

import json
import fcntl

import pytest

from test_profile_evidence import evidence, fixture, write, fake_capture, screening
import collect_profile as collector
import report_common


def _fail_poll(_):
    pytest.fail("polling a contended single device")


def _release_child(child, runner, *args, **kwargs):
    child.stdin.close()
    return runner(*args, **kwargs)


def _assert_busy_wait(device_lease, log):
    with report_common.operation() as timing:
        with pytest.raises(BlockingIOError, match="busy"):
            with device_lease.wait_for_lease(0, log, 0.05):
                pytest.fail("acquired a busy device")
    assert timing["device_wait_seconds"] > 0
    assert not log.exists()


def _assert_reserved_wait(device_lease, path, log):
    with device_lease.reserve([0], log, timeout=3) as device:
        with device_lease.wait_for_lease(device, log, 1):
            with path.open() as contender:
                _assert_lock_busy(contender)


def _assert_lock_busy(contender):
    with pytest.raises(BlockingIOError):
        fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_mock_device_lease_excludes_same_device_until_release(tmp_path, mock_device_lease):
    import device_lease

    log = tmp_path / "device.jsonl"
    with device_lease.lease(0, log):
        assert (mock_device_lease / "ops-perf-device-0.lock").is_file()
        with pytest.raises(BlockingIOError, match="device 0 busy"):
            with device_lease.lease(0, log):
                pytest.fail("second lease acquired a busy device")
        with device_lease.lease(1, log):
            assert (mock_device_lease / "ops-perf-device-1.lock").is_file()
    with device_lease.lease(0, log):
        pass


@pytest.mark.parametrize("samples", [1, 3])
def test_registered_collector_preserves_captures_on_resume(
    tmp_path, monkeypatch, mock_device_lease, samples
):
    from summarize_performance_effects import summarize

    paths = fixture(tmp_path, samples=False, count=samples)
    plan = json.loads(paths[0].read_text())
    plan["frequency_policy"] = "record_only"
    plan.pop("rated_frequency_mhz")
    registration = json.loads(paths[1].read_text())
    registration["artifacts"] = [write(paths[0], plan)]
    write(paths[1], registration)
    monkeypatch.setenv("ASCEND_HOME_PATH", "/example/cann")
    calls = fake_capture(monkeypatch, plan, 1600)
    out = tmp_path / "fresh-collection"
    collector.collect(paths[0], paths[1], out)
    assert len(calls) == samples * 2
    summary = summarize(out / "baseline.csv", out / "candidate.csv")
    assert summary["cases"][0]["classification"] == "improvement"
    collector.collect(paths[0], paths[1], out)
    assert len(calls) == samples * 2
    # A fresh registration cannot re-label previously collected samples.
    registration = json.loads(paths[1].read_text())
    registration["issued_at"] = "2025-01-02T00:00:00+00:00"
    write(paths[1], registration)
    with pytest.raises(ValueError, match="another plan or registration"):
        collector.collect(paths[0], paths[1], out)
    assert len(calls) == samples * 2


def test_outer_zero_with_no_report_is_a_retained_failure_not_success(
    tmp_path, monkeypatch, mock_device_lease
):
    paths = fixture(tmp_path, samples=False)
    monkeypatch.setenv("ASCEND_HOME_PATH", "/example/cann")
    fake_capture(monkeypatch, json.loads(paths[0].read_text()))

    def failed(command, cwd, environment, log):
        log.write_text("real outer exit 0; target failed before report creation")
        return 0

    monkeypatch.setattr(report_common, "run_capture", failed)
    out = tmp_path / "failed-collection"
    with pytest.raises(ValueError, match="retained failed"):
        collector.collect(paths[0], paths[1], out)
    attempt = json.loads((out / "sample-00/attempt-00/attempt.json").read_text())
    assert attempt["returncode"] == 0 and attempt["status"] == "failed"
    assert attempt["capture_seconds"] + attempt["parse_seconds"] == pytest.approx(
        attempt["tool_elapsed_seconds"]
    )
    assert attempt["wall_seconds"] >= attempt["tool_elapsed_seconds"]
    assert not (out / "collection.json").exists()


def test_screened_search_can_select_a_provisional_reference(
    tmp_path,
):
    import search_policy as search
    from summarize_performance_effects import summarize

    from test_profile_identity import git_fixture

    paths, plan, manifest, identities = git_fixture(tmp_path)
    paths[3].write_text("case_id,total_us\ncase,100\n")
    paths[4].write_text("case_id,total_us\ncase,90\n")
    summary = summarize(paths[3], paths[4])
    reports = screening(paths)
    result = {
        "outcome": "screened",
        "provisional": True,
        "screening_evidence": {"case": reports},
        "scheme_id": "candidate",
        "effect_summary": evidence.receipt(paths[3]),
    }
    contract = {"case_ids": ["case"], "target_socs": ["Ascend950"]}
    search.checked_screening(result, manifest, contract, identities, summary, [])
    # Selection only changes the working reference.
    record = {
        "performance": {
            "selected_candidate": "candidate",
            "round_summary": str(paths[3]),
        }
    }
    classification, _ = search.candidate_selection(
        record, result, summary, identities["candidate"], manifest, {"baseline"}
    )
    assert classification == "provisional_improvement"

    # Each case has its own input snapshot; only its two sides must agree.
    snapshot = write(tmp_path / "second-inputs.json", {"input": "second case"})
    second = screening(paths, "second", snapshot)
    result["screening_evidence"]["second"] = second
    contract["case_ids"].append("second")
    summary["cases"].append({**summary["cases"][0], "case_id": "second"})
    search.checked_screening(result, manifest, contract, identities, summary, [])
    result["screening_evidence"]["second"] = screening(
        paths, "second", snapshot, plan["snapshot"]
    )
    with pytest.raises(ValueError, match="inputs differ within case"):
        search.checked_screening(result, manifest, contract, identities, summary, [])


def _exercise_busy_device(path, log, monkeypatch, device_lease):
    import subprocess
    import sys

    owner = """
import fcntl, sys
with open(sys.argv[1], "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    print("ready", flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", owner, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout.readline().strip() == "ready"
        try:
            monkeypatch.setattr(device_lease.time, "sleep", _fail_poll)
            _assert_busy_wait(device_lease, log)
            run = subprocess.run
            monkeypatch.setattr(
                device_lease.subprocess,
                "run",
                lambda *args, **kwargs: _release_child(child, run, *args, **kwargs),
            )
            _assert_reserved_wait(device_lease, path, log)
        finally:
            child.stdin.close()


def test_single_device_uses_kernel_wait_and_keeps_lock_until_exit(
    tmp_path, mock_device_lease, monkeypatch
):
    import shutil
    import device_lease

    if not shutil.which("flock"):
        pytest.skip("requires the flock helper")
    path = mock_device_lease / "ops-perf-device-0.lock"
    log = tmp_path / "device.jsonl"
    _exercise_busy_device(path, log, monkeypatch, device_lease)
    with device_lease.lease(0, log):
        pass
