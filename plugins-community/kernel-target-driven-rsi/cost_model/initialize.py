# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Discover hardware metadata and populate a versioned cache with msKPP simulations."""

from __future__ import annotations

import argparse
import configparser
import csv
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from copy import copy
from dataclasses import asdict, dataclass
from importlib import metadata
from itertools import permutations, product
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from cost_model.cli_output import write_json_line
from cost_model.graph import DTYPE_BYTES
from cost_model.mskpp_schema import (
    RAW_NAMES,
    SYNC_PIPES,
    read_isolated,
    read_rendezvous,
    read_sync_pair,
)
from cost_model.operations import (
    CORE_PIPES,
    LOCAL_ALIGNMENT,
    PAYLOAD_TRANSFERS,
    REDUCTION_APIS,
    SHAPED_VECTOR_APIS,
    TRANSFERS,
    VECTOR_APIS,
    allocation_bytes,
    local_alignment,
    transfer_alignment,
)
from cost_model.profile import (
    CSV_SCHEMA,
    RENDEZVOUS_SCHEMA,
    SCHEMA,
    SYNC_SCHEMA,
    Device,
    Primitive,
    Profile,
    Record,
    ResourceRate,
    digest,
    file_digest,
    write_manifest,
)

VERIFIED_VERSION = "26.1.0"
PROJECTION_DONOR_VERSION = "26.2.0"
SIMULATOR_SOC_POLICY = "exact-or-cann-ascend910b-family-v1"
DEFAULT_SIZES = (16, 64, 256, 1024, 4096, 16384)
DEFAULT_ACTIONS = ("Cast", "Add", "Mul", "Exp", "GM->UB", "UB->GM")
GRID_ACTIONS = (*VECTOR_APIS, "GM->UB", "UB->GM")
ACTIONS = (
    *VECTOR_APIS,
    *TRANSFERS,
    *PAYLOAD_TRANSFERS,
    *REDUCTION_APIS,
    *SHAPED_VECTOR_APIS,
    "MMAD",
    "Rendezvous",
)
VECTOR_SYNC = {
    f"{src}->{dst}"
    for src, dst in permutations(CORE_PIPES["Vector"] & SYNC_PIPES.keys(), 2)
}
SIMULATED_SYNC = {
    f"{src}->{dst}"
    for pipes in CORE_PIPES.values()
    for src, dst in permutations(pipes & SYNC_PIPES.keys(), 2)
}
CANN_MEMORY_KEYS = {
    "L1": "l1_size",
    "L0A": "l0_a_size",
    "L0B": "l0_b_size",
    "L0C": "l0_c_size",
    "BT": "bt_size",
}


def can_simulate(key):
    return key.op in ACTIONS and not (
        key.dma_blocks or key.cache_regime or key.ub_stride_bytes
    )


def detect_soc(npu: int, chip: int) -> str:
    npu_smi = shutil.which("npu-smi")
    if npu_smi is None:
        raise FileNotFoundError("npu-smi is required to detect the chip")
    output = subprocess.check_output(
        [npu_smi, "info", "-t", "board", "-i", str(npu), "-c", str(chip)],
        text=True,
        timeout=20,
    )
    names = re.findall(
        r"^\s*Chip Name\s*:\s*([A-Za-z0-9_-]+)\s*$", output, re.MULTILINE
    )
    if len(names) != 1:
        raise ValueError("npu-smi did not report a unique exact Chip Name")
    return names[0] if names[0].startswith("Ascend") else f"Ascend{names[0]}"


def read_platform(path: Path, soc: str) -> configparser.ConfigParser:
    config = configparser.ConfigParser(interpolation=None, strict=False)
    with path.open(encoding="utf-8") as stream:
        config.read_file(stream)
    if config["version"]["SoC_version"] != soc:
        raise ValueError(f"{path} does not describe SoC {soc}")
    return config


def read_device(soc: str, config_dir: Path) -> Device:
    path = config_dir / f"{soc}.ini"
    config = read_platform(path, soc)
    spec = config["AICoreSpec"]
    alignment = spec.getint("ubblock_size")
    local = {
        space: spec.getint(key)
        for space, key in CANN_MEMORY_KEYS.items()
        if spec.getint(key, fallback=0) > 0
    }
    cube_cores = config["SoCInfo"].getint("cube_core_cnt", fallback=0)
    if cube_cores == 0:
        # 310P 等 AIC-M 混合架构无独立 cube_core_cnt 字段，用 ai_core_cnt 表示 cube(MMAD) 核数。
        cube_cores = config["SoCInfo"].getint("ai_core_cnt", fallback=0)
    return Device(
        soc,
        spec.getint("ub_size"),
        alignment,
        alignment,
        config["SoCInfo"].getint("vector_core_cnt"),
        f"{path} sha256:{file_digest(path)}",
        config["version"].get("Short_SoC_version", ""),
        cube_cores,
        local,
    )


