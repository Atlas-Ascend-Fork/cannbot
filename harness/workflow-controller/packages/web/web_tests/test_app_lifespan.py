# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software: you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Web 生命周期的成功路径：内核启动后装配控制台，退出时关停内核（含装配失败与关停被取消）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from workflow_controller.web.app import create_app

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SHUTDOWN_STEPS: dict[str, bool] = {}


async def _close(lifecycle: object) -> None:
    """在独立任务里执行退出，便于在关停进行中取消它。"""
    await lifecycle.__aexit__(None, None, None)  # type: ignore[attr-defined]


async def _fake_boot(*args: object, **kwargs: object) -> tuple[object, SimpleNamespace]:
    """代替内核启动：返回哨兵编排器与没有插件的 API。"""
    api = SimpleNamespace(plugin=SimpleNamespace(list_plugins=lambda: []))
    return object(), api


@pytest.fixture(autouse=True)
def _isolated_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """在临时目录里启动，日志与实例状态文件不落到仓库。"""
    SHUTDOWN_STEPS.clear()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("WORKFLOW_CONTROLLER_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr("workflow_controller.api.core_api.boot", _fake_boot)
    yield


async def test_lifespan_assembles_console_and_shuts_kernel_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """启动后 API 就位、插件路由登记表初始化；退出时关停内核。"""
    shutdown: list[object] = []

    async def record_shutdown(orchestrator: object) -> None:
        shutdown.append(orchestrator)

    monkeypatch.setattr("workflow_controller.web.app.shutdown_orchestrator", record_shutdown)
    app = create_app()
    async with app.router.lifespan_context(app):
        assert app.state.api.plugin.list_plugins() == []
        assert app.state.plugin_routers == set()

    assert len(shutdown) == 1


async def test_lifespan_shuts_kernel_down_when_console_assembly_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """控制台装配抛错时，已经启动的内核同样被关停。"""
    shutdown: list[object] = []

    async def record_shutdown(orchestrator: object) -> None:
        shutdown.append(orchestrator)

    async def failing_assembly(app: object) -> None:
        raise RuntimeError("plugin router failed to mount")

    monkeypatch.setattr("workflow_controller.web.app.shutdown_orchestrator", record_shutdown)

    monkeypatch.setattr("workflow_controller.web.app.assemble_console", failing_assembly)
    app = create_app()

    with pytest.raises(RuntimeError, match="plugin router failed to mount"):
        async with app.router.lifespan_context(app):
            pass

    assert len(shutdown) == 1


async def test_lifespan_finishes_shutdown_even_if_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """关停过程中收到取消：清理照常做完，再把取消抛给调用方。"""

    async def slow_shutdown(orchestrator: object) -> None:
        SHUTDOWN_STEPS["started"] = True
        await asyncio.sleep(0.05)
        SHUTDOWN_STEPS["finished"] = True

    monkeypatch.setattr("workflow_controller.web.app.shutdown_orchestrator", slow_shutdown)
    app = create_app()
    lifecycle = app.router.lifespan_context(app)
    await lifecycle.__aenter__()
    closing = asyncio.create_task(_close(lifecycle))
    while not SHUTDOWN_STEPS.get("started"):
        await asyncio.sleep(0)

    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    assert SHUTDOWN_STEPS["finished"] is True
