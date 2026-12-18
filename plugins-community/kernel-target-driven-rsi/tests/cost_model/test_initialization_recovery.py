# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Calibration must make bounded progress without changing measurement semantics."""

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

import pytest

from cost_model import Primitive, Profile
from cost_model.initialize import MskppBackend, initialize
from examples.fake_exp import FAKE_DEVICE, FakeMskpp


def key(n):
    return Primitive.tile("Exp", "float16", "float16", n, 32)


# Exercise distribution discovery and the real subprocess boundary. This
# simulator only supports Exp, with incompatible output for two tile sizes.
_SIMULATOR = """
from pathlib import Path
from cost_model import Primitive
from examples.fake_exp import FakeMskpp

class Chip:
    output_dir = Path("MSKPP")
    def __init__(self, soc):
        self.chip_name = soc
    def __enter__(self):
        self.output_dir.mkdir()
    def __exit__(self, *args):
        pass
    def enable_metrics(self):
        pass
    def enable_trace(self):
        pass

def Tensor(space, dtype, shape, layout, **kwargs):
    return shape[0]

def vexp(x, out):
    def run():
        key = Primitive.tile("Exp", "float16", "float16", x, 32)
        FakeMskpp().run(None, key, Chip.output_dir, None)
        if x == 128:
            (Chip.output_dir / "Instruction_statistic.csv").write_text("new_layout")
        if x == 256:
            (Chip.output_dir / "trace.json").write_text(
                '{"displayTimeUnit":"ns","traceEvents":[null]}'
            )
    return run
"""


def simulator(site, version, implementation=_SIMULATOR):
    package = site / "mskpp"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(implementation, encoding="utf-8")
    (package / "_C.py").write_text(
        'class arch:\n    def get(): return "Ascend910B4"\n', encoding="utf-8"
    )
    metadata = site / f"mindstudio_kpp-{version}.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        f"Name: mindstudio-kpp\nVersion: {version}\n", encoding="utf-8"
    )
    return MskppBackend(site)


@pytest.fixture
def profile_cache():
    # Keep both the profile and scenario hashes within Windows path limits.
    with TemporaryDirectory() as cache:
        yield Path(cache)


def test_compatible_mskpp_releases_use_separate_profiles(profile_cache):
    device = replace(FAKE_DEVICE, soc="Ascend910B4")
    paths = set()
    for version in ("26.1.0", "26.1.1", "26.2.0", "27.0.0"):
        backend = simulator(profile_cache / version, version)
        path, reused = initialize(profile_cache, device, [key(64)], backend)
        assert not reused
        assert Profile.load(path).lookup(key(64)).ns == 19
        identity = json.loads(path.read_text(encoding="utf-8"))["content"]["identity"]
        assert identity["profiler"]["version"] == version
        assert path not in paths
        paths.add(path)


def test_incompatible_api_and_output_only_skip_affected_scenarios(profile_cache):
    device = replace(FAKE_DEVICE, soc="Ascend910B4")
    backend = simulator(profile_cache, "27.0.0")
    add = Primitive.tile("Add", "float16", "float16", 64, 32)
    points = [key(64), key(128), key(256), add]
    path, _ = initialize(profile_cache, device, points, backend)
    records = Profile.load(path).records
    assert records[key(64)].ns == 19
    for point, reason in (
        (add, "vadd"),
        (key(128), "unrecognized schema"),
        (key(256), "unrecognized trace schema"),
    ):
        assert records[point].ns is None
        assert reason in records[point].reason


def test_incompatible_shared_api_is_reported_by_probe(tmp_path):
    backend = simulator(tmp_path, "26.1.0", _SIMULATOR + "\nChip.enable_trace = None\n")
    probe = backend.probe(FAKE_DEVICE, tmp_path)
    assert probe.modeled_soc is None
    assert "Chip.enable_trace" in probe.reason


def test_parallel_calibration_is_isolated_and_preserves_costs(tmp_path):
    class Concurrent(FakeMskpp):
        def __init__(self):
            super().__init__()
            self.barrier = threading.Barrier(3, timeout=3)

        def run(self, *args):
            self.barrier.wait()
            return super().run(*args)

    points = [key(n) for n in (64, 128, 256)]
    parallel, _ = initialize(
        tmp_path / "parallel", FAKE_DEVICE, points, Concurrent(), workers=3
    )
    serial, _ = initialize(
        tmp_path / "serial", FAKE_DEVICE, points, FakeMskpp(), workers=1
    )
    left, right = Profile.load(parallel), Profile.load(serial)
    assert left.fingerprint == right.fingerprint
    assert {k: r.ns for k, r in left.records.items()} == {
        k: r.ns for k, r in right.records.items()
    }