def grid(sizes, dtypes, alignments, operations=DEFAULT_ACTIONS):
    points = set()
    for elements, alignment in product(sizes, alignments):
        if "Cast" in operations:
            for dtype, out_dtype in permutations(dtypes, 2):
                points.add(
                    Primitive.tile("Cast", dtype, out_dtype, elements, alignment)
                )
        for op, dtype in product(set(operations) - {"Cast"}, dtypes):
            if op != "Transpose16" or elements == 256:
                points.add(Primitive.tile(op, dtype, dtype, elements, alignment))
    return tuple(sorted(points))


@dataclass(frozen=True)
class Probe:
    modeled_soc: str | None = None
    reason: str | None = None


def _matching_platforms(config_dir):
    for path in sorted(config_dir.glob("Ascend910B*.ini")):
        if (
            read_platform(path, path.stem)["version"]
            .get("Short_SoC_version", "")
            .casefold()
            != "ascend910b"
        ):
            continue
        yield path.stem


def ascend910b_models(config_dir: Path | None) -> tuple[str, ...]:
    if config_dir is None:
        return ()
    return tuple(_matching_platforms(config_dir))


def _stop_worker(process):
    if os.name != "nt":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    elif process.poll() is None:
        process.kill()
    process.wait()


def _await_worker(process, timeout, command):
    try:
        code = process.wait(timeout=timeout)
        if code:
            raise subprocess.CalledProcessError(code, command)
    finally:
        _stop_worker(process)


