# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Use real local file locks and synthetic receipts, without any device."""

import fcntl
import json
import os
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path

import pytest
from prof_status import _process, snapshot


def test_snapshot_reports_observations_not_success(tmp_path):
    log = tmp_path / "run.log"
    raw = tmp_path / "raw"
    raw.mkdir()
    log.write_text("private data\nStart profiling on device 0\nPASS\n")
    (raw / "OpBasicInfo_0.csv").write_text("still being written")
    data = snapshot(raw, log)
    assert data["logs"][0]["markers"] == ["PASS"]
    assert data["logs"][0]["launch_lines"] == 1
    assert data["returncode"] is None and data["coverage"] is None
    assert data["seen"]["types"] == {"OpBasicInfo": 1}
    assert "private" not in json.dumps(data)
    assert snapshot(raw, limit=1)["seen"]["limited"]
    (raw / "loop").symlink_to(raw)
    assert snapshot(raw)["seen"]["limited"]
    assert snapshot(raw / "missing")["seen"]["error"]
    log.write_text("PASS\n" + " " * 65536 + "Op profiling finish.\n")
    (note,) = snapshot(log)["logs"]
    assert note["truncated"] and note["markers"] == ["finish"]


def test_status_never_overwrites_capture_or_exposes_command(tmp_path):
    cmd = tmp_path / "command.json"
    record = tmp_path / "parse-status.json"
    cmd.write_text(json.dumps({"argv": ["sensitive"], "returncode": 0}))
    record.write_text(
        json.dumps(
            {
                "status": "missing_output",
                "command": {
                    "path": str(cmd),
                    "sha256": sha256(cmd.read_bytes()).hexdigest(),
                },
            }
        )
    )
    existing = {p: p.read_bytes() for p in tmp_path.iterdir()}
    data = snapshot(tmp_path)
    assert existing == {p: p.read_bytes() for p in tmp_path.iterdir()}
    assert data["returncode"] == 0
    assert data["recorded"][-1]["status"] == "missing_output"
    assert "sensitive" not in json.dumps(data)
    cmd.write_text('{"launch_error":"sensitive"}')
    data = snapshot(tmp_path)
    assert data["returncode"] is None
    assert data["recorded"][0]["status"] == "launch_failed"
    assert data["recorded"][1]["error"] == "command_changed"
    assert "sensitive" not in json.dumps(data)
    cmd.write_text("{}")
    assert snapshot(cmd)["recorded"][0]["status"] == "no_exit_record"
    cmd.write_text("{")
    assert snapshot(cmd)["recorded"][0]["error"] == "unreadable_or_incomplete"


def test_multiple_attempts_keep_original_and_recovered_selections(tmp_path):
    for directory, number in [(tmp_path, 10), (tmp_path / "recovery-00", 2)]:
        directory.mkdir(exist_ok=True)
        p = directory / "selected-record.json"
        p.write_text(
            json.dumps(
                {
                    "record": {
                        "line": 2,
                        "duration_us": 3.0,
                        "source": {"path": f"{number}/OpBasicInfo.csv"},
                    }
                }
            )
        )
    rows = snapshot(tmp_path)["recorded"]
    assert [row["selected"][0]["csv"] for row in rows] == [
        "10/OpBasicInfo.csv",
        "2/OpBasicInfo.csv",
    ]
    assert rows[0]["path"] == "selected-record.json"
    assert rows[1]["path"] == "recovery-00/selected-record.json"


def test_wait_is_local_and_observes_changes(tmp_path, monkeypatch):
    flag = tmp_path / "capture.log"
    flag.write_text("waiting")
    monkeypatch.setattr(time, "sleep", lambda _: flag.write_text("Start export data"))
    update = snapshot(tmp_path, wait=5)
    assert update["wait_end"] == "changed"
    assert update["logs"][0]["markers"] == ["export"]
    assert not snapshot(log=flag)["seen"]
    with pytest.raises(ValueError):
        snapshot(wait=float("nan"))


