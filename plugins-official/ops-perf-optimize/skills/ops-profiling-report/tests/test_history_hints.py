# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""History is optional, bounded metadata. Recovery does not add another sample."""

import argparse
import fcntl
import json
import subprocess
import sys
from pathlib import Path

import capture_history as hints
import pytest
from msopprof_fixture import backend, captured


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("CANNBOT_PROJECT_ROOT", str(tmp_path))


def query(*argv):
    cli = argparse.ArgumentParser()
    hints.add_parser(cli.add_subparsers())
    args = cli.parse_args(["history", *argv])
    return args.handler(args)


def remember_versioned_samples():
    hints.remember(
        "msopprof",
        "BasicInfo",
        8,
        "ok",
        cores=0,
        size=1024,
        features=["x", "y"],
        version="1",
        capture_seconds=7,
        parse_seconds=1,
    )
    hints.remember(
        "msopprof",
        "BasicInfo",
        20,
        "timeout",
        cores="0",
        size="1024",
        features="x,y",
        version="1",
        failure="timeout",
    )
    hints.remember(
        "msopprof",
        "BasicInfo",
        0,
        "reused",
        cores=0,
        size=1024,
        features="x,y",
        version="1",
    )
    hints.remember("msopprof", "BasicInfo", 2, "ok", version="2")


def test_versions_failures_and_typed_hints():
    assert query()["reason"] == "no_history"
    assert not hints.cache().exists()
    remember_versioned_samples()
    result = query(
        "--tool",
        "msopprof",
        "--version",
        "1",
        "--features",
        "x,y",
        "--cores",
        "0",
        "--size",
        "1024",
    )
    assert result["performance_eligible"] is False
    (g,) = result["groups"]
    assert g["samples"] == 3 and g["succeeded"] == 1
    assert g["failures"] == {"timeout": 1}
    assert g["success_costs"]["seconds"] == {"n": 1, "min": 8, "median": 8, "max": 8}
    assert g["success_costs"]["capture_seconds"]["min"] == 7
    assert query()["group_count"] == 2
    assert not query("--status", "timeout")["groups"][0]["success_costs"]
    assert hints.capability_fingerprint(
        {"help": "different"}
    ) != hints.capability_fingerprint({"help": "same version"})


def test_legacy_cli_drops_logs_and_skips_corrupted_rows():
    script = Path(hints.__file__)
    args = [sys.executable, "-B", str(script), "--tool", "npusim"]
    subprocess.run(
        [
            *args,
            "--operation",
            "record",
            "--seconds",
            "2.5",
            "--status",
            "ok",
            "--features",
            "/sensitive/input",
        ],
        check=True,
    )
    with hints.cache().open("ab") as stream:
        stream.write(b'bad\n\xff\n{"seconds":NaN}\n[]\n')
        stream.write(
            b'{"tool":"npusim","operation":"record","status":"failed","seconds":14,"argv":["private"]}\n'
        )
    rows = json.loads(subprocess.check_output(args))
    assert len(rows) == 2 and rows[0]["seconds"] == 2.5
    assert "features" not in rows[0] and "argv" not in rows[1]
    assert b"sensitive" not in hints.cache().read_bytes()
    with hints.cache().open("ab") as stream:
        stream.write(b'{"partial"')
    hints.remember("npusim", "record", 9, "ok")
    assert hints.recent()[-1]["seconds"] == 9


def test_history_bounded_and_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(hints, "MAX_BYTES", 1024)
    for i in range(30):
        hints.remember("msprof", "invocation_timing", i, "valid")
    path = hints.cache()
    assert path.stat().st_size <= 1024 and hints.recent()[-1]["seconds"] == 29
    with path.open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        hints.remember("msprof", "invocation_timing", 100, "valid")
        assert query()["reason"] == "busy_or_unavailable"
        # A locked history file must not break an actual collection.
        captured(tmp_path / "run", monkeypatch)
    assert hints.recent()[-1]["seconds"] == 29
    keep = path.rename(tmp_path / "source")
    path.symlink_to(keep)
    content = keep.read_bytes()
    hints.remember("msprof", "invocation_timing", 20, "valid")
    assert keep.read_bytes() == content and not hints.recent()


def test_bound_collection_and_recovery(tmp_path, monkeypatch):
    plan, identity, attempt, _ = captured(tmp_path / "run", monkeypatch)
    (row,) = hints.recent(tool="msopprof", operation="BasicInfo")
    assert (
        row["status"] == "valid" and row["fingerprint"] == plan["tool"]["sha256"][:16]
    )
    assert row["seconds"] == round(attempt["tool_elapsed_seconds"], 6)
    assert str(tmp_path) not in hints.cache().read_text()
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    assert (
        backend.recover_attempt(plan, identity, attempt, recovery)["status"] == "valid"
    )
    assert len(hints.recent()) == 1


def test_compute_costs_do_not_merge_capture_and_import(tmp_path):
    def action(log, seconds):
        return {"log": {"path": str(tmp_path / log)}, "elapsed_s": seconds}

    archive = tmp_path / "fixture.npu-rep"
    archive.write_bytes(b"test archive")
    info = {
        "kind": "npu_compute_capture",
        "status": "ok",
        "archive": {"path": str(archive)},
        "tool": {"sha256": "f" * 64},
        "sections": ["SourceCounter", "Occupancy"],
        "actions": [
            action("sections.log", 1),
            action("capture.log", 3),
            action("import.log", 2),
        ],
        "tool_elapsed_seconds": 6,
    }
    hints.remember_compute(info)
    hints.remember_compute(
        {
            **info,
            "kind": "npu_compute_import",
            "actions": info["actions"][-1:],
            "tool_elapsed_seconds": 2,
        }
    )
    assert query()["group_count"] == 2
    (data,) = hints.recent(operation="capture")
    assert (
        data["capture_seconds"] == 3
        and data["parse_seconds"] == 2
        and data["output_bytes"] == 12
    )
    assert data["features"] == "SourceCounter,Occupancy"
    assert "capture_seconds" not in hints.recent(operation="import")[0]
    assert str(tmp_path) not in hints.cache().read_text()