class MskppBackend:
    def __init__(
        self,
        extra_site: Path | None = None,
        platform_config: Path | None = None,
        *,
        scenario_timeout_s=30,
    ):
        if not isinstance(
            scenario_timeout_s, (int, float)
        ) or not 0 < scenario_timeout_s < float("inf"):
            raise ValueError("scenario timeout must be positive and finite")
        self.scenario_timeout_s = scenario_timeout_s
        self.deadline = None
        self.extra_site = extra_site
        self.family_models = ascend910b_models(platform_config)
        self.install = None
        self.reason = None
        try:
            search = ([str(extra_site)] if extra_site else []) + sys.path
            distribution = next(
                metadata.distributions(name="mindstudio-kpp", path=search), None
            )
            if distribution is None:
                raise ValueError("mindstudio-kpp distribution is unavailable")
            package = Path(distribution.locate_file("mskpp")).resolve()
            if not (package / "__init__.py").is_file():
                raise ValueError("discovered mindstudio-kpp has no mskpp package")
            files = {
                str(p.relative_to(package)): file_digest(p)
                for p in sorted(package.rglob("*"))
                if p.suffix in {".py", ".so"} and p.is_file()
            }
            self.install = (
                package / "__init__.py",
                distribution.version,
                digest(files),
            )
        except (OSError, ValueError) as exc:
            self.reason = str(exc)

    @property
    def identity(self):
        return {
            "backend": "msKPP",
            "soc_policy": SIMULATOR_SOC_POLICY,
            "ascend910b_models": self.family_models,
            "version": self.install[1] if self.install else None,
            "build_sha256": self.install[2] if self.install else None,
            "runtime": sys.version.split()[0],
            "availability": self.reason,
        }

    @staticmethod
    def _check_tile_constraints(device, point):
        op = PAYLOAD_TRANSFERS.get(point.op, point.op)
        dma = op in TRANSFERS
        required = (
            transfer_alignment(op, device.dma_alignment_bytes)
            if dma
            else LOCAL_ALIGNMENT["L0A"]
            if point.op == "MMAD"
            else device.ub_alignment_bytes
        )
        if point.alignment_bytes != required:
            raise ValueError(
                "msKPP Tensor API does not expose this address alignment class"
            )
        if (
            point.op in TRANSFERS
            and point.elements * DTYPE_BYTES[point.dtype] % required
        ):
            raise ValueError("transfer size violates device DMA alignment")
        if dma:
            buffers = [
                (space, point.dtype, point.elements)
                for space in op.split("->")
                if space != "GM"
            ]
        elif point.op == "MMAD":
            m, k, n = point.dimensions
            buffers = [
                ("L0A", point.dtype, m * k),
                ("L0B", point.dtype, k * n),
                ("L0C", point.out_dtype, m * n),
            ]
        else:
            inputs, output = point.vector_operands
            buffers = [("UB", dtype, extent) for dtype, extent in (*inputs, output)]
        limits = {**device.local_memory_bytes, "UB": device.ub_bytes}
        occupancy = {}
        for space, dtype, elements in buffers:
            align = local_alignment(
                space, device.ub_alignment_bytes, device.dma_alignment_bytes
            )
            occupancy[space] = occupancy.get(space, 0) + allocation_bytes(
                elements * DTYPE_BYTES[dtype], align
            )
        for space, size in occupancy.items():
            if space not in limits:
                raise ValueError(f"device profile has no {space} memory limit")
            if size > limits[space]:
                raise ValueError(
                    f"isolated scenario requires {size} B {space}, above {limits[space]} B"
                )

    def probe(self, device, folder):
        if not self.install:
            return Probe(reason=self.reason)
        projection_donor = self.install[1] == PROJECTION_DONOR_VERSION and device.soc == "Ascend910B1"
        if self.install[1] != VERIFIED_VERSION and not projection_donor:
            return Probe(
                reason=f"msKPP {self.install[1]} has no verified parser/API adapter"
            )
        response = self._worker("probe", device.soc, folder)
        effective = response.get("effective_soc")
        if not effective:
            return Probe(
                reason=response.get("reason", "msKPP did not report a simulator SoC")
            )
        if effective.casefold() == device.soc.casefold():
            return Probe(modeled_soc=device.soc)
        if projection_donor:
            return Probe(reason=f"expected Ascend910B1 projection donor, msKPP selected {effective}")
        members = {name.casefold(): name for name in self.family_models}
        if (
            device.soc_family.casefold() == "ascend910b"
            and device.soc.casefold() in members
            and effective.casefold() in members
        ):
            return Probe(modeled_soc=members[effective.casefold()])
        return Probe(
            reason=f"msKPP selects {effective} outside the allowed SoC family for {device.soc}"
        )

    def run(self, device, point, folder, modeled_soc):
        output, _ = self._scenario(device, point, folder, modeled_soc)
        return output

    def sync_pair(self, device, point, folder, modeled_soc):
        output, response = self._scenario(device, point, folder, modeled_soc)
        return read_sync_pair(output, point, response["cycle_us"])

    def rendezvous(self, device, point, folder, modeled_soc):
        if point.elements > device.vector_cores:
            raise ValueError(
                "rendezvous requires more Vector cores than the target provides"
            )
        output, response = self._scenario(device, point, folder, modeled_soc)
        return read_rendezvous(output, point, response["cycle_us"])

    def _worker(self, mode, soc, folder, *args):
        cwd = str(Path(__file__).resolve().parents[1])
        paths = [cwd]
        if self.extra_site:
            paths.append(str(self.extra_site.resolve()))
        if os.environ.get("PYTHONPATH"):
            paths.append(os.environ["PYTHONPATH"])
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(paths)}
        command = [
            sys.executable,
            "-m",
            "cost_model._mskpp_worker",
            mode,
            soc,
            str(self.install[0]),
            *args,
        ]
        timeout = self.scenario_timeout_s
        if self.deadline is not None:
            timeout = min(timeout, self.deadline - time.monotonic())
        if timeout <= 0:
            raise subprocess.TimeoutExpired(command, 0)
        with (folder / "worker.log").open("wb") as log:
            # Each scenario has independent simulator state and output files.
            # Kill descendants too when a simulator stalls.
            with subprocess.Popen(
                command,
                cwd=folder,
                env=env,
                start_new_session=os.name != "nt",
                stdout=log,
                stderr=subprocess.STDOUT,
            ) as process:
                _await_worker(process, timeout, command)
        return json.loads((folder / "worker.json").read_text(encoding="utf-8"))

    def _scenario(self, device, point, folder, modeled_soc):
        if self.install[1] == PROJECTION_DONOR_VERSION:
            pipes = {"MTE2", "Vector", "MTE3"}
            flag = point.op == "Sync" and point.path in {f"{a}->{b}" for a, b in permutations(pipes, 2)}
            tile = point.op in {"Add", "Mul", "Relu", "GM->UB", "UB->GM"} and point == Primitive.tile(
                point.op, "float32", "float32", point.elements, 32
            )
            if not (flag or tile):
                raise ValueError(
                    "msKPP 26.2.0 projection donor covers aligned FP32 Add, Mul, Relu, DMA and IO flag pairs"
                )
        if point.op not in {"Sync", "Rendezvous"}:
            self._check_tile_constraints(device, point)
        response = self._worker(
            "scenario", device.soc, folder, modeled_soc, json.dumps(point.document())
        )
        if "reason" in response:
            raise ValueError(response["reason"])
        output = folder / response["output"]
        if output.parent != folder or not output.name.startswith("MSKPP"):
            raise ValueError("invalid msKPP output path")
        return output, response


def _scenario_digests(root, folder):
    for path in sorted(folder.rglob("*")):
        if not (
            path.is_file()
            and path.name in (*RAW_NAMES, "worker.json", "worker.log", "scenario.json")
        ):
            continue
        yield (str(path.relative_to(root)), file_digest(path))


def _saved_files(root, folder):
    return tuple(_scenario_digests(root, folder))


