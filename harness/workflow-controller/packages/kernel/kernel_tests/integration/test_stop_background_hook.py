# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Exercise Claude Stop HTTP payloads through the reviewer control path."""

from __future__ import annotations

from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from workflow_controller.config.settings import AppConfig, HookServerConfig, ReviewerConfig
from workflow_controller.core.hook_decision import HookDecision
from workflow_controller.core.orchestrator import Orchestrator
from workflow_controller.hooks.server import HookServer


async def test_stop_http_uses_background_snapshot_before_reviewer(tmp_path) -> None:
    """Shell and subagent waits bypass review; an empty snapshot reviews again."""
    config = AppConfig(
        project_dir=str(tmp_path),
        hook_server=HookServerConfig(enabled=False),
        reviewer=ReviewerConfig(enabled=True),
    )
    orch = Orchestrator(config, default_project_dir=tmp_path / "stop.db")
    await orch.start()
    getattr(orch, "_cli_to_workflow_controller_session")["claude-1"] = "worker-1"
    calls: list[str] = []

    async def decide_stop(context: str) -> HookDecision:
        calls.append(context)
        return HookDecision("block_with_feedback", "继续完成工作", "unfinished")

    def reviewer_for(_sid: str) -> SimpleNamespace:
        return SimpleNamespace(decide_stop=decide_stop)

    orch.reviewer_for = reviewer_for
    server = HookServer(port=0, on_stop_request=getattr(orch, "_handle_stop_request"))
    try:
        async with TestClient(TestServer(server.app)) as client:
            for task_type in ("shell", "subagent"):
                response = await client.post(
                    "/hooks/stop",
                    json={
                        "session_id": "claude-1",
                        "last_assistant_message": "等待后台任务",
                        "background_tasks": [
                            {"id": "task-1", "type": task_type, "status": "running"}
                        ],
                    },
                )
                assert response.status == 200
                assert await response.json() == {}
            assert calls == []

            response = await client.post(
                "/hooks/stop",
                json={
                    "session_id": "claude-1",
                    "last_assistant_message": "任务仍未完成",
                    "background_tasks": [],
                },
            )
            assert response.status == 200
            assert await response.json() == {"decision": "block", "reason": "继续完成工作"}
            assert len(calls) == 1
    finally:
        await orch.shutdown()
