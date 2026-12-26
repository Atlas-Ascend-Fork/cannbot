# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Web 启动状态诊断路由。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()

# 控制台自有路由（启动状态诊断）的 URL 前缀，与内核 HTTP API 同级
API_PREFIX = "/api/v1"
BOOT_STATUS_PATH = f"{API_PREFIX}/boot/status"
_BOOT_LOCK_ERROR = "该目录已有另一个 controller 实例运行"


def boot_status_response(error: str | None, kind: str | None) -> JSONResponse:
    """构造启动状态响应，成功与失败共用同一响应面。"""
    if error is None:
        return JSONResponse({"error": None, "kind": None})
    message = _BOOT_LOCK_ERROR if kind == "instance_already_running" else error
    return JSONResponse(
        {"error": message, "detail": error, "kind": kind or "boot_failed"},
        status_code=503,
    )


@router.get("/boot/status")
async def boot_status(request: Request) -> JSONResponse:
    """返回 Web 启动错误，供前端初始化前展示。"""
    return boot_status_response(
        getattr(request.app.state, "boot_error", None),
        getattr(request.app.state, "boot_error_kind", None),
    )
