# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Audited process groups with a durable, fail-closed recovery marker."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid


class DirtyEnvironment(RuntimeError):
    pass


class CommandFailed(RuntimeError):
    def __init__(self, stage, exit_code, logdir):
        self.logdir = logdir
        self.exit_code = exit_code
        super().__init__(f"{stage} exited {exit_code}; logs: {logdir}")


class CommandTimedOut(TimeoutError):
    def __init__(self, stage, logdir, *, startup=False, idle=False):
        self.logdir = logdir
        self.startup = startup
        reason = "timed out waiting for output" if idle else "timed out"
        super().__init__(f"{stage} {reason}; logs: {logdir}")


def _boot_id():
    return Path("/proc/sys/kernel/random/boot_id").read_text().strip()


def _identity(pid):
    data = Path(f"/proc/{pid}/stat").read_text()
    fields = data[data.rfind(")") + 2:].split()
    return int(fields[19])  # field 22, starttime


def _group_members(pgid):
    members = []
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            data = stat.read_text()
            fields = data[data.rfind(")") + 2:].split()
            if int(fields[2]) == pgid and fields[0] != "Z":
                members.append(int(stat.parent.name))
        except (OSError, ValueError, IndexError):
            continue
    return members


def _is_candidate_child(pid, args, candidate_id):
    if not (pid != os.getpid() and any((b"kernel_eval.cli" in arg for arg in args))):
        return False
    return b"eval-child" in args and any((candidate_id.encode() in arg for arg in args))


def _escaped_evaluation_children(candidate_id):
    """Find benchmark eval children that moved outside the launcher's process group."""
    if not candidate_id:
        return []
    children = []
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = cmdline.read_bytes().split(b"\0")
            pid = int(cmdline.parent.name)
            if not _is_candidate_child(pid, args, candidate_id):
                continue
            state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
            if state != "Z":
                children.append(pid)
        except (OSError, ValueError, IndexError):
            continue
    return children


def stop_group(pgid, timeout=5):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not _group_members(pgid):
                return
            time.sleep(0.05)
    if _group_members(pgid):
        raise DirtyEnvironment(f"process group {pgid} remains active")


def _communicate(
    proc, prompt, logdir, timeout, startup_timeout, progress, idle_timeout
):
    start = last_activity = time.monotonic()
    deadline = start + timeout
    stdout = logdir / "stdout.log"
    size = 0
    while True:
        if proc.poll() is not None:
            proc.communicate()
            return None
        now = time.monotonic()
        if now >= deadline:
            return "deadline"
        if startup_timeout is not None and now >= start + startup_timeout:
            if not progress(logdir):
                return "startup"
            startup_timeout = None
        wait = deadline - now
        if idle_timeout is not None:
            current_size = stdout.stat().st_size
            if current_size != size:
                size = current_size
                last_activity = now
            if now >= last_activity + idle_timeout:
                return "idle"
            wait = min(1, wait, last_activity + idle_timeout - now)
        if startup_timeout is not None:
            wait = min(wait, start + startup_timeout - now)
        try:
            proc.communicate(prompt, timeout=wait)
        except subprocess.TimeoutExpired:
            prompt = None
            continue
        return None


def _validate_process_options(command, startup_timeout, startup_progress, idle_timeout):
    if not command or not all(isinstance(x, str) for x in command):
        raise ValueError("command must be an argv list")
    if startup_timeout is not None and (
        startup_timeout <= 0 or not callable(startup_progress)
    ):
        raise ValueError(
            "startup timeout requires a positive duration and progress check"
        )
    if idle_timeout is not None and idle_timeout <= 0:
        raise ValueError("idle timeout must be positive")


def _launch_process(read_fd, command, cwd, env, prompt, out, err):
    proc = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("_launcher.py")),
            str(read_fd),
            *command,
        ],
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE if prompt is not None else subprocess.DEVNULL,
        stdout=out,
        stderr=err,
        start_new_session=True,
        pass_fds=(read_fd,),
    )
    return proc


