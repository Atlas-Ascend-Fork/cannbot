# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Run a foreground device phase for a board-assigned teacher/student session."""

import argparse
import fcntl
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from control import lock, start_ticks, utc, write
from evidence import device_assignment
from loop_decision import deadline_for
from owned_process import supervise
from rollouts import current_attempt_ids, held

TIMEOUT_LOG = logging.getLogger("pangu-rsi.device.timeout")


def configure_logging():
    """Route the timeout diagnostic to stderr and keep the result stream on stdout."""
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    TIMEOUT_LOG.setLevel(logging.INFO)
    TIMEOUT_LOG.propagate = False
    if not TIMEOUT_LOG.handlers:
        TIMEOUT_LOG.addHandler(logging.StreamHandler(stream=sys.stderr))


def available(output, board, allowed_groups):
    """Recognize a healthy board with only processes from our active diagnostic slots."""
    if not re.search(rf"^\|\s*{board}\s*\|\s*[^|]+\|\s*OK\s*\|", output, re.MULTILINE):
        return False
    _, header, processes = output.partition("Process id ")
    if not header or not processes.strip():
        return False
    idle = re.search(rf"No running processes found in NPU\s+{board}\b", processes)
    found = False
    rows = processes.splitlines()
    container_pid = "Process id in container" in rows[0]
    for line in rows:
        fields = [field.strip() for field in line.strip().strip("|").split("|")]
        if fields[0] != str(board):
            continue
        found = True
        # npu-smi on Ascend 950 identifies host PIDs and, in a container, local PIDs.
        column = 4 if container_pid else 1
        if len(fields) <= column:
            return False
        local = fields[column]
        if not local.isdecimal():
            return False
        try:
            if os.getpgid(int(local)) not in allowed_groups:
                return False
        except ProcessLookupError:
            return False
    return found or bool(idle)


def remaining(root, attempt=None):
    ledger = json.loads((root / "loop-ledger.json").read_text())
    stop = deadline_for(ledger)
    if ledger.get("closed") or ledger.get("status") == "paused":
        raise TimeoutError("session closed or paused")
    if attempt is not None and (
        attempt not in current_attempt_ids(ledger) or held(ledger, attempt)
    ):
        raise TimeoutError("student evaluation held or retired")
    seconds = (stop - utc()).total_seconds()
    if seconds <= 0:
        raise TimeoutError("session deadline reached")
    return seconds


def acquire(file, mode, root, attempt=None):
    while True:
        seconds = remaining(root, attempt)
        try:
            fcntl.flock(file, mode | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            time.sleep(min(0.15, seconds))


def _claim_handle(directory, board, index, groups):
    handle = (directory / f"device-{board}.diagnostic-{index}").open("a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.seek(0)
        record = json.load(handle)
        if (
            record["start_ticks"]
            and start_ticks(record["pid"]) == record["start_ticks"]
        ):
            groups.add(record["pid"])
        handle.close()
        return None
    return handle


def claim_slot(stack, directory, board, groups, root, attempt):
    """Hold one diagnostic slot while collecting the live owners of the other."""
    while True:
        seconds = remaining(root, attempt)
        slot = None
        groups.clear()
        for i in range(2):
            handle = _claim_handle(directory, board, i, groups)
            if handle is None:
                continue
            if slot is None:
                slot = handle
            else:
                handle.close()
        if slot is not None:
            stack.enter_context(slot)
            return slot
        time.sleep(min(0.15, seconds))


def _npu_smi_path():
    path = shutil.which("npu-smi")
    if path is None:
        raise RuntimeError("npu-smi not found on PATH")
    return path


def wait_until_available(root, attempt, board, groups):
    """Sample npu-smi until only our active diagnostic processes remain."""
    while True:
        seconds = remaining(root, attempt)
        sample = subprocess.run(
            [_npu_smi_path(), "info"],
            capture_output=True,
            check=False,
            text=True,
            timeout=min(15, seconds),
        )
        if sample.returncode:
            raise RuntimeError("npu-smi info failed: " + sample.stderr.strip())
        if available(sample.stdout, board, groups):
            return
        time.sleep(min(0.25, seconds))


def record_lease(root, phase, board, attempt, shared, slot, pid, queued_at):
    """Publish the lease marker and, for shared phases, the diagnostic slot record."""
    with lock(root / ".controller.lock"):
        seconds = remaining(root, attempt)
        record = {
            "phase": phase,
            "supervised": True,
            "board": board,
            "root": str(root),
            "pid": pid,
            "start_ticks": start_ticks(pid),
            "started_ns": time.time_ns(),
            "device_wait_seconds": time.monotonic() - queued_at,
        }
        if attempt is not None:
            record["attempt"] = attempt
        marker = root / f".device-{uuid4().hex}.json"
        write(marker, json.dumps(record))
        if shared:
            slot.seek(0)
            slot.truncate()
            json.dump(record, slot)
            slot.flush()
    return marker, seconds


def lease_environment(board, marker):
    """Expose the leased board and marker path to the supervised command."""
    return dict(
        os.environ,
        ASCEND_RT_VISIBLE_DEVICES=str(board),
        ASCEND_DEVICE_ID="0",
        FORGE_PHYSICAL_DEVICE=str(board),
        RSI_DEVICE_LEASE=str(marker),
    )


def run(root, phase, command, *, attempt=None):
    if not command:
        raise ValueError("missing foreground device command")
    device = json.loads((root / "loop-ledger.json").read_text())["device"]
    board, directory = device_assignment(device)
    directory.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    parent_pid = os.getppid()
    queued_at = time.monotonic()
    if os.getpgrp() != pid:
        os.setpgid(0, 0)
    # A waiting performance request holds the admission gate while existing readers drain.
    with ExitStack() as stack:
        gate = stack.enter_context((directory / f"device-{board}.admission").open("a"))
        acquire(gate, fcntl.LOCK_EX, root, attempt)
        main = stack.enter_context((directory / f"device-{board}.lock").open("a"))
        shared = phase != "performance" and not (attempt and phase == "correctness")
        acquire(main, fcntl.LOCK_SH if shared else fcntl.LOCK_EX, root, attempt)
        groups = set()
        slot = None
        if shared:
            slot = claim_slot(stack, directory, board, groups, root, attempt)
        wait_until_available(root, attempt, board, groups)
        marker, seconds = record_lease(
            root, phase, board, attempt, shared, slot, pid, queued_at
        )
        gate.close()
        return supervise(command, seconds, parent_pid, lease_environment(board, marker))


if __name__ == "__main__":
    configure_logging()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("phase", choices=["debug", "correctness", "performance"])
    p.add_argument("command", nargs="+")
    a = p.parse_args()
    try:
        sys.exit(
            run(
                a.root.resolve(),
                a.phase,
                a.command,
                attempt=os.environ.get("RSI_EVALUATION_ATTEMPT"),
            )
        )
    except TimeoutError as e:
        TIMEOUT_LOG.error("%s", e)
        sys.exit(124)
