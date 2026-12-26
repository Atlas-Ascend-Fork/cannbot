# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""workflow-controller-web 命令：在内核 HTTP API 之上挂载插件路由与前端 SPA。"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any

import click
import uvicorn

from workflow_controller.api.http.app import load_boot_context, prepare_logging
from workflow_controller.web.devserver import open_browser_later, start_vite, stop_vite
from workflow_controller.web.spa import frontend_dist_ready

# uvicorn 以工厂方式导入应用；lifespan 在 uvicorn 配置日志之后重新配置内核日志
APP_FACTORY = "workflow_controller.web.app:create_app"
# 须大于 sse_routes 的 shutdown_grace_period（2s），否则 SSE 告别帧发不出去
GRACEFUL_SHUTDOWN_TIMEOUT_S = 3
# 命令行覆盖经这两个环境变量传给 lifespan（reload 子进程重新导入时不保留模块状态）
SETTINGS_DIR_ENV = "WORKFLOW_CONTROLLER_SETTINGS_DIR"
LOG_LEVEL_ENV = "WORKFLOW_CONTROLLER_LOG_LEVEL"
# 浏览器打开延时：Vite 要先完成首次构建，比直连后端多等一会
BROWSER_OPEN_DELAY_S = 1.0
VITE_BROWSER_OPEN_DELAY_S = 2.0


def _pass_overrides_to_lifespan(settings_dir: str | None, log_level: str | None) -> None:
    """把命令行给出的设置目录与日志级别写入 lifespan 读取的环境变量。"""
    if settings_dir:
        os.environ[SETTINGS_DIR_ENV] = str(Path(settings_dir).expanduser().resolve())
    if log_level is not None:
        os.environ[LOG_LEVEL_ENV] = log_level


def _report_log_path() -> None:
    """按最终生效的配置初始化日志，并把日志路径作为 JSON 事件输出。"""
    context = load_boot_context()
    log_path = prepare_logging(context)
    click.echo(json.dumps({"event": "info", "msg": f"Logging to {log_path}"}))


def _frontend_missing(dev: bool) -> bool:
    """非 dev 模式下检查前端构建产物；缺失时提示，由调用方跳过自动打开浏览器。"""
    if dev or frontend_dist_ready():
        return False
    message = (
        "Frontend build not found: run `npm run build` in frontend/ "
        "(the API still works, pages return 404)"
    )
    click.echo(json.dumps({"event": "warn", "msg": message}))
    return True


def _require_free_port(port: int, host: str) -> None:
    """dev 模式要求后端端口空闲：Vite 代理固定指向该端口，换端口会让代理打到残留实例。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((host, port))
    except OSError as exc:
        raise click.ClickException(
            f"Port {port} is already in use — free it and retry ({exc})."
        ) from exc


def _uvicorn_options(host: str, port: int, dev: bool) -> dict[str, Any]:
    """uvicorn 启动参数；dev 模式额外开启后端代码重载。"""
    options: dict[str, Any] = {
        "host": host,
        "port": port,
        "factory": True,
        "timeout_graceful_shutdown": GRACEFUL_SHUTDOWN_TIMEOUT_S,
    }
    if dev:
        options.update(reload=True, reload_dirs=[str(Path(__file__).resolve().parent)])
    return options


@click.command(name="workflow-controller-web")
@click.option("--port", default=18600, type=int, help="HTTP port (default: 18600)")
@click.option("--host", default="127.0.0.1", help="Bind address")
@click.option("--no-open", is_flag=True, help="Don't open the browser")
@click.option(
    "--dev",
    is_flag=True,
    help="Dev mode: Vite dev server for the frontend + backend code reload",
)
@click.option(
    "--settings-dir",
    default=None,
    help="Directory holding settings.conf and auth_state.json (default: ~/.config/workflow-controller/)",
)
@click.option(
    "--log-level",
    default=None,
    help="Logging verbosity: DEBUG, INFO, WARNING, ERROR or CRITICAL (default: INFO)",
)
def main(
    port: int,
    host: str,
    no_open: bool,
    dev: bool,
    settings_dir: str | None,
    log_level: str | None,
) -> None:
    """Start the Workflow Controller web console (kernel HTTP API + plugin routes + SPA)."""
    _pass_overrides_to_lifespan(settings_dir, log_level)
    if dev:
        _require_free_port(port, host)
    _report_log_path()

    skip_browser = no_open or _frontend_missing(dev)
    vite = start_vite(Path(__file__).resolve().parent / "frontend", port, host) if dev else None
    console_url = vite.url if vite else f"http://{host}:{port}"
    if not skip_browser:
        open_browser_later(console_url, VITE_BROWSER_OPEN_DELAY_S if vite else BROWSER_OPEN_DELAY_S)

    try:
        uvicorn.run(APP_FACTORY, **_uvicorn_options(host, port, dev))
    finally:
        # uvicorn.run 正常返回或启动失败退出（如端口被占用）都经过这里，Vite 子进程树
        # 不留孤儿。reload 模式下 worker 启动失败时 reloader 只打印错误并继续等文件
        # 变更，不会走到这里。
        stop_vite(vite)