class ProcessRunner:
    def __init__(self, campaign, candidate_id=None):
        self.campaign = campaign
        self.candidate_id = candidate_id

    def run(
        self,
        stage,
        command,
        cwd,
        timeout,
        *,
        prompt=None,
        startup_timeout=None,
        startup_progress=None,
        idle_timeout=None,
        env=None,
    ):
        _validate_process_options(
            command, startup_timeout, startup_progress, idle_timeout
        )
        logdir, run_id = self._write_command_log(command, cwd, timeout, stage, prompt)
        read_fd, write_fd = os.pipe()
        proc = None
        try:
            with (
                (logdir / "stdout.log").open("wb") as out,
                (logdir / "stderr.log").open("wb") as err,
            ):
                proc = _launch_process(read_fd, command, cwd, env, prompt, out, err)
                os.close(read_fd)
                read_fd = -1
                self._register_group(proc, run_id, stage, logdir)
                os.write(write_fd, b"1")
                os.close(write_fd)
                write_fd = -1
                stdout_prompt = prompt.encode() if prompt is not None else None
                expired = _communicate(
                    proc,
                    stdout_prompt,
                    logdir,
                    timeout,
                    startup_timeout,
                    startup_progress,
                    idle_timeout,
                )
                return self._finish_process(expired, proc, stage, logdir, run_id)
        finally:
            if read_fd >= 0:
                os.close(read_fd)
            if write_fd >= 0:
                os.close(write_fd)
            if proc is not None and proc.poll() is None:
                stop_group(proc.pid)
                proc.wait()

    def _write_command_log(self, command, cwd, timeout, stage, prompt):
        run_id = uuid.uuid4().hex
        logdir = self.campaign.root / "commands" / run_id
        logdir.mkdir(parents=True)
        candidate = next(
            (c for c in self.campaign.candidates() if c["id"] == self.candidate_id),
            None,
        )
        (logdir / "command.json").write_text(
            json.dumps(
                {
                    "argv": command,
                    "cwd": str(cwd),
                    "timeout_s": timeout,
                    "stage": stage,
                    "candidate_id": self.candidate_id,
                    "source_sha256": candidate["sha256"] if candidate else None,
                },
                indent=2,
            )
        )
        if prompt is not None:
            (logdir / "prompt.txt").write_text(prompt)
        return logdir, run_id

    def _register_group(self, proc, run_id, stage, logdir):
        identity = {
            "pid": proc.pid,
            "pgid": proc.pid,
            "starttime": _identity(proc.pid),
            "boot_id": _boot_id(),
            "run_id": run_id,
            "stage": stage,
            "candidate_id": self.candidate_id,
            "logdir": str(logdir),
        }
        self.campaign.register_process(identity)

    def _wait_for_evaluation_children(self):
        deadline = time.monotonic() + 30
        while (
            _escaped_evaluation_children(self.candidate_id)
            and time.monotonic() < deadline
        ):
            time.sleep(0.1)
        remaining = _escaped_evaluation_children(self.candidate_id)
        if remaining:
            raise DirtyEnvironment(f"evaluation children remain active: {remaining}")

    def _finish_process(self, expired, proc, stage, logdir, run_id):
        timed_out = expired is not None
        if timed_out:
            stop_group(proc.pid)
            proc.communicate()
        # An exited group leader can leave children behind.
        stop_group(proc.pid)
        if stage == "evaluation":
            self._wait_for_evaluation_children()
        result = {"exit_code": proc.returncode, "timed_out": timed_out}
        (logdir / "result.json").write_text(json.dumps(result, indent=2))
        self.campaign.clear_process(run_id)
        if timed_out:
            raise CommandTimedOut(
                stage,
                logdir,
                startup=expired == "startup",
                idle=expired == "idle",
            )
        if proc.returncode:
            raise CommandFailed(stage, proc.returncode, logdir)
        return logdir


def recover_process(campaign):
    """Explicit operator action; never run automatically during dequeue."""
    active = campaign.active_process()
    if not active:
        return False
    if active["boot_id"] != _boot_id():
        # A simulator process only captures diagnostics. Its caller installs
        # before starting the marked process, and a later run installs its own
        # pinned source. The explicit caller has inspected escaped children.
        # Build, installation, and evaluation markers remain fail-closed.
        if active["stage"] != "device_identity" and not active["stage"].startswith(
            "simulator_"
        ):
            raise DirtyEnvironment(
                "host boot changed; inspect installation state manually"
            )
        campaign.clear_process(active["run_id"])
        return True
    pid = active["pid"]
    try:
        start = _identity(pid)
    except FileNotFoundError:
        start = None
    if start is not None and start != active["starttime"]:
        raise DirtyEnvironment("PID was reused; inspect the host manually")
    stop_group(active["pgid"])
    if active["stage"] == "evaluation":
        remaining = _escaped_evaluation_children(active.get("candidate_id"))
        if remaining:
            raise DirtyEnvironment(f"evaluation children remain active: {remaining}")
    campaign.clear_process(active["run_id"])
    return True
