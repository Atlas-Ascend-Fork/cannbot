# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Advisory lock for a physical NPU. No persistent device configuration."""

import fcntl
import json
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
import stat
from pathlib import Path
from report_common import timed


_reserved = ContextVar("ops_perf_reservation", default=None)


_probes = ContextVar("lease_probes", default=None)


@contextmanager
def probe_session():
    """Share read-only probes for one operation, never across processes or leases."""
    token = _probes.set((os.getpid(), {}))
    try:
        yield
    finally:
        _probes.reset(token)


def probes():
    current = _probes.get()
    return current[1] if current and current[0] == os.getpid() else None


def observe(device):
    result = {"device": device, "time": time.time()}
    smi = shutil.which("npu-smi")
    if not smi:
        return result
    for query in ("proc-mem", "usages"):
        try:
            s = subprocess.check_output(
                [smi, "info", "-t", query, "-i", str(device)],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if not re.search(rf"NPU ID\s*:\s*{device}\b", s):
            continue  # No reliable ID mapping on this version
        if query == "proc-mem":
            result["pids"] = sorted(map(int, re.findall(r"Process id:\s*(\d+)", s)))
            if not result["pids"]:
                break
        else:
            rates = re.findall(
                r"(?:Aicore Usage Rate|Aicube Usage Rate|Aivector Usage Rate|NPU Utilization|"
                r"HBM Bandwidth Usage Rate)\(%\)\s*:\s*(\d+)",
                s,
            )
            if rates:
                result["active_percent"] = max(map(int, rates))
    return result


def _acquire(fd, device, timeout):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        helper = shutil.which("flock") if timeout > 0 else None
        if helper:
            # A polling waiter can miss every handoff to other queued users.
            # flock(1) waits on the same open file description. The parent
            # retains the lock when the helper exits, without reopening a path.
            with timed("device_wait_seconds"):
                status = subprocess.run(
                    [helper, "-w", f"{timeout:.6f}", str(fd)], pass_fds=(fd,)
                ).returncode
            if status == 0:
                # Also fail closed if an incompatible helper returned success.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            if status != 1:
                raise OSError(
                    f"device {device} flock failed with exit {status}"
                ) from exc
        raise BlockingIOError(f"device {device} busy, resume on release") from exc


@contextmanager
def _lease_probe(device, stream, start):
    try:
        with probe_session():
            yield
    finally:
        end = observe(device)
        review = bool(
            end.get("active_percent")
            or set(end.get("pids", [])) - set(start.get("pids", []))
        )
        stream.write(json.dumps({"after": end, "review": review}) + "\n")


@contextmanager
def _lease_locked(device, log, timeout, fd):
    with os.fdopen(fd, "rb") as lock:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("device lock must be a regular file")
        _acquire(fd, device, timeout)
        with Path(log).open("a") as stream:
            with timed("device_wait_seconds"):
                start = observe(device)
            stream.write(json.dumps({"before": start}) + "\n")
            stream.flush()
            if start.get("active_percent", 0):
                raise BlockingIOError(f"device {device} active, defer timing")
            with _lease_probe(device, stream, start):
                yield


@contextmanager
def lease(device, log, timeout=0):
    """Acquire after binding, release after the batch, including on failure."""
    if type(device) is not int or device < 0:
        raise ValueError("expected physical device ID")
    if _reserved.get() == (os.getpid(), device):
        yield
        return
    path = Path(f"/tmp/ops-perf-device-{device}.lock")
    fd = os.open(path, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o644)
    with _lease_locked(device, log, timeout, fd):
        yield


def _try_device(device, devices, stack, log, deadline):
    remaining = deadline - time.monotonic() if len(devices) == 1 else 0
    try:
        stack.enter_context(lease(device, log, remaining))
    except BlockingIOError:
        if len(devices) == 1 and time.monotonic() >= deadline:
            raise
        return False
    return True


def _scan_devices(devices, stack, log, deadline):
    for device in devices:
        if _try_device(device, devices, stack, log, deadline):
            return device
    return None


@contextmanager
def _wait_for_device(devices, log, timeout):
    """Queue for one device, or try the whole pool before waiting to retry."""
    deadline = time.monotonic() + timeout
    with ExitStack() as stack:
        while devices:
            device = _scan_devices(devices, stack, log, deadline)
            if device is not None:
                yield device
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # Multiple devices, no flock helper, or activity outside the lock.
            with timed("device_wait_seconds"):
                time.sleep(min(0.25, remaining))
    raise BlockingIOError("all authorized devices busy")


@contextmanager
def wait_for_lease(device, log, timeout):
    """Wait only for acquisition. Errors from a running job must propagate once."""
    with _wait_for_device([device], log, timeout):
        yield


@contextmanager
def reserve(devices, log, *, timeout=0):
    """Bind to an authorized physical ID. Default to one non-blocking attempt."""
    with _wait_for_device(tuple(dict.fromkeys(devices)), log, timeout) as device:
        token = _reserved.set((os.getpid(), device))
        try:
            yield device
        finally:
            _reserved.reset(token)
