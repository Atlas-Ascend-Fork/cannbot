# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""One-shot screening with a synthetic runner and the shared physical device lock."""

import fcntl
import json
import os
from pathlib import Path
import py_compile
import subprocess
import sys
from types import SimpleNamespace

import pytest

from device_fixture import binding
from ops_perf_test_paths import ROOT

SCRIPTS = ROOT / "skills/ops-perf-optimize-workflow/scripts"
sys.path.insert(0, str(SCRIPTS))
import fast_screen as screen

RUNNER = r"""
import fcntl
import os
from pathlib import Path
from receipts import receipt

here = Path(__file__).parent
def event(name):
    with (here / "ops-perf-device-47.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = False
        except BlockingIOError:
            locked = True
    with (here / "events").open("a") as log:
        log.write(f"{name} {locked} {os.getpid()}\n")

def build(plan, root, *, clean):
    event("build")
    if clean:
        (root / "cold-build").write_text("clean request received")
    for case in plan["cases"]:
        (root / case).write_bytes(Path(plan["sources"][0]).read_bytes())
    if plan["parameters"].get("fault") == "build":
        raise RuntimeError("compiler error")
    return {case: [case] for case in plan["cases"]}

def prepare(plan, root):
    event("prepare")
    return "prepared"

def load(plan, root, prepared):
    event("load")
    assert prepared == "prepared"
    class Runner:
        fault = plan["parameters"].get("fault")
        drift = False

        def identity(self, case):
            observed = receipt(root / case)
            if self.drift:
                observed["sha256"] = "a"*64
            hardware = dict(plan["hardware"])
            if self.fault == "soc":
                hardware["soc"] = "wrong-soc"
            return dict(application_device=plan["application_device"], hardware=hardware,
                        loaded_artifacts=[observed])

        def check(self, case):
            event("check-" + case)
            if self.fault == "source":
                Path(plan["sources"][0]).write_text("edited")
            if self.fault == "loaded":
                self.drift = True
            return 1 if self.fault == "golden" and case == "B" else True

        def measure(self, case):
            event("measure-" + case)
            if self.fault == "artifact":
                (root / case).write_text("tampered")
            if self.fault == "runner":
                raise BlockingIOError("failure inside runner")
            if self.fault == "nan":
                return float("nan")
            return 2.0 if case == "A" else 4.0

        def close(self):
            event("close")
    return Runner()
"""


@pytest.fixture
def job(tmp_path, monkeypatch):
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER)
    source = tmp_path / "op.py"
    source.write_text("source")
    deps = tmp_path / "deps"
    deps.mkdir()
    (deps / "header.inc").write_text("header")
    compiler = tmp_path / "compiler"
    compiler.write_text("compiler")
    plan = dict(
        backend="ascendc",
        runner=str(runner),
        sources=[str(source)],
        dependencies=[str(deps)],
        toolchain=[str(compiler)],
        hardware=dict(soc="test-soc", arch="test-arch", cube=32, vector=64),
        parameters={},
        cases=["A", "B"],
        application_device=0,
        physical_device=47,
    )
    path = tmp_path / "plan.json"
    cache = tmp_path / "cache"
    calls = []

    # Relocate only the lock file. The same lease and kernel flock guard each batch.
    mock_os = SimpleNamespace(**vars(os))

    def local_open(name, *args):
        assert name.name == "ops-perf-device-47.lock"
        flags = args[0]
        mode = args[1] if len(args) > 1 else 0o644
        return os.open(tmp_path / name.name, flags, mode)

    mock_os.open = local_open

    mock_binding = binding(0, 47, visible="3")

    def probe(application, environment):
        calls.append(application)
        return dict(
            mock_binding, environment=screen.device_context.snapshot(environment)
        )

    monkeypatch.setenv("ASCEND_RT_VISIBLE_DEVICES", "3")
    monkeypatch.setattr(screen.device_context, "_probe", probe)
    monkeypatch.setattr(screen.device_lease, "os", mock_os)
    monkeypatch.setattr(
        screen.device_lease, "observe", lambda device: {"device": device}
    )
    count = 0

    def command(out, *options):
        path.write_text(json.dumps(plan))
        return [
            str(SCRIPTS / "fast_screen.py"),
            "--plan",
            str(path),
            "--cache",
            str(cache),
            "--out",
            str(out),
            *options,
        ]

    def run(*options, failure=False):
        nonlocal count
        count += 1
        out = tmp_path / str(count)
        monkeypatch.setattr(sys, "argv", command(out, *options))
        assert screen.main() == (2 if failure else 0)
        data = json.loads((out / "screening.json").read_text())
        assert data["screening_only"] is True and data["performance_eligible"] is False
        assert (data["status"] == "failed") is failure
        if failure:
            assert "cases" not in data
        return data

    def events():
        return [line.split() for line in (tmp_path / "events").read_text().splitlines()]

    return SimpleNamespace(
        plan=plan, calls=calls, command=command, run=run, events=events
    )


