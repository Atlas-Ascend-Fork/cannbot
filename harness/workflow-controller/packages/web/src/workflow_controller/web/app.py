# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Web 组合根：内核 boot、Console 装配调用与关停；启动输入与生命周期复用内核实现。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI

from workflow_controller.api.http.app import (
    load_boot_context,
    prepare_logging,
    reset_sse_exit_flag,
    shutdown_orchestrator,
    wait_cleanup_shielded,
)
from workflow_controller.api.http.mounting import register_kernel_routes
from workflow_controller.config.settings import DEFAULT_BRAND_NAME
from workflow_controller.core.orchestrator import InstanceAlreadyRunningError
from workflow_controller.hooks.server import HookServerStartupError
from workflow_controller.web.boot import BOOT_STATUS_PATH, boot_status_response
from workflow_controller.web.console import (
    OPENAPI_TAGS,
    assemble_console,
    register_boot_status_router,
)
from workflow_controller.web.spa import mount_spa

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi.requests import Request

log = logging.getLogger(__name__)


def _caused_by(exc: BaseException, error_type: type[BaseException]) -> bool:
    """沿异常 cause 链判断错误类型。"""
    while exc is not None:
        if isinstance(exc, error_type):
            return True
        exc = exc.__cause__
    return False


def _is_instance_conflict(exc: BaseException) -> bool:
    """按异常链判断启动失败是否由同目录实例锁冲突引起。"""
    return _caused_by(exc, InstanceAlreadyRunningError)


def _is_safe_diagnostic_boot_failure(exc: BaseException) -> bool:
    """判断失败是否已由内核回滚，可安全保留诊断服务。"""
    return _is_instance_conflict(exc) or _caused_by(exc, HookServerStartupError)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """FastAPI 生命周期：启动装配内核与 Console，退出关停内核。

    控制台保留自己的组合根与 ``boot()`` 调用；启动输入解析、日志准备、SSE
    退出标志复位与关停复用内核 ``api/http/app.py`` 的实现。
    """
    from workflow_controller.api.core_api import boot

    context = load_boot_context()
    # Swagger /docs 与 /openapi.json 标题随部署品牌（openapi 按请求惰性生成，
    # 启动期赋值即对首个请求生效）；空/纯空白回落默认，与配置写入口径一致。
    app.title = context.config.brand_name.strip() or DEFAULT_BRAND_NAME
    prepare_logging(context)
    reset_sse_exit_flag()

    try:
        orchestrator, api = await boot(
            context.config,
            context.config_path,
            settings_dir=context.settings_dir,
            hook_port=context.hook_port,
        )
    except Exception as exc:
        if not _is_safe_diagnostic_boot_failure(exc):
            log.exception("Web API boot failed after resources may have started; exiting")
            raise
        app.state.boot_error = str(exc) or exc.__class__.__name__
        app.state.boot_error_kind = (
            "instance_already_running" if _is_instance_conflict(exc) else "boot_failed"
        )
        mount_spa(app)
        log.exception("Web API boot failed: %s", app.state.boot_error)
        yield
        return

    app.state.api = api

    try:
        await assemble_console(app)
        log.info("%s Web API started on project_dir=%s", app.title, context.config.project_dir)
        yield
    finally:
        # 装配失败与正常关停走同一条路径；屏蔽取消，保证关停任务被取消时清理仍能做完
        await wait_cleanup_shielded(asyncio.create_task(shutdown_orchestrator(orchestrator)))


def create_app() -> FastAPI:
    """创建 Workflow Controller Web 应用：中间件、内核路由与生命周期。

    插件路由与 SPA 在 lifespan 的 Console 装配里挂载，排在内核路由之后。
    """
    app = FastAPI(
        # 启动后由 lifespan 按配置的 brand_name 覆盖，此处仅覆盖启动间隙。
        title=DEFAULT_BRAND_NAME,
        version="0.1.0",
        description="Workflow Controller graph 控制台：内核 HTTP API + 插件路由 + 前端 SPA",
        openapi_tags=OPENAPI_TAGS,
        lifespan=lifespan,
    )

    # 前端 SPA 与 API 同源（dev 模式经 Vite 反代），不启用 CORS：--host 0.0.0.0
    # 暴露时开放跨源会让任意网页在用户浏览器里跨源调用本机 API。
    register_kernel_routes(app)

    @app.middleware("http")
    async def boot_failure_response(request: Request, call_next):
        """启动失败时统一拦截 API 请求，启动状态端点交由路由响应。"""
        boot_error = getattr(app.state, "boot_error", None)
        if (
            boot_error is None
            or not request.url.path.startswith("/api/")
            or request.url.path == BOOT_STATUS_PATH
        ):
            return await call_next(request)
        return boot_status_response(
            boot_error,
            getattr(app.state, "boot_error_kind", None),
        )

    register_boot_status_router(app)

    return app