def _primitive_identity(identity, point):
    result = {
        name: identity[name] for name in ("schema", "csv_schema", "device", "profiler")
    }
    result.update(grid=[point.document()], overheads=[])
    if point.op == "Sync":
        result["sync_schema"] = SYNC_SCHEMA
    if point.op == "Rendezvous":
        result["rendezvous_schema"] = RENDEZVOUS_SCHEMA
    return result


def _copy_record(record, source, target):
    for relative, _ in record.raw_files:
        destination = target / relative
        if not destination.resolve().is_relative_to(target.resolve()):
            raise ValueError("cached artifact path escapes the new profile")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, destination)
    return record


def _acquire_lock(lock, deadline):
    while True:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "profile initialization timed out waiting for the cache lock"
                ) from exc
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))


def _replace_profile_directory(staged, target, previous):
    target.rename(previous)
    try:
        staged.rename(target)
    except OSError:
        previous.rename(target)
        raise


def _publish_primitive(staged, target, temp, refresh):
    if target.exists():
        if not refresh:
            try:
                Profile.load(target / "profile.json")
                return
            except (OSError, ValueError, TypeError, KeyError):
                pass
        previous = Path(temp) / "previous"
        _replace_profile_directory(staged, target, previous)

    else:
        staged.rename(target)


def _checkpoint(cache, identity, record, root, modeled_soc, refresh):
    """Publish successful primitives immediately, so interruption loses no finished work."""
    directory = cache / "primitives"
    directory.mkdir(exist_ok=True)
    fingerprint = digest(identity)
    with TemporaryDirectory(prefix=".primitive-", dir=directory) as temp:
        staged = Path(temp) / fingerprint
        staged.mkdir()
        _copy_record(record, root, staged)
        write_manifest(
            staged / "profile.json", identity, (record,), modeled_soc=modeled_soc
        )
        Profile.load(staged / "profile.json")
        target = directory / fingerprint
        # Different grids may finish the same primitive concurrently. Lock only
        # its publication; simulator work remains independent.
        with (directory / f"{fingerprint}.lock").open("a") as lock:
            _acquire_lock(lock, time.monotonic() + 1)
            _publish_primitive(staged, target, temp, refresh)


def _is_reusable_measurement_set(keys, points, overheads):
    if (
        not keys
        or any((not can_simulate(point) for point in points))
        or len(keys) != len(set(keys))
    ):
        return False
    return not any(
        (
            record.key.op == "Launch"
            or record.ns is None
            or record.raw_files
            or (record.original_us is not None)
            or (record.original_cycles is not None)
            for record in overheads
        )
    )


@dataclass(frozen=True)
class _MeasurementGrid:
    points: tuple
    overheads: tuple
    sync_points: tuple
    unsupported_keys: tuple
    keys: list
    scenario_count: int

    def calibrate(self, cache, measurement, identity, refresh, workers, report):
        records, pending = self._load_cached(
            cache, measurement, identity, refresh, report
        )
        report("calibrating", pending=len(pending), total=self.scenario_count)
        with closing(
            _measure_pending(pending, measurement.measure, workers)
        ) as completed:
            for record in completed:
                records.append(record)
                if record.ns is not None:
                    _checkpoint(
                        cache,
                        _primitive_identity(identity, record.key),
                        record,
                        measurement.staged,
                        measurement.probe.modeled_soc,
                        refresh,
                    )
                report(
                    "primitive_completed",
                    completed=len(records)
                    - len(self.overheads)
                    - len(self.unsupported_keys),
                    total=self.scenario_count,
                    primitive=asdict(record.key),
                    reason=record.reason,
                )
        return records

    def _load_cached(self, cache, measurement, identity, refresh, report):
        records = _initial_records(self.overheads, self.unsupported_keys)
        pending = []
        for point in (*self.points, *self.sync_points):
            primitive_identity = _primitive_identity(identity, point)
            saved = cache / "primitives" / digest(primitive_identity) / "profile.json"
            if not refresh:
                record = _reusable_primitive(
                    saved, point, measurement.probe.modeled_soc, measurement.staged
                )
                if record is not None:
                    records.append(record)
                    report(
                        "primitive_reused",
                        completed=len(records)
                        - len(self.overheads)
                        - len(self.unsupported_keys),
                        total=self.scenario_count,
                        primitive=asdict(point),
                    )
                    continue
            pending.append(point)
        return records, pending