def test_one_process_all_checks_first_and_exclusive_device_section(job, tmp_path):
    from report_contract import validate_screening

    report = job.run("--repeat", "2")
    assert report["status"] == "screening_only"
    assert job.calls == [0, 0]
    assert report["device_binding"]["runtime_device"] == 3
    assert report["device_binding"]["physical_device"] == 47
    assert report["checked"] == ["A", "B"]
    assert report["cases"][1] == dict(case_id="B", samples_us=[4.0, 4.0], median_us=4.0)
    assert set(report["timing"]) >= {
        "build_seconds",
        "prepare_seconds",
        "device_wait_seconds",
        "check_seconds",
        "load_seconds",
        "measure_seconds",
        "wall_seconds",
        "cache_wait_seconds",
        "device_seconds",
    }
    events = [
        "build",
        "prepare",
        "load",
        "check-A",
        "check-B",
        "measure-A",
        "measure-B",
        "measure-A",
        "measure-B",
        "close",
    ]
    assert job.events() == [
        [name, str(i >= 2), str(report["pid"])] for i, name in enumerate(events)
    ]
    assert {p.name for p in (tmp_path / "1").iterdir()} == {
        "device.jsonl",
        "screening.json",
    }
    with pytest.raises(ValueError, match="invalid diagnostic report"):
        validate_screening(report)


@pytest.mark.parametrize(
    ("fault", "reason", "measures"),
    [
        ("source", "dependency changed", 0),
        ("golden", "golden check failed", 0),
        ("loaded", "loaded identity mismatch", 0),
        ("soc", "loaded identity mismatch", 0),
        ("artifact", "dependency changed", 1),
        ("runner", "failure inside runner", 1),
        ("nan", "invalid screening time", 1),
    ],
)
def test_failure_stops_batch_without_partial_timing(job, fault, reason, measures):
    job.plan["parameters"]["fault"] = fault
    report = job.run("--repeat", "3", failure=True)
    assert reason in report["error"]
    assert sum(event.startswith("measure-") for event, *_ in job.events()) == measures
    assert job.events()[-1][0] == "close"
    assert job.calls == [0, 0]


