# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""观测领域路由 — health、pipeline、usage 与事件轮询。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request

from workflow_controller.api.http.routes.common import get_core_api

router = APIRouter()


@router.get("/health")
async def health_check(request: Request) -> dict[str, Any]:
    return {
        "ok": True,
        "orchestrator": "running",
        **get_core_api(request).session.health_snapshot(),
    }


@router.get("/pipeline")
async def get_pipeline(request: Request, session_id: str | None = None) -> dict[str, Any]:
    return get_core_api(request).pipeline.snapshot(session_id).__dict__


@router.get("/sessions/{session_id}/pipeline")
async def get_session_pipeline(session_id: str, request: Request) -> dict[str, Any]:
    return get_core_api(request).pipeline.snapshot(session_id).__dict__


@router.get("/usage")
async def get_usage(request: Request) -> dict[str, Any]:
    snap = await asyncio.to_thread(get_core_api(request).usage.snapshot, force=True)
    return snap.__dict__


@router.get("/events")
async def get_events(
    since: str = "",
    cursor: str = "",
    session_id: str = "",
    request: Request = None,
) -> dict[str, Any]:
    if request is None:
        raise RuntimeError("request 参数缺失")
    if cursor:
        new_cursor, events = get_core_api(request).event.get_since_cursor(
            cursor,
            session_id=session_id,
        )
        return {"cursor": new_cursor, "last_ts": since, "events": [e.__dict__ for e in events]}
    event_api = get_core_api(request).event
    snapshot = event_api.snapshot_cursor()
    if session_id:
        ts, events = event_api.get_since(since, session_id=session_id)
    else:
        events = [
            event
            for event in event_api.get_recent_at_cursor(snapshot, 0)
            if event.timestamp > since
        ]
        ts = max((event.timestamp for event in events), default=since)
    return {
        "last_ts": ts,
        "cursor": snapshot,
        "events": [e.__dict__ for e in events],
    }