def _measurement_grid(
    requested_sync, mskpp_sync, max_scenarios, points, overheads, unsupported_keys
):
    points = tuple(sorted(set(points)))
    overheads = tuple(sorted(overheads, key=lambda entry: entry.key))
    calibrated = {record.key for record in overheads}
    points = tuple(point for point in points if point not in calibrated)
    sync_paths = (
        VECTOR_SYNC if requested_sync is None else SIMULATED_SYNC & set(requested_sync)
    )
    sync_points = (
        tuple(
            Primitive("Sync", path=path)
            for path in sorted(sync_paths)
            if Primitive("Sync", path=path) not in calibrated
        )
        if mskpp_sync
        else ()
    )
    unsupported_keys = tuple(sorted(set(unsupported_keys) - calibrated))
    keys = [
        *points,
        *sync_points,
        *unsupported_keys,
        *(record.key for record in overheads),
    ]
    if not _is_reusable_measurement_set(keys, points, overheads):
        raise ValueError(
            "expected a nonempty profile with unique costs and verified simulator actions"
        )
    scenario_count = len(points) + len(sync_points)
    if (
        type(max_scenarios) is not int
        or not 0 < max_scenarios
        or scenario_count > max_scenarios
    ):
        raise ValueError(
            f"{scenario_count} simulator scenarios exceed the configured budget {max_scenarios}"
        )
    return _MeasurementGrid(
        points, overheads, sync_points, unsupported_keys, keys, scenario_count
    )


def _profile_identity(device, backend, measurement_grid, resource_rates, mskpp_sync):
    identity = {
        "schema": SCHEMA,
        "csv_schema": CSV_SCHEMA,
        "device": asdict(device),
        "profiler": backend.identity,
        "grid": [key.document() for key in sorted(measurement_grid.keys)],
        "overheads": [record.document() for record in measurement_grid.overheads],
    }
    if resource_rates:
        rates = Profile(device, (), resource_rates=resource_rates).resource_rates
        identity["resource_rates"] = [asdict(rates[key]) for key in sorted(rates)]
    if mskpp_sync:
        identity["sync_schema"] = SYNC_SCHEMA
    if any(point.op == "Rendezvous" for point in measurement_grid.points):
        identity["rendezvous_schema"] = RENDEZVOUS_SCHEMA
    if measurement_grid.unsupported_keys:
        identity["uncovered_grid"] = [
            key.document() for key in measurement_grid.unsupported_keys
        ]
    return identity


def _publish_profile(
    records, staged, identity, probe, target, root, cache, fingerprint
):
    records.sort(key=lambda record: record.key)
    write_manifest(
        staged / "profile.json",
        identity,
        records,
        modeled_soc=probe.modeled_soc,
    )
    Profile.load(staged / "profile.json")

    # Keep any prior cache on disk for diagnosis. Publication
    # of the new validated directory is one rename on the cache FS.
    if target.exists() or target.is_symlink():
        _replace_profile_directory(staged, target, root / "previous")
        (root / "previous").rename(cache / f"{fingerprint}.previous-{uuid4().hex}")
    else:
        staged.rename(target)


SCENARIO_ERRORS = (
    ValueError,
    OSError,
    TypeError,
    KeyError,
    csv.Error,
    subprocess.SubprocessError,
)


def _reusable_profile(manifest, points):
    try:
        existing = Profile.load(manifest)
        return all(existing.records[key].ns is not None for key in points)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def _reusable_primitive(saved, point, modeled_soc, staged):
    try:
        profile = Profile.load(saved)
        record = profile.records[point]
        if record.ns is not None and profile.modeled_soc == modeled_soc:
            return _copy_record(record, saved.parent, staged)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return None


def _probe_scenarios(staged, backend, device, has_scenarios):
    probe_dir = staged / "probe"
    probe_dir.mkdir()
    try:
        probe = backend.probe(device, probe_dir) if has_scenarios else Probe()
    except SCENARIO_ERRORS as exc:
        probe = Probe(reason=f"msKPP probe failed: {exc}")
    probe_files = _saved_files(staged, probe_dir)
    source = f"{backend.identity['backend']} {backend.identity['version']} / target {device.soc} / {CSV_SCHEMA}"
    if probe.modeled_soc:
        source += f" / simulator {probe.modeled_soc}"
    return probe, probe_files, source


def _scenario_source(source, point):
    point_source = source
    if point.op == "Sync":
        point_source += f" / {SYNC_SCHEMA} scheduler estimate"
    elif point.op == "Rendezvous":
        point_source += (
            f" / {RENDEZVOUS_SCHEMA} scheduler estimate, not hardware SyncAll"
        )
    elif point.op in PAYLOAD_TRANSFERS:
        point_source += " / logical Tensor.load payload only"
    return point_source


@dataclass(frozen=True)
class ScenarioMeasurement:
    device: Device
    backend: object
    probe: Probe
    probe_files: tuple
    source: str
    staged: Path
    deadline: float

    def measure(self, point):
        point_source = _scenario_source(self.source, point)
        if self.probe.reason:
            return Record(
                point, None, point_source, self.probe.reason, self.probe_files
            )
        if time.monotonic() >= self.deadline:
            return Record(
                point,
                None,
                point_source,
                "profile initialization time budget exhausted",
            )
        folder = self.staged / "raw" / digest(point.document())
        folder.mkdir(parents=True)
        (folder / "scenario.json").write_text(
            json.dumps(point.document(), indent=2), encoding="utf-8"
        )
        us, cycles, reason = None, None, None
        try:
            if point.op == "Sync":
                us, cycles = self.backend.sync_pair(
                    self.device, point, folder, self.probe.modeled_soc
                )
            elif point.op == "Rendezvous":
                us, cycles = self.backend.rendezvous(
                    self.device, point, folder, self.probe.modeled_soc
                )
            else:
                output = self.backend.run(
                    self.device, point, folder, self.probe.modeled_soc
                )
                us, cycles = read_isolated(output, point)
        except SCENARIO_ERRORS as exc:
            reason = f"scenario unavailable: {exc}"
        return Record(
            point,
            us * 1000 if us is not None else None,
            point_source,
            reason,
            _saved_files(self.staged, folder),
            us,
            cycles,
            self.probe.modeled_soc,
        )


