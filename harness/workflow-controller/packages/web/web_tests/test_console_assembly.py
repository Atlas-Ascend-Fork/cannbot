# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Console 装配顺序回归：插件路由必须先于 SPA catch-all 生效。"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from workflow_controller.web.console import (
    assemble_console,
    include_router_before_catchall,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _route_paths(app: FastAPI) -> list[str]:
    """按匹配顺序展开路由路径。

    FastAPI 0.141+ 把 ``include_router`` 的条目包成单个 ``_IncludedRouter``（路由挂在
    其 ``original_router`` 下），这里下钻展开，断言不受包装方式影响。
    """
    paths: list[str] = []
    for route in app.router.routes:
        included = getattr(route, "original_router", None)
        sources = included.routes if included is not None else [route]
        paths.extend(getattr(inner, "path", "<no-path>") for inner in sources)
    return paths


def _plugin_router(path: str) -> APIRouter:
    """带单个 GET 路由的插件 router 桩。"""
    router = APIRouter()

    @router.get(path)
    async def handler() -> dict[str, str]:
        return {"ok": "1"}

    return router


def _console_app_with_startup_plugin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FastAPI:
    """按生产装配路径组装控制台：伪 dist 让 SPA catch-all 生效，启动期装载一个插件。"""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    monkeypatch.setattr("workflow_controller.web.spa._frontend_dist", lambda: dist)
    plugin_api = SimpleNamespace(
        list_plugins=lambda: [{"name": "demo"}],
        get_web_router=lambda name: _plugin_router("/plugin-at-boot"),
    )

    app = FastAPI()
    app.state.api = SimpleNamespace(plugin=plugin_api)
    return app


def test_runtime_toggle_router_registered_before_spa_catchall() -> None:
    app = FastAPI()

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> dict[str, str]:
        return {"spa": full_path}

    include_router_before_catchall(app, _plugin_router("/plugin-runtime"))

    paths = _route_paths(app)
    assert paths.index("/plugin-runtime") < paths.index("/{full_path:path}")
    # 请求级验证：运行期注册的路由不被 catch-all 截胡
    assert TestClient(app).get("/plugin-runtime").json() == {"ok": "1"}


def test_runtime_registration_without_catchall_appends_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """没有 catch-all 时路由追加到末尾（前端未构建时的正常形态），并留下告警便于排查。"""
    app = FastAPI()

    with caplog.at_level(logging.WARNING, logger="workflow_controller.web.console"):
        include_router_before_catchall(app, _plugin_router("/plugin-runtime"))

    assert TestClient(app).get("/plugin-runtime").json() == {"ok": "1"}
    assert "SPA catch-all route not found" in caplog.text


async def test_assemble_console_keeps_plugin_router_before_spa_catchall(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _console_app_with_startup_plugin(monkeypatch, tmp_path)

    await assemble_console(app)

    paths = _route_paths(app)
    assert paths.index("/plugin-at-boot") < paths.index("/{full_path:path}")
    assert app.state.plugin_routers == {"demo"}


async def test_plugin_router_answers_instead_of_spa_catchall(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """请求级验证：插件 GET 路由先于 catch-all 命中，其余路径仍回落到 SPA。"""
    app = _console_app_with_startup_plugin(monkeypatch, tmp_path)
    await assemble_console(app)
    client = TestClient(app)

    assert client.get("/plugin-at-boot").json() == {"ok": "1"}
    assert client.get("/").status_code == 200


async def test_runtime_plugin_router_precedes_catchall_and_dedupes_by_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """运行期注册回调：前插于 catch-all 之前，同名插件不重复注册。"""
    app = _console_app_with_startup_plugin(monkeypatch, tmp_path)
    await assemble_console(app)
    register = app.state.register_runtime_plugin_router

    register("late", _plugin_router("/late-a"))
    register("late", _plugin_router("/late-b"))  # 同名：忽略

    paths = _route_paths(app)
    assert paths.index("/late-a") < paths.index("/{full_path:path}")
    assert "/late-b" not in paths
    assert app.state.plugin_routers == {"demo", "late"}
    # 请求级验证：运行期注册的路由正常响应
    assert TestClient(app).get("/late-a").json() == {"ok": "1"}