def _assert_waiting(proc, lock):
    assert proc.stdout.readline().strip() == "waiting"
    assert _process(proc.pid, -1)["state"] == "pid_reused"
    state = snapshot(pid=proc.pid, wait=0.15)
    assert proc.poll() is None and state["returncode"] is None
    observed = state["process"]
    assert observed["pid"] == proc.pid and observed["start_ticks"] > 0
    if observed["lock_waits"]:
        assert observed["lock_waits"][0]["file"] == lock.name
    assert state["wait_end"] in ("elapsed", "changed")


@pytest.mark.skipif(
    not Path("/proc/self/stat").is_file(), reason="Linux procfs required"
)
def test_wait_reports_process_and_lock_without_affecting_target(tmp_path):
    lock = tmp_path / "sink_file_mutex_0.cfg"
    worker = """
import fcntl, sys
with open(sys.argv[1], 'rb') as f:
    print('waiting',flush=True)
    fcntl.flock(f, fcntl.LOCK_EX)
    print('acquired',flush=True)
"""
    with lock.open("wb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with subprocess.Popen(
            [sys.executable, "-B", "-c", worker, str(lock)],
            text=True,
            stdout=subprocess.PIPE,
        ) as proc:
            try:
                _assert_waiting(proc, lock)
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
            assert proc.wait(timeout=5) == 0
            assert proc.stdout.readline().strip() == "acquired"
        assert snapshot(pid=proc.pid, wait=1)["wait_end"] in (
            "not_visible",
            "pid_reused",
        )


def test_lock_hints_distinguish_owner_and_waiter(monkeypatch):
    from io import StringIO

    import prof_status

    def lock_table(owner, waiter):
        return StringIO(
            f"7: FLOCK  ADVISORY  WRITE {owner} fc:00:87242 0 EOF\n"
            f"7: -> FLOCK ADVISORY WRITE {waiter} fc:00:87242 0 EOF\n"
        )

    pid = os.getpid()
    monkeypatch.setattr(
        prof_status, "open", lambda _: lock_table(pid, pid + 1), raising=False
    )
    assert snapshot(pid=pid)["process"]["lock_waits"] == []
    monkeypatch.setattr(prof_status, "open", lambda _: lock_table(pid + 1, pid))
    assert snapshot(pid=pid)["process"]["lock_waits"] == [{"inode": "fc:00:87242"}]


def test_status_cli_from_unrelated_directory(tmp_path):
    path = Path(__file__).resolve().parents[1] / "scripts/prof.py"
    log = tmp_path / "application.log"
    log.write_text("PASS\n")
    args = [
        sys.executable,
        "-BI",
        str(path),
        "status",
        "--log",
        str(log),
        "--pid",
        str(os.getpid()),
    ]
    out = json.loads(subprocess.check_output(args, cwd=tmp_path))
    assert out["logs"][0]["markers"] == ["PASS"]
    assert out["returncode"] is None
    assert list(tmp_path.iterdir()) == [log]


@pytest.mark.skipif(
    not Path("/proc/sys/kernel/random/boot_id").exists(), reason="Linux procfs required"
)
def test_receipts_not_confused_with_live_pid(tmp_path):
    pid = os.getpid()
    row = {
        "host_boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "pid": pid,
        "start_ticks": _process(pid)["start_ticks"],
        "runner": ["not-for-display"],
    }
    receipt = tmp_path / "target-process.json"
    receipt.write_text(json.dumps(row))
    observed = snapshot(tmp_path, pid=pid)
    assert observed["recorded"][0]["matches_process"]
    assert "not-for-display" not in json.dumps(observed)
    receipt.write_text(json.dumps({**row, "host_boot_id": "other"}))
    assert not snapshot(tmp_path, pid=pid)["recorded"][0]["matches_process"]


@pytest.mark.parametrize(
    "prefix,shift,expected", [("NOT ", 0, []), ("NOT ", 1, []), ("head\n", 0, ["PASS"])]
)
def test_log_tail_does_not_create_a_pass_line(tmp_path, prefix, shift, expected):
    log = tmp_path / "run.log"
    log.write_text(prefix + "PASS\n" + "x" * (65536 - 5 + shift))
    (info,) = snapshot(log)["logs"]
    assert info["truncated"] and info["markers"] == expected