def _initial_records(overheads, unsupported_keys):
    records = list(overheads)
    records.extend(
        Record(
            point,
            None,
            "profile preparation / coverage",
            "no enabled msKPP Sync adapter or imported calibration"
            if point.op == "Sync"
            else "no verified msKPP adapter or imported exact calibration",
        )
        for point in unsupported_keys
    )
    return records


def _measure_pending(pending, measure, workers):
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(measure, point) for point in pending]
        try:
            for future in as_completed(futures):
                yield future.result()
        finally:
            for future in futures:
                future.cancel()


def _initialization_context(workers, timeout_s, progress, backend):
    if type(workers) is not int or workers < 1:
        raise ValueError("workers must be a positive integer")
    if type(timeout_s) not in (int, float) or not 0 < timeout_s < float("inf"):
        raise ValueError("initialization timeout must be positive and finite")
    started = time.monotonic()
    deadline = started + timeout_s
    if isinstance(backend, MskppBackend):
        backend = copy(backend)
        backend.deadline = deadline

    def report(event, **details):
        if progress:
            progress(
                {
                    "event": event,
                    "elapsed_s": round(time.monotonic() - started, 3),
                    **details,
                }
            )

    return backend, deadline, report


def _prepare_scenario_measurement(staged, backend, device, measurement_grid, deadline):
    probe, probe_files, source = _probe_scenarios(
        staged,
        backend,
        device,
        bool(measurement_grid.points or measurement_grid.sync_points),
    )
    measurement = ScenarioMeasurement(
        device, backend, probe, probe_files, source, staged, deadline
    )
    return probe, measurement


def initialize(
    cache: Path,
    device: Device,
    points,
    backend,
    overheads=(),
    *,
    refresh=False,
    mskpp_sync=False,
    requested_sync=None,
    unsupported_keys=(),
    max_scenarios=512,
    workers=4,
    timeout_s=300,
    progress=None,
    resource_rates=(),
) -> tuple[Path, bool]:
    backend, deadline, report = _initialization_context(
        workers, timeout_s, progress, backend
    )

    measurement_grid = _measurement_grid(
        requested_sync, mskpp_sync, max_scenarios, points, overheads, unsupported_keys
    )
    identity = _profile_identity(
        device, backend, measurement_grid, resource_rates, mskpp_sync
    )
    fingerprint = digest(identity)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / fingerprint
    manifest = target / "profile.json"
    with (cache / f"{fingerprint}.lock").open("a") as lock:
        # Closing the lock file releases the lock on either platform.
        report(
            "waiting_for_lock",
            scenarios=measurement_grid.scenario_count,
            workers=workers,
        )
        _acquire_lock(lock, deadline)
        if not refresh and _reusable_profile(
            manifest, (*measurement_grid.points, *measurement_grid.sync_points)
        ):
            report("profile_reused", profile=str(manifest))
            return manifest, True

        with TemporaryDirectory(prefix=".profile-", dir=cache) as temp:
            root = Path(temp).resolve()
            staged = root / fingerprint
            staged.mkdir()
            probe, measurement = _prepare_scenario_measurement(
                staged, backend, device, measurement_grid, deadline
            )
            records = measurement_grid.calibrate(
                cache, measurement, identity, refresh, workers, report
            )
            _publish_profile(
                records, staged, identity, probe, target, root, cache, fingerprint
            )
    report(
        "completed",
        profile=str(manifest),
        covered=sum(record.ns is not None for record in records),
        total=len(records),
    )
    return manifest, False


def load_calibration(path, soc):
    if path is None:
        return (), ()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["soc"] != soc or data["unit"] != "ns":
        raise ValueError(
            "calibrated overheads must identify the detected SoC and use ns"
        )
    return tuple(
        Record(
            Primitive(
                **{
                    k: v
                    for k, v in entry.items()
                    if k not in {"ns", "source", "issue_interval_ns"}
                }
            ),
            entry["ns"],
            entry["source"],
            issue_interval_ns=entry.get("issue_interval_ns"),
        )
        for entry in data["records"]
    ), tuple(ResourceRate(**rate) for rate in data.get("resource_rates", ()))


