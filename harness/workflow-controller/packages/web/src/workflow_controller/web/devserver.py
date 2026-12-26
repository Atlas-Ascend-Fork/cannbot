# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""开发模式的 Vite 开发服务器子进程与浏览器打开。"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import threading
import webbrowser
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from pathlib import Path

# Vite 端口从后端端口 +1 起探测
VITE_PORT_SCAN_TRIES = 10
# vite.config.ts 的 /api 代理按该变量指向后端
BACKEND_PORT_ENV = "WORKFLOW_CONTROLLER_BACKEND_PORT"
# npm 收到 SIGTERM 后的退出等待，超时改发 SIGKILL
VITE_STOP_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class ViteDevServer:
    """已启动的 Vite 开发服务器。"""

    process: subprocess.Popen[bytes]
    port: int
    url: str


def find_free_port(start: int, host: str) -> int:
    """从 start 起返回第一个可绑定的端口（全部失败回落 start）。"""
    for offset in range(VITE_PORT_SCAN_TRIES):
        with suppress(OSError):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind((host, start + offset))
            return start + offset
    return start


def start_vite(frontend_dir: Path, backend_port: int, host: str) -> ViteDevServer | None:
    """启动 Vite 开发服务器；npm 或前端 package.json 缺失时提示并返回 None。"""
    npm = shutil.which("npm")
    if npm is None or not (frontend_dir / "package.json").exists():
        click.echo(
            json.dumps(
                {"event": "warn", "msg": "npm or frontend not found, skipping Vite dev server"}
            )
        )
        return None
    port = find_free_port(backend_port + 1, host)
    click.echo(json.dumps({"event": "info", "msg": f"Starting Vite dev server on port {port}"}))
    # 自成进程组：stop_vite 按组结束 npm → node 整棵子进程树
    process = subprocess.Popen(
        [npm, "run", "dev", "--", "--port", str(port), "--host", host],
        cwd=frontend_dir,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, BACKEND_PORT_ENV: str(backend_port)},
        start_new_session=True,
    )
    return ViteDevServer(process, port, f"http://{host}:{port}")


def stop_vite(server: ViteDevServer | None) -> None:
    """按进程组结束 Vite 开发服务器；已退出或未启动时不做任何事。"""
    if server is None or server.process.poll() is not None:
        return
    pgid = server.process.pid
    with suppress(OSError):
        os.killpg(pgid, signal.SIGTERM)
    try:
        server.process.wait(timeout=VITE_STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        with suppress(OSError):
            os.killpg(pgid, signal.SIGKILL)
        server.process.wait()


def open_browser_later(url: str, delay: float) -> None:
    """delay 秒后打开浏览器（服务起来需要一点时间）。"""
    threading.Timer(delay, lambda: webbrowser.open(url)).start()
