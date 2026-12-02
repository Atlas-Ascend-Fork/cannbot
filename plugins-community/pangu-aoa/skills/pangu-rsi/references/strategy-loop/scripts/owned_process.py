# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Keep a Linux workload's leases until all of its descendants have exited."""

import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

LIBC = ctypes.CDLL(None, use_errno=True)
PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36


def prctl(option, value):
    if LIBC.prctl(option, value, 0, 0, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def start_ticks(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return fields[19] if fields[0] != "Z" else None
    except FileNotFoundError:
        return None


def device_supervisors(root, attempt):
    """Find live device owners for this evaluation, using PID and start time."""
    owners = set()
    for marker in Path(root).glob(".device-*.json"):
        receipt = json.loads(marker.read_text())
        if receipt.get("attempt") != attempt or not receipt.get("supervised"):
            continue
        pid = receipt["pid"]
        ticks = receipt.get("start_ticks")
        if ticks and start_ticks(pid) == ticks:
            owners.add(pid)
    return owners


def _signal_child(pid, owners, signaled):
    if pid in signaled:
        return
    try:
        # A nested device supervisor drains its own descendants before
        # releasing the board lease. Let that cleanup finish.
        os.kill(pid, signal.SIGTERM if pid in owners else signal.SIGKILL)
        if pid in owners:
            signaled.add(pid)
    except ProcessLookupError:
        pass


def clean_children(lease_scope=None):
    """Adoption also catches descendants that left the original process group."""
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    signaled = set()
    while True:
        owners = device_supervisors(*lease_scope) if lease_scope else set()
        signaled.intersection_update(owners)
        for pid in map(int, children.read_text().split()):
            _signal_child(pid, owners, signaled)
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        time.sleep(0.02)


class _StopFlag:
    def __init__(self):
        self.stop = False

    def request(self, *_):
        self.stop = True


def _wait_process(process, flag, deadline):
    while not flag.stop and time.monotonic() < deadline:
        code = process.poll()
        if code is not None:
            return code if code >= 0 else 128 - code
        time.sleep(0.05)
    return 143 if flag.stop else 124


def supervise(command, seconds, parent_pid, env=None, *, lease_scope=None):
    flag = _StopFlag()
    signals = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    handlers = {sig: signal.signal(sig, flag.request) for sig in signals}
    try:
        prctl(PR_SET_CHILD_SUBREAPER, 1)
        prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
        if flag.stop or os.getppid() != parent_pid:
            return 143
        deadline = time.monotonic() + seconds
        process = subprocess.Popen(command, env=env, close_fds=True)
        try:
            return _wait_process(process, flag, deadline)
        finally:
            clean_children(lease_scope)
    finally:
        prctl(PR_SET_PDEATHSIG, 0)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    root = os.getenv("RSI_EVALUATION_ROOT")
    attempt = os.getenv("RSI_EVALUATION_ATTEMPT")
    scope = (root, attempt) if root and attempt else None
    sys.exit(
        supervise(sys.argv[3:], float(sys.argv[1]), int(sys.argv[2]), lease_scope=scope)
    )