def load_overheads(path, soc):
    return load_calibration(path, soc)[0]


def write_progress(event):
    write_json_line(event, sys.stderr)
    sys.stderr.flush()


def _report_primitives(report):
    values = set()
    for variant in report.variants:
        for case in variant.cases:
            for use in case.costs:
                values.add(use.primitive)
    return values


def _missing_sync_paths(requested_sync, profile):
    items = []
    for path in sorted(requested_sync if requested_sync is not None else VECTOR_SYNC):
        if profile.lookup(Primitive("Sync", path=path)).ns is not None:
            continue
        items.append({"op": "Sync", "path": path})
    return items


def _unsupported_primitives(points, args):
    values = set()
    for key in points:
        if bool(can_simulate(key)) or bool(
            args.mskpp_sync and key.op == "Sync" and (key.path in SIMULATED_SYNC)
        ):
            continue
        values.add(key)
    return values


def _rejected_cases(report):
    items = []
    for variant in report.variants:
        for case in variant.cases:
            if case.status not in {"rejected", "unsupported"}:
                continue
            items.append(
                {
                    "variant": variant.name,
                    "case": case.name,
                    "status": case.status,
                    "reasons": case.reasons,
                }
            )
    return items


def _add_device_arguments(parser):
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--soc", help="exact target SoC from CANN, bypasses npu-smi")
    parser.add_argument("--npu", type=int, default=0, help="npu-smi card ID")
    parser.add_argument("--chip", type=int, default=0)
    parser.add_argument("--cann", type=Path, default=Path("/usr/local/Ascend/cann"))
    parser.add_argument(
        "--platform-config",
        type=Path,
        help="directory containing exact SoC .ini profiles",
    )
    parser.add_argument(
        "--mskpp-site",
        type=Path,
        help="site-packages directory containing mindstudio-kpp",
    )


def _add_handoff_arguments(parser):
    handoff = parser.add_mutually_exclusive_group()
    handoff.add_argument(
        "--plan",
        type=Path,
        help="prepare the exact primitive keys used by a JSON execution plan",
    )
    handoff.add_argument(
        "--contracts", type=Path, help="prepare the keys of a CRC idea-contract batch"
    )
    parser.add_argument(
        "--campaign", type=Path, help="sealed CRC campaign required by --contracts"
    )
    parser.add_argument(
        "--cases",
        type=Path,
        help="override path to the sealed cases.csv for --contracts",
    )


def _add_calibration_arguments(parser):
    parser.add_argument("--sizes", type=int, nargs="+", default=DEFAULT_SIZES)
    parser.add_argument(
        "--dtypes",
        nargs="+",
        choices=sorted(DTYPE_BYTES),
        default=("float16", "float32"),
    )
    parser.add_argument(
        "--ops", nargs="+", choices=GRID_ACTIONS, default=DEFAULT_ACTIONS
    )
    parser.add_argument("--alignments", type=int, nargs="+")
    parser.add_argument(
        "--max-scenarios",
        type=int,
        default=512,
        help="budget for isolated tile scenarios",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="maximum concurrent isolated simulator processes",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=300,
        help="overall initialization time budget in seconds",
    )


def _add_scenario_arguments(parser):
    parser.add_argument(
        "--scenario-timeout",
        type=float,
        default=30,
        help="time budget per simulator process in seconds",
    )
    parser.add_argument(
        "--mskpp-sync",
        action="store_true",
        help="include simulator-only SetFlag/WaitFlag pair costs",
    )
    parser.add_argument(
        "--calibration",
        "--overheads",
        dest="overheads",
        type=Path,
        help="optional calibrated device primitive records in ns",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="retry the same grid after repairing runtime dependencies",
    )
    parser.add_argument(
        "--device-only",
        action="store_true",
        help="write a device-metadata-only profile (no msKPP simulation) for targets the model does not support",
    )


def _read_requested_device(args):
    if args.npu < 0 or args.chip < 0:
        raise ValueError("NPU and chip IDs must be nonnegative")
    if any(n <= 0 for n in (*args.sizes, *(args.alignments or ()))):
        raise ValueError("grid sizes and alignments must be positive")
    soc = args.soc if args.soc is not None else detect_soc(args.npu, args.chip)
    if not re.fullmatch(r"Ascend[A-Za-z0-9_-]+", soc):
        raise ValueError("expected an exact CANN SoC identifier")
    config_dir = (
        args.platform_config or args.cann / "aarch64-linux/data/platform_config"
    )
    device = read_device(soc, config_dir)
    return soc, config_dir, device


