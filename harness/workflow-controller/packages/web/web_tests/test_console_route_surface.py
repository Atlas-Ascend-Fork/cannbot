# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""控制台路由面约定：控制台应用 = 内核路由面 + 插件路由 + 启动状态诊断。"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, FastAPI

from workflow_controller.api.http.app import create_app as create_kernel_app
from workflow_controller.api.http.mounting import KERNEL_OPENAPI_TAGS, register_plugin_routers
from workflow_controller.web.app import BOOT_STATUS_PATH, create_app
from workflow_controller.web.console import OPENAPI_TAGS, assemble_console

_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"})


def _api_v1_surface(app: FastAPI) -> set[tuple[str, str]]:
    """应用在 /api/v1 下的正式路由面 {(方法, 路径)}，按 OpenAPI 路径表枚举。"""
    surface: set[tuple[str, str]] = set()
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/api/v1"):
            continue
        for method in operations:
            if method.upper() in _HTTP_METHODS:
                surface.add((method, path))
    return surface


def _plugin_router(path: str) -> APIRouter:
    """带单个 GET 路由的插件 router 桩。"""
    router = APIRouter()

    @router.get(path)
    async def handler() -> dict[str, str]:
        return {"ok": "1"}

    return router


def _plugin_api(routers: dict[str, APIRouter]) -> SimpleNamespace:
    """CoreAPI.plugin 桩：list_plugins 给发现面名称，get_web_router 给 router。"""
    return SimpleNamespace(
        list_plugins=lambda: [{"name": name} for name in routers],
        get_web_router=lambda name: routers.get(name),
    )


async def test_console_surface_equals_kernel_surface_plus_boot_status() -> None:
    """控制台应用在 /api/v1 下只比内核应用多出启动状态诊断；插件路由在两种应用上挂载一致。"""
    plugin_api = _plugin_api({"demo": _plugin_router("/api/demo/state")})
    console_app = create_app()
    console_app.state.api = SimpleNamespace(plugin=plugin_api)
    await assemble_console(console_app)
    kernel_app = create_kernel_app()
    register_plugin_routers(kernel_app, SimpleNamespace(plugin=plugin_api))

    console_surface = _api_v1_surface(console_app)
    kernel_surface = _api_v1_surface(kernel_app)
    own = {("get", BOOT_STATUS_PATH)}
    assert console_surface - own == kernel_surface
    assert console_surface - kernel_surface == own
    assert kernel_surface.isdisjoint(own)
    for app in (console_app, kernel_app):
        assert "/api/demo/state" in app.openapi()["paths"]


def test_console_openapi_tags_extend_kernel_tags() -> None:
    """Swagger 分组：内核路由域在前，控制台自有的启动状态诊断在后。"""
    assert [tag["name"] for tag in create_app().openapi()["tags"]] == [
        tag["name"] for tag in OPENAPI_TAGS
    ]
    assert [tag["name"] for tag in OPENAPI_TAGS] == [
        *[tag["name"] for tag in KERNEL_OPENAPI_TAGS],
        "boot_status",
    ]