def test_device_busy_and_wrong_mapping_do_not_load(job, tmp_path):
    with (tmp_path / "ops-perf-device-47.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert "busy" in job.run("--wait-seconds", "0", failure=True)["error"]
    job.plan["physical_device"] = 3
    assert "runtime mapping" in job.run(failure=True)["error"]
    assert not any(event == "load" for event, *_ in job.events())


def test_runtime_mapping_changed_at_acquisition(job, monkeypatch):
    probe = getattr(screen.device_context, "_probe")

    def changed(application, environment):
        result = probe(application, environment)
        return result if len(job.calls) == 1 else dict(result, physical_device=3)

    monkeypatch.setattr(screen.device_context, "_probe", changed)
    assert "runtime device changed" in job.run(failure=True)["error"]
    assert [event for event, *_ in job.events()] == ["build", "prepare"]


def test_change_while_queued_blocks_old_program(job, tmp_path, monkeypatch):
    with (tmp_path / "ops-perf-device-47.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)

        # Simulate release only after the first non-blocking acquire fails.
        which = screen.device_lease.shutil.which

        def resolve(name):
            if name == "flock":
                Path(job.plan["sources"][0]).write_text("edited")
                fcntl.flock(lock, fcntl.LOCK_UN)
            return which(name)

        monkeypatch.setattr(screen.device_lease.shutil, "which", resolve)
        assert "dependency changed" in job.run(failure=True)["error"]
    assert [event for event, *_ in job.events()] == ["build", "prepare"]


def test_cache_reuse_integrity_and_clean_rebuild(job):
    first = job.run("--prepare-only")
    assert first["status"] == "prepared" and not job.calls
    assert not first["build"]["hit"]
    second = job.run()
    assert second["build"]["hit"] and first["build"]["root"] == second["build"]["root"]
    assert second["timing"]["build_seconds"] == 0
    old = Path(first["build"]["root"]) / "A"
    old.write_text("tampered")
    assert "--clean" in job.run(failure=True)["error"]
    fresh = job.run("--clean")
    assert not fresh["build"]["hit"]
    assert (Path(fresh["build"]["root"]) / "cold-build").is_file()
    assert fresh["build"]["root"] != first["build"]["root"]
    assert old.read_text() == "tampered"
    assert job.run()["build"]["hit"]


def test_failed_build_never_publishes_or_acquires_device(job, tmp_path):
    job.plan["parameters"]["fault"] = "build"
    assert "compiler error" in job.run(failure=True)["error"]
    assert not list((tmp_path / "cache").rglob("latest.json"))
    assert not job.calls


def test_cache_key_includes_dependency_closure_toolchain_environment_hardware_and_dsl(
    job, tmp_path, monkeypatch
):
    import dsl_evidence

    environment = {"package_files": [], "dsl_version": "1"}

    def snapshot():
        assert Path(sys.path[0]) == Path(job.plan["runner"]).parent
        return environment

    monkeypatch.setattr(dsl_evidence, "environment_snapshot", snapshot)

    def key():
        return job.run("--prepare-only")["build"]["key"]

    keys = [key()]
    for path in ("op.py", "deps/header.inc", "compiler"):
        (tmp_path / path).write_text("changed")
        keys.append(key())
    monkeypatch.setenv("CFLAGS", "-O3")
    keys.append(key())
    job.plan["hardware"]["cube"] = 16
    keys.append(key())
    job.plan.update(
        backend="cannbot_dsl",
        dsl=dict(
            repo_root=str(tmp_path), entrypoint="op:compute", execution_mode="jit"
        ),
    )
    keys.append(key())
    job.plan["dsl"]["execution_mode"] = "aot"
    keys.append(key())
    environment["dsl_version"] = "2"
    keys.append(key())
    job.plan["parameters"]["stride"] = 32
    keys.append(key())
    assert len(set(keys)) == len(keys)
    assert job.run()["build"]["hit"]


def test_concurrent_offline_cli_shares_one_build(job, tmp_path):
    first = job.command(tmp_path / "one", "--prepare-only")
    second = job.command(tmp_path / "two", "--prepare-only")
    processes = [
        subprocess.Popen([sys.executable, "-B", *args]) for args in (first, second)
    ]
    assert [p.wait(timeout=30) for p in processes] == [0, 0]
    assert [event for event, *_ in job.events()] == ["build"]
    builds = [
        json.loads((tmp_path / name / "screening.json").read_text())["build"]
        for name in ("one", "two")
    ]
    assert builds[0]["root"] == builds[1]["root"]
    assert builds[0]["hit"] != builds[1]["hit"]


def test_revised_python_source_does_not_import_old_bytecode(job, tmp_path):
    source = tmp_path / "op.py"
    source.write_text("value = 'old'")
    when = source.stat().st_mtime_ns
    py_compile.compile(str(source), doraise=True)
    source.write_text("value = 'new'")
    os.utime(source, ns=(when, when))
    Path(job.plan["runner"]).write_text(
        "import op\n"
        "def build(plan, root, *, clean):\n"
        "    (root / 'artifact').write_text(op.value)\n"
        "    return {case: ['artifact'] for case in plan['cases']}\n"
    )
    out = tmp_path / "revision"
    subprocess.run(
        [sys.executable, "-B", *job.command(out, "--prepare-only")],
        timeout=30,
        check=True,
    )
    root = json.loads((out / "screening.json").read_text())["build"]["root"]
    assert (Path(root) / "artifact").read_text() == "new"
