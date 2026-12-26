# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Console 装配：插件路由挂载与前端 SPA（内核路由由 api/http 的 mounting 挂载，两端共用）。"""

from __future__ import annotations

import functools
import logging
from typing import TYPE_CHECKING, Any

from workflow_controller.api.http.mounting import KERNEL_OPENAPI_TAGS, register_plugin_routers
from workflow_controller.web.boot import API_PREFIX
from workflow_controller.web.spa import mount_spa

if TYPE_CHECKING:
    from fastapi import FastAPI

log = logging.getLogger(__name__)

# Swagger 分组：内核路由域在前，控制台自有的启动状态诊断在后
OPENAPI_TAGS: list[dict[str, str]] = [
    *KERNEL_OPENAPI_TAGS,
    {"name": "boot_status", "description": "Web 启动状态诊断"},
]


def register_boot_status_router(app: FastAPI) -> None:
    """注册 Web 启动状态路由，供前端在初始化前读取启动失败原因。"""

    from workflow_controller.web.boot import router as boot_status_router

    app.include_router(boot_status_router, prefix=API_PREFIX, tags=["boot_status"])


async def assemble_console(app: FastAPI) -> None:
    """启动期 Console 装配：按序注册插件路由与 SPA 路由。

    须在 ``app.state.api`` 就位后调用；内核路由已由 ``register_kernel_routes`` 挂好，
    本函数只叠加控制台自有的部分。
    """
    register_plugin_routers(app, app.state.api)
    # 内核安装的运行期回调直接追加路由；控制台随后挂 SPA catch-all，运行期启用的
    # 插件 router 必须前插到 catch-all 之前，故换成控制台版本
    app.state.register_runtime_plugin_router = functools.partial(
        register_runtime_plugin_router, app
    )
    mount_spa(app)


def register_runtime_plugin_router(app: FastAPI, name: str, router: Any) -> None:
    """运行期注册插件 router（前插于 SPA catch-all 之前），同名只注册一次。"""
    if name in app.state.plugin_routers:
        return
    include_router_before_catchall(app, router)
    app.state.plugin_routers.add(name)


def include_router_before_catchall(app: FastAPI, router: Any) -> None:
    """运行期把 router 注册到 SPA catch-all 之前。

    启动期 ``app.include_router`` 发生在 SPA 挂载之前，router 天然排在
    catch-all 前。但运行期 Settings 里 toggle 启用插件时，``app.include_router``
    把 router **追加**到 ``app.router.routes`` 末尾——排在已注册的 catch-all
    ``@app.get("/{full_path:path}")`` 之后。Starlette 按注册顺序匹配，GET 请求
    会被 catch-all 截胡返回 404，永远到不了 plugin router（catch-all 只注册了
    GET，故 POST 不受影响——这是诊断该问题的鉴别性特征）。本函数先
    ``include_router``，再把本次新增的全部路由从末尾移到首个 catch-all Route
    之前。
    """
    n_before = len(app.router.routes)
    app.include_router(router)
    _reorder_routes_before_catchall(app, n_before)


def _reorder_routes_before_catchall(app: FastAPI, n_before: int) -> None:
    """把 ``app.router.routes`` 从 ``n_before`` 起的新增路由前插到 catch-all 之前。

    Starlette/FastAPI 无在路由表中间插入的公开接口，只能直接改写
    ``app.router.routes``。``include_router`` 结束时已刷新过路由缓存，本次改写
    发生在其后，无需再刷新。这段内部结构依赖集中收口在本函数，升级
    Starlette/FastAPI 时只需在此适配。
    """
    from starlette.routing import Route

    routes = app.router.routes
    added = routes[n_before:]  # 本次新增的全部条目（1 或 N）
    catchall_idx = next(
        (i for i, r in enumerate(routes) if isinstance(r, Route) and r.path == "/{full_path:path}"),
        None,
    )
    if catchall_idx is None:
        # 前端未构建时 SPA 未挂载、没有 catch-all，追加到末尾即正确；其余情况说明
        # catch-all 的挂载方式变了，留日志便于排查插件 GET 被回落页吞掉的问题
        log.warning("SPA catch-all route not found; plugin routes are appended at the end")
        return
    if not added:
        return
    del routes[n_before:]  # 从末尾摘除新增的条目
    for r in reversed(added):  # 逆序插入，保持原相对顺序
        routes.insert(catchall_idx, r)
