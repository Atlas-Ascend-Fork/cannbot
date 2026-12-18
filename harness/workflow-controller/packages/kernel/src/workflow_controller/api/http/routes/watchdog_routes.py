# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Watchdog 告警查询路由 — 历史告警只读端点。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from workflow_controller.api.http.routes.common import get_core_api

router = APIRouter()


@router.get("/sessions/{session_id}/watchdog/alerts")
async def list_watchdog_alerts(session_id: str, request: Request) -> dict[str, Any]:
    """拉取该 session 的历史 watchdog 告警。"""
    return {"alerts": get_core_api(request).watchdog.list_alerts(session_id)}
