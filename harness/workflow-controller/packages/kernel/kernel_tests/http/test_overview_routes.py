# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""观测路由行为断言（health 形状）。"""

from __future__ import annotations

from types import SimpleNamespace

from workflow_controller.api.http.routes import overview_routes
from workflow_controller.api.session_api import SessionAPI


def _request_with(orch) -> SimpleNamespace:
    # 真实 SessionAPI：经 api 面取健康快照
    api = SimpleNamespace(session=SessionAPI(orch))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(api=api)))


async def test_health_shape_covers_hook_server_flag_and_session_count() -> None:
    running = SimpleNamespace(
        hook_server_active=True,
        pool=SimpleNamespace(list_sessions=lambda: [object(), object()]),
    )
    assert await overview_routes.health_check(_request_with(running)) == {
        "ok": True,
        "orchestrator": "running",
        "hook_server": True,
        "sessions": 2,
    }

    no_hook_server = SimpleNamespace(
        hook_server_active=False,
        pool=SimpleNamespace(list_sessions=lambda: []),
    )
    resp = await overview_routes.health_check(_request_with(no_hook_server))
    assert resp["hook_server"] is False
    assert resp["sessions"] == 0
