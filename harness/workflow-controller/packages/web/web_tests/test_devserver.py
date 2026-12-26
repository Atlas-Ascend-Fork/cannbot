# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Vite 开发服务器子进程：端口探测、启动前提与进程组结束。"""

from __future__ import annotations

import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from workflow_controller.web import devserver
from workflow_controller.web.devserver import (
    ViteDevServer,
    find_free_port,
    start_vite,
    stop_vite,
)

HOST = "127.0.0.1"


def _is_live(pid: int) -> bool:
    """进程是否仍在运行；已退出但尚未被回收的僵尸进程不算运行。"""
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except FileNotFoundError:
        return False
    return state != "Z"


def _busy_port() -> int:
    """占住一个临时端口供测试使用。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind((HOST, 0))
        return int(holder.getsockname()[1])


def _sleeper(code: str) -> subprocess.Popen[bytes]:
    """自成进程组的 Python 子进程，用来代替 npm → node 进程树；就绪后在 stdout 写一行。"""
    return subprocess.Popen(
        [sys.executable, "-c", code],
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )


def test_find_free_port_skips_busy_port() -> None:
    port = _busy_port()  # 关闭后端口空闲，再次占用它
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind((HOST, port))

        found = find_free_port(port, HOST)

    assert port < found < port + devserver.VITE_PORT_SCAN_TRIES


def test_find_free_port_falls_back_to_start_when_all_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(devserver, "VITE_PORT_SCAN_TRIES", 1)
    port = _busy_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind((HOST, port))

        assert find_free_port(port, HOST) == port


@pytest.mark.parametrize("missing", ["npm", "frontend"])
def test_start_vite_is_skipped_without_prerequisites(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, missing: str
) -> None:
    if missing == "frontend":
        frontend_dir = tmp_path / "absent"
    else:
        frontend_dir = tmp_path
        (frontend_dir / "package.json").write_text("{}", encoding="utf-8")
        monkeypatch.setattr(devserver.shutil, "which", lambda name: None)

    assert start_vite(frontend_dir, 18600, HOST) is None


def test_start_vite_points_npm_at_the_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "package.json").write_text("{}", encoding="utf-8")
    launched: dict[str, Any] = {}

    def fake_popen(command: list[str], **kwargs: Any) -> SimpleNamespace:
        launched.update(command=command, **kwargs)
        return SimpleNamespace(pid=1, poll=lambda: None)

    monkeypatch.setattr(devserver.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(devserver.shutil, "which", lambda name: "/usr/bin/npm")

    server = start_vite(tmp_path, 18600, HOST)

    assert server is not None
    assert server.url == f"http://{HOST}:18601"
    assert launched["command"] == [
        "/usr/bin/npm",
        "run",
        "dev",
        "--",
        "--port",
        "18601",
        "--host",
        HOST,
    ]
    assert launched["cwd"] == tmp_path
    assert launched["env"]["WORKFLOW_CONTROLLER_BACKEND_PORT"] == "18600"
    assert launched["start_new_session"] is True


def test_stop_vite_ignores_missing_or_exited_server(monkeypatch: pytest.MonkeyPatch) -> None:
    signals: list[Any] = []
    monkeypatch.setattr(devserver.os, "killpg", lambda pid, sig: signals.append(sig))
    exited = ViteDevServer(SimpleNamespace(pid=1, poll=lambda: 0), 1, "")

    stop_vite(None)
    stop_vite(exited)

    assert signals == []


def test_stop_vite_terminates_the_whole_process_group() -> None:
    """npm → node 是两层子进程：按进程组结束，孙进程也要一起退出。"""
    process = _sleeper(
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "print(child.pid, flush=True); time.sleep(30)"
    )
    assert process.stdout is not None
    grandchild = int(process.stdout.readline())

    stop_vite(ViteDevServer(process, 1, ""))

    assert process.poll() is not None
    deadline = time.monotonic() + 5
    while _is_live(grandchild) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _is_live(grandchild)


def test_stop_vite_escalates_to_sigkill_when_sigterm_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(devserver, "VITE_STOP_TIMEOUT_S", 0.5)
    process = _sleeper(
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "print('ready', flush=True); time.sleep(30)"
    )
    assert process.stdout is not None
    # 等子进程装好 SIGTERM 忽略再发信号，避免解释器启动期的竞态
    assert process.stdout.readline() == b"ready\n"

    stop_vite(ViteDevServer(process, 1, ""))

    assert process.returncode == -signal.SIGKILL
