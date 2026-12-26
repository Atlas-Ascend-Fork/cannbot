# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""workflow-controller-web 命令：环境传递、日志路径、uvicorn 参数与 dev 模式的 Vite 子进程。"""

from __future__ import annotations

import os
import signal
import socket
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner

from workflow_controller.web.cli import APP_FACTORY, main

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SETTINGS_DIR_ENV = "WORKFLOW_CONTROLLER_SETTINGS_DIR"
LOG_LEVEL_ENV = "WORKFLOW_CONTROLLER_LOG_LEVEL"


@pytest.fixture(autouse=True)
def _restore_cli_env() -> Iterator[None]:
    """命令把覆盖项写进进程环境（后端重载的子进程要继承），测试结束后还原。"""
    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


def _prepare_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[Any], list[Any], list[str], list[str]]:
    """拦截 uvicorn.run、Vite 子进程与浏览器；返回 (uvicorn 参数, 进程组信号, 浏览器地址, Vite 命令)。"""
    uvicorn_options: list[Any] = []
    signals: list[Any] = []
    opened: list[str] = []
    vite_commands: list[str] = []

    def fake_run(app_factory: str, **options: Any) -> None:
        assert app_factory == APP_FACTORY
        uvicorn_options.append(options)

    def fake_popen(command: list[str], **kwargs: Any) -> SimpleNamespace:
        vite_commands.append(command)
        return SimpleNamespace(pid=12345, poll=lambda: None, wait=lambda timeout=None: 0)

    monkeypatch.setattr("workflow_controller.web.cli.uvicorn.run", fake_run)
    monkeypatch.setattr("workflow_controller.web.devserver.subprocess.Popen", fake_popen)
    monkeypatch.setattr(
        "workflow_controller.web.devserver.shutil.which", lambda name: "/usr/bin/npm"
    )
    monkeypatch.setattr(
        "workflow_controller.web.devserver.find_free_port", lambda start, host: start
    )
    monkeypatch.setattr(
        "workflow_controller.web.devserver.os.killpg", lambda pid, sig: signals.append((pid, sig))
    )
    # 浏览器定时器立即触发，拦截真正的 open
    monkeypatch.setattr(
        "threading.Timer", lambda delay, open_browser: SimpleNamespace(start=open_browser)
    )
    monkeypatch.setattr(
        "workflow_controller.web.devserver.webbrowser.open",
        lambda url: opened.append(url) or True,
    )
    return uvicorn_options, signals, opened, vite_commands


def _invoke(tmp_path: Path, *args: str) -> Any:
    """以独立设置目录调用命令；是否打开浏览器由调用方通过 --no-open 决定。"""
    return CliRunner().invoke(main, ["--settings-dir", str(tmp_path / "settings"), *args])


def test_command_passes_overrides_to_lifespan_and_serves_console(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """命令行覆盖经环境变量传给 lifespan；uvicorn 以工厂方式启动且不带重载。"""
    monkeypatch.chdir(tmp_path)
    options, _, opened, vite_commands = _prepare_cli(monkeypatch)

    result = _invoke(tmp_path, "--no-open", "--port", "21879", "--log-level", "DEBUG")

    assert result.exit_code == 0, result.output
    assert options == [
        {
            "host": "127.0.0.1",
            "port": 21879,
            "factory": True,
            "timeout_graceful_shutdown": 3,
        }
    ]
    assert os.environ[SETTINGS_DIR_ENV] == str(tmp_path / "settings")
    assert os.environ[LOG_LEVEL_ENV] == "DEBUG"
    assert opened == [] and vite_commands == []
    log = tmp_path / ".workflow-controller" / "workflow-controller.log"
    assert log.exists()
    assert "Logging to" in result.output


@pytest.mark.parametrize("no_open", [False, True], ids=["enabled", "disabled"])
def test_command_opens_console_url_unless_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, no_open: bool
) -> None:
    """默认自动打开控制台地址；带 ``--no-open`` 时不打开。"""
    _, _, opened, _ = _prepare_cli(monkeypatch)
    args = ["--no-open"] if no_open else []

    result = _invoke(tmp_path, *args, "--port", "21879")

    assert result.exit_code == 0, result.output
    assert opened == ([] if no_open else ["http://127.0.0.1:21879"])


@pytest.mark.parametrize("dev", [False, True], ids=["production", "dev"])
def test_missing_frontend_build_warns_and_skips_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dev: bool
) -> None:
    """非 dev 模式缺少前端构建产物时输出告警且不打开浏览器；dev 模式由 Vite 提供页面，不受影响。"""
    _, _, opened, _ = _prepare_cli(monkeypatch)
    monkeypatch.setattr("workflow_controller.web.cli.frontend_dist_ready", lambda: False)

    result = _invoke(tmp_path, *(["--dev"] if dev else []), "--port", "21879")

    assert result.exit_code == 0, result.output
    warned = [line for line in result.output.splitlines() if '"event": "warn"' in line]
    if dev:
        assert opened == ["http://127.0.0.1:21880"]
        assert not any("Frontend build not found" in line for line in warned)
    else:
        assert opened == []
        assert len(warned) == 1 and "Frontend build not found" in warned[0]


@pytest.mark.parametrize("server_raises", [False, True])
def test_dev_mode_runs_vite_and_stops_it_on_exit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, server_raises: bool
) -> None:
    """dev 模式启动 Vite 指向后端端口并开浏览器；uvicorn 无论正常返回还是异常中断，都结束 Vite 进程组。"""
    options, signals, opened, vite_commands = _prepare_cli(monkeypatch)
    if server_raises:
        # 与 uvicorn 启动失败时的 SystemExit 同属不继承 Exception 的中断，验证 finally 清理不被跳过
        def failing_run(app_factory: str, **kwargs: Any) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr("workflow_controller.web.cli.uvicorn.run", failing_run)

    result = _invoke(tmp_path, "--dev", "--port", "21879")

    assert result.exit_code == (1 if server_raises else 0), result.output
    assert vite_commands == [
        ["/usr/bin/npm", "run", "dev", "--", "--port", "21880", "--host", "127.0.0.1"]
    ]
    assert opened == ["http://127.0.0.1:21880"]
    if not server_raises:
        assert options[0]["reload"] is True
    assert signals == [(12345, signal.SIGTERM)]


def test_dev_mode_refuses_busy_backend_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """后端端口被占用时在启动任何进程之前退出。"""
    options, _, opened, vite_commands = _prepare_cli(monkeypatch)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as holder:
        holder.bind(("127.0.0.1", 0))
        port = holder.getsockname()[1]
        result = _invoke(tmp_path, "--dev", "--no-open", "--port", str(port))

    assert result.exit_code != 0
    assert "already in use" in result.output
    assert options == [] and vite_commands == [] and opened == []


def test_help_lists_command_options() -> None:
    result = CliRunner().invoke(main, ["--help"])

    assert result.exit_code == 0
    for option in ("--port", "--host", "--no-open", "--dev", "--settings-dir", "--log-level"):
        assert option in result.output