def test_extended_grid_reuses_finished_primitives_and_refresh_remeasures(tmp_path):
    backend = FakeMskpp()
    initialize(tmp_path, FAKE_DEVICE, [key(64)], backend)
    path, reused = initialize(tmp_path, FAKE_DEVICE, [key(64), key(128)], backend)
    assert not reused
    assert backend.calls == 2
    assert all(r.ns is not None for r in Profile.load(path).records.values())
    initialize(tmp_path, FAKE_DEVICE, [key(64), key(128)], backend, refresh=True)
    assert backend.calls == 4


def test_successful_checkpoints_survive_interrupted_profile_publication(
    tmp_path, monkeypatch
):
    from cost_model import initialize as module

    writer = module.write_manifest

    def interrupt(path, *args, **kwargs):
        if "primitives" not in path.parts:
            raise KeyboardInterrupt()
        return writer(path, *args, **kwargs)

    backend = FakeMskpp()
    with monkeypatch.context() as patch:
        patch.setattr(module, "write_manifest", interrupt)
        with pytest.raises(KeyboardInterrupt):
            initialize(tmp_path, FAKE_DEVICE, [key(64)], backend)
    path, _ = initialize(tmp_path, FAKE_DEVICE, [key(64)], backend)
    assert backend.calls == 1
    assert Profile.load(path).lookup(key(64)).ns == 19


def test_transient_gaps_are_retried_automatically(tmp_path):
    class Transient(FakeMskpp):
        fail = True

        def run(self, *args):
            if self.fail:
                self.fail = False
                raise subprocess.TimeoutExpired("simulator", 0.1)
            return super().run(*args)

    backend = Transient()
    first, _ = initialize(tmp_path, FAKE_DEVICE, [key(64)], backend)
    assert Profile.load(first).lookup(key(64)).ns is None
    second, reused = initialize(tmp_path, FAKE_DEVICE, [key(64)], backend)
    assert not reused
    assert second == first
    assert Profile.load(second).lookup(key(64)).ns == 19


def test_expired_budget_skips_queued_scenarios(tmp_path):
    backend = FakeMskpp()
    # Simulate a probe that consumed the remaining budget without a wall-clock delay.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "cost_model.initialize.time.monotonic",
            lambda: 0 if backend.probes == 0 else 2,
        )
        path, _ = initialize(
            tmp_path, FAKE_DEVICE, [key(64), key(128)], backend, timeout_s=1
        )
    assert backend.calls == 0
    assert all(
        "time budget exhausted" in r.reason for r in Profile.load(path).records.values()
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and flock")
def test_worker_timeout_kills_descendants(tmp_path):
    package = tmp_path / "mskpp"
    package.mkdir()
    pid_file = tmp_path / "child.pid"
    package.joinpath("__init__.py").write_text(
        "import subprocess, sys, time\n"
        "from pathlib import Path\n"
        'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])\n'
        f"Path({str(pid_file)!r}).write_text(str(child.pid))\n"
        "time.sleep(30)\n"
    )
    backend = MskppBackend(tmp_path, scenario_timeout_s=0.7)
    backend.install = (package / "__init__.py", "26.1.0", "test")
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        backend.probe(replace(FAKE_DEVICE, soc="Ascend910B4"), tmp_path)
    assert time.monotonic() - started < 3
    assert pid_file.exists()
    pid = int(pid_file.read_text())
    stat = Path(f"/proc/{pid}/stat")
    assert not stat.exists() or stat.read_text().split(") ", 1)[1][0] == "Z"


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock")
def test_cache_lock_wait_has_deadline(tmp_path):
    import fcntl

    path, _ = initialize(tmp_path, FAKE_DEVICE, [key(64)], FakeMskpp())
    with (tmp_path / f"{path.parent.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(TimeoutError, match="cache lock"):
            initialize(tmp_path, FAKE_DEVICE, [key(64)], FakeMskpp(), timeout_s=0.1)


def test_checkpoint_integrity_and_device_identity(tmp_path):
    backend = FakeMskpp()
    initialize(tmp_path, FAKE_DEVICE, [key(64)], backend)
    checkpoint = next((tmp_path / "primitives").glob("*/profile.json"))
    record = next(iter(Profile.load(checkpoint).records.values()))
    (checkpoint.parent / record.raw_files[0][0]).write_text("corrupt")
    path, _ = initialize(tmp_path, FAKE_DEVICE, [key(64), key(128)], backend)
    assert backend.calls == 3
    assert Profile.load(path).lookup(key(64)).ns == 19
    initialize(tmp_path, replace(FAKE_DEVICE, soc="DifferentChip"), [key(64)], backend)
    assert backend.calls == 4


@pytest.mark.parametrize(
    "kwargs", [{"workers": 0}, {"timeout_s": float("nan")}, {"timeout_s": 0}]
)
def test_invalid_resource_limits_fail_before_work(tmp_path, kwargs):
    backend = FakeMskpp()
    with pytest.raises(ValueError):
        initialize(tmp_path, FAKE_DEVICE, [key(64)], backend, **kwargs)
    assert backend.calls == backend.probes == 0
