# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Private, project-local run storage shared by the CLI and the native observer."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .history import valid_session

STATE = Path(".cannbot/mega-kernel-audit")
HOOK = Path(".opencode/plugins/ascend-mega-kernel-audit.ts")
PLUGIN = Path(__file__).resolve().parents[2]


def now():
    return time.time_ns() // 1_000_000


def local(path):
    """Reject redirects, including links into another operator in this project."""
    if path.resolve() != path.absolute() or not path.resolve().is_relative_to(
        Path.cwd()
    ):
        raise ValueError(f"unsafe audit path: {path}")
    return path


def private(path):
    local(path).mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        raise ValueError(f"require private directory owned by current user: {path}")
    return path


def load(path, default=None):
    return json.loads(local(path).read_text("utf-8")) if path.exists() else default


def lines(path):
    if path.exists():
        with local(path).open(encoding="utf-8") as stream:
            yield from (json.loads(line) for line in stream if line.strip())


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"


def write(path, data):
    local(path)
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        tmp = Path(staging) / "record"
        with os.fdopen(
            os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            encoding="utf-8",
        ) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)


def digest(path):
    return hashlib.sha256(local(path).read_bytes()).hexdigest()


@contextmanager
def locked(folder):
    # Lock the directory itself. No stale pid files on interruption.
    fd = os.open(local(folder), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def registry():
    root = private(STATE)
    if not (root / ".gitignore").exists():
        write(root / ".gitignore", "*\n")
    return root


def run_path(operator, run):
    if (
        len(operator.parts) != 2
        or operator.parts[0] != "ops"
        or operator.name in (".", "..")
    ):
        raise ValueError("expected ops/<operator> relative to the project")
    if not run or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,131}", run):
        raise ValueError("invalid run ID")
    return local(operator / "audit" / run)


def claim_file(sid, start_message=None):
    if not valid_session(sid):
        raise ValueError("invalid root session")
    if start_message is not None and not re.fullmatch(
        r"msg_[a-zA-Z0-9_-]{1,128}", start_message
    ):
        raise ValueError("invalid trigger message")
    key = sid + ("." + start_message if start_message else "")
    return STATE / "claims" / (key + ".json")


def register(operator, run, sid, action):
    """Keep ownership after closing. Only live bindings are read by the plugin."""
    if not valid_session(sid):
        raise ValueError("invalid root session")
    with locked(registry()):
        private(STATE / "claims")
        claim = claim_file(sid, run if action == "record" else None)
        active = STATE / (sid + ".json")
        old = load(claim)
        run = run or (old["run"] if old else sid)
        folder = run_path(operator, run)
        binding = dict(operator=str(operator), root=sid, run=run)
        if old and old != binding:
            raise ValueError(
                "root session already belongs to a different operator or run"
            )
        if action == "observe":
            if old != binding or load(active) != binding:
                raise ValueError("no matching active binding")
        elif action == "check":
            if old != binding:
                raise ValueError("unknown binding")
        if action in ("check", "observe"):
            if not folder.is_dir():
                raise ValueError("missing audit directory")
            return folder
        directory = private(operator / "audit")
        if not (directory / ".gitignore").exists():
            write(directory / ".gitignore", "*\n")
        private(folder)
        if not old:
            write(claim, binding)
        if action in ("bind", "run", "tui"):
            write(active, binding)
        return folder


def release(root):
    with locked(registry()):
        local(STATE / (root + ".json")).unlink(missing_ok=True)


def install(enable):
    with locked(registry()):
        local(HOOK)
        marker = STATE / "installed.sha256"
        if HOOK.exists() and (
            not marker.exists() or digest(HOOK) != local(marker).read_text("utf-8")
        ):
            raise ValueError(f"refusing to replace an unmanaged or edited {HOOK}")
        if enable:
            source = PLUGIN / "hooks/opencode/audit.ts"
            HOOK.parent.mkdir(parents=True, exist_ok=True)
            write(HOOK, source.read_text("utf-8"))
            write(marker, digest(HOOK))
        else:
            HOOK.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)
            for path in STATE.glob("ses_*.json"):
                local(path).unlink()