def _write_device_profile(device, args, soc):
    identity = {
        "schema": SCHEMA,
        "csv_schema": CSV_SCHEMA,
        "device": asdict(device),
        "profiler": {"backend": "device-only", "version": "0"},
        "grid": [],
        "overheads": [],
    }
    target = args.cache / digest(identity)
    target.mkdir(parents=True, exist_ok=True)
    manifest = target / "profile.json"
    write_manifest(manifest, identity, ())
    Profile.load(manifest)
    write_json_line(
        {
            "profile": str(manifest),
            "soc": soc,
            "soc_family": device.soc_family,
            "modeled_soc": None,
            "covered": 0,
            "total": 0,
            "coverage_gaps": [],
            "device_only": True,
        },
        sys.stdout,
    )


def _plan_calibration_points(args, device, overheads):
    from cost_model.evaluate import CostModel

    if args.contracts:
        from cost_model.contracts import parse_contracts, read_campaign

        if args.campaign is None:
            raise ValueError("--contracts requires --campaign")
        campaign = read_campaign(args.campaign, args.cases)
        batch = parse_contracts(
            json.loads(args.contracts.read_text(encoding="utf-8")), campaign
        )
        plans = (batch.reference, *batch.ideas)
        device_id = batch.identity["soc"]
        if campaign.projection_310p3_platform is not None:
            from cost_model.projection import SOURCE

            if device.soc != SOURCE:
                raise ValueError(f"projected campaign calibration requires --soc {SOURCE}")
            device_id = SOURCE
    else:
        from cost_model.cli import read_handoff

        plans = read_handoff(args.plan)
        device_id = None
    report = CostModel(Profile(device, overheads)).evaluate_plans(
        plans, device_id=device_id
    )
    requested = _report_primitives(report)
    skipped_cases = _rejected_cases(report)
    if not requested and skipped_cases:
        first = skipped_cases[0]
        raise ValueError(
            f"no calibratable cases. {first['variant']}/{first['case']}: "
            f"{' / '.join(first['reasons'])}"
        )
    calibrated = {entry.key for entry in overheads}
    points = requested - calibrated
    requested_sync = {key.path for key in points if key.op == "Sync"}
    unsupported_keys = _unsupported_primitives(points, args)
    points = {key for key in points if can_simulate(key)}
    return points, requested_sync, unsupported_keys, skipped_cases


def _requested_grid(args, device, overheads):
    if args.plan or args.contracts:
        return _plan_calibration_points(args, device, overheads)
    alignments = args.alignments or sorted(
        {device.ub_alignment_bytes, device.dma_alignment_bytes}
    )
    points = grid(set(args.sizes), sorted(set(args.dtypes)), set(alignments), args.ops)
    return points, None, set(), []


def _calibration_coverage(profile):
    return {
        "covered": sum(record.ns is not None for record in profile.records.values()),
        "total": len(profile.records),
        "coverage_gaps": sorted(
            {record.reason for record in profile.records.values() if record.reason}
        ),
    }


def _calibration_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    _add_device_arguments(parser)
    _add_handoff_arguments(parser)
    _add_calibration_arguments(parser)
    _add_scenario_arguments(parser)
    return parser


def _initialize_requested_grid(args, soc, device, backend):
    overheads, rates = load_calibration(args.overheads, soc)
    points, requested_sync, unsupported_keys, skipped_cases = _requested_grid(
        args, device, overheads
    )
    manifest, reused = initialize(
        args.cache,
        device,
        points,
        backend,
        overheads,
        resource_rates=rates,
        refresh=args.refresh,
        mskpp_sync=args.mskpp_sync,
        requested_sync=requested_sync,
        unsupported_keys=unsupported_keys,
        max_scenarios=args.max_scenarios,
        workers=args.workers,
        timeout_s=args.timeout,
        progress=write_progress,
    )
    return manifest, reused, requested_sync, unsupported_keys, skipped_cases


def main():
    parser = _calibration_parser()
    args = parser.parse_args()
    try:
        soc, config_dir, device = _read_requested_device(args)
        if args.device_only:
            _write_device_profile(device, args, soc)
            return
        site = args.mskpp_site or args.cann / "python/site-packages"
        backend = MskppBackend(
            site, config_dir, scenario_timeout_s=args.scenario_timeout
        )
        manifest, reused, requested_sync, unsupported_keys, skipped_cases = (
            _initialize_requested_grid(args, soc, device, backend)
        )
        profile = Profile.load(manifest)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        csv.Error,
        subprocess.SubprocessError,
    ) as exc:
        parser.exit(2, f"profile initialization failed: {exc}\n")
    write_json_line(
        {
            "profile": str(manifest),
            "soc": soc,
            "soc_family": device.soc_family,
            "modeled_soc": profile.modeled_soc,
            "mskpp": backend.identity,
            "reused": reused,
            **_calibration_coverage(profile),
            "plan_keys_without_source": [
                asdict(key) for key in sorted(unsupported_keys)
            ],
            "rejected_or_unsupported_cases": skipped_cases,
            "absent_overheads": _missing_sync_paths(requested_sync, profile),
        },
        sys.stdout,
        indent=2,
    )


if __name__ == "__main__":
    main()
