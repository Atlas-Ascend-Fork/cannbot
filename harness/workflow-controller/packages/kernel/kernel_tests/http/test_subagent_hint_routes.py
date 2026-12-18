# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""subagent-hint 路由约定：register / clear / get 经 CoreAPI 且可审计。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock


def _app_with_routes():
    """api.session 置为 mock 装配路由应用，免起完整编排器即可测路由逻辑。"""
    from fastapi import FastAPI

    from workflow_controller.api.http.routes import sessions_routes

    app = FastAPI()
    api = MagicMock()
    api.session.register_subagent_hint = AsyncMock()
    api.session.clear_subagent_hint = AsyncMock(return_value={"cleared": 1})
    api.session.get_subagent_hints = MagicMock(return_value={"researcher": ["h"]})
    app.state.api = api
    app.include_router(sessions_routes.router, prefix="/api/v1")
    return app, api


class TestSubagentHintRoutes:
    async def test_post_registers_hint(self):
        from httpx import ASGITransport, AsyncClient

        app, api = _app_with_routes()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.post(
                "/api/v1/sessions/s1/subagent-hint",
                json={"subagent_type": "researcher", "hint": "fix"},
            )
        assert r.status_code == 200
        assert r.json() == {"ok": True}
        api.session.register_subagent_hint.assert_awaited_once_with("s1", "researcher", "fix")

    async def test_post_missing_subagent_type_errors(self):
        from httpx import ASGITransport, AsyncClient

        app, _ = _app_with_routes()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.post("/api/v1/sessions/s1/subagent-hint", json={"hint": "x"})
        assert r.json()["error"] == "subagent_type is required"

    async def test_post_empty_hint_errors(self):
        from httpx import ASGITransport, AsyncClient

        app, _ = _app_with_routes()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.post(
                "/api/v1/sessions/s1/subagent-hint", json={"subagent_type": "r", "hint": "   "}
            )
        assert r.json()["error"] == "hint is required"

    async def test_get_returns_hints(self):
        from httpx import ASGITransport, AsyncClient

        app, _ = _app_with_routes()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.get("/api/v1/sessions/s1/subagent-hint")
        assert r.status_code == 200
        assert r.json() == {"hints": {"researcher": ["h"]}}

    async def test_delete_one(self):
        from httpx import ASGITransport, AsyncClient

        app, api = _app_with_routes()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.delete("/api/v1/sessions/s1/subagent-hint/researcher")
        assert r.status_code == 200
        assert r.json() == {"cleared": 1}
        # route forwards the optional index query (defaults to None)
        api.session.clear_subagent_hint.assert_awaited_once_with("s1", "researcher", None)

    async def test_delete_one_by_index(self):
        # ?index=N drops a single hint (0-based) for the subagent_type
        from httpx import ASGITransport, AsyncClient

        app, api = _app_with_routes()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.delete("/api/v1/sessions/s1/subagent-hint/researcher?index=0")
        assert r.status_code == 200
        api.session.clear_subagent_hint.assert_awaited_once_with("s1", "researcher", 0)

    async def test_delete_all(self):
        from httpx import ASGITransport, AsyncClient

        app, api = _app_with_routes()
        api.session.clear_subagent_hint = AsyncMock(return_value={"cleared": 2})
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as ac:
            r = await ac.delete("/api/v1/sessions/s1/subagent-hint")
        assert r.status_code == 200
        assert r.json() == {"cleared": 2}
        api.session.clear_subagent_hint.assert_awaited_once_with("s1", None)
