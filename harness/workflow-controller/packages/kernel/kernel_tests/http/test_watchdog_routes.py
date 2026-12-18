# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Watchdog 告警查询路由测试：响应形状经公开 API 透传。"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from workflow_controller.api.http.routes.watchdog_routes import router


def _client(alerts: list[dict]) -> TestClient:
    app = FastAPI()
    app.state.api = SimpleNamespace(
        watchdog=SimpleNamespace(list_alerts=lambda session_id: alerts),
    )
    app.include_router(router)
    return TestClient(app)


def test_list_alerts_returns_public_api_payload() -> None:
    alert = {"alert_id": "a1", "rule": "file_stall", "severity": "warning"}
    resp = _client([alert]).get("/sessions/ses_1/watchdog/alerts")
    assert resp.status_code == 200
    assert resp.json() == {"alerts": [alert]}


def test_list_alerts_empty() -> None:
    assert _client([]).get("/sessions/ses_1/watchdog/alerts").json() == {"alerts": []}
