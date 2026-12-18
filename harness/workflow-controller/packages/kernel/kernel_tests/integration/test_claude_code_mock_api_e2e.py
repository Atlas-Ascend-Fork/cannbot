# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""E2E: real Claude Code CLI with a loopback Anthropic Messages API."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from workflow_controller.config.settings import SessionConfig
from workflow_controller.session.session import Session

from ._e2e_providers import anthropic_rotator
from ._mock_model_api import CapturedRequest, MockModelAPI

if TYPE_CHECKING:
    from pathlib import Path

requires_real_claude = pytest.mark.skipif(
    shutil.which("claude") is None,
    reason="claude CLI not found in PATH",
)

_PROMPT = "Reply exactly OK"


def _has_exact_user_prompt(request: CapturedRequest, prompt: str) -> bool:
    """Return whether a Messages request contains the exact user prompt."""
    for message in request.body.get("messages", []):
        content = message.get("content")
        if content == prompt:
            return True
        if isinstance(content, list) and any(
            part.get("text") == prompt for part in content if isinstance(part, dict)
        ):
            return True
    return False


def _worker_session(tmp_path: Path) -> Session:
    """Build a single Claude CLI worker bound to the isolated workspace."""
    return Session(
        name="claude-worker",
        role="worker",
        config=SessionConfig(
            name="claude-worker",
            runtime="claude_cli",
            cwd=str(tmp_path),
            model="claude-sonnet-4-5",
            provider_index=0,
        ),
    )


@requires_real_claude
@pytest.mark.e2e
@pytest.mark.live_llm
async def test_real_claude_code_with_mock_api_streams_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code runs through Session, provider injection, CLI, API, and events."""
    monkeypatch.delenv("WORKFLOW_CONTROLLER_DRIVER", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude"))

    with MockModelAPI() as mock_api:
        session = _worker_session(tmp_path)
        session.set_auth_rotator(anthropic_rotator(tmp_path, mock_api.root_url))
        events = [event async for event in session.query(_PROMPT)]

    event_types = [event.event_type.value for event in events]
    assert "error" not in event_types
    assert event_types[0] == "iteration_start"
    assert event_types[-1] == "iteration_end"
    assert "assistant_message" in event_types
    assert "step_finish" in event_types

    assistant_events = [event for event in events if event.event_type.value == "assistant_message"]
    content = assistant_events[0].data["content"]
    assert content[0]["text"] == "OK"

    step_finish_events = [event for event in events if event.event_type.value == "step_finish"]
    context_usage = step_finish_events[0].data["context_usage"]
    assert context_usage["input_tokens"] == 3
    assert context_usage["output_tokens"] == 2

    requests = [
        request
        for request in mock_api.requests
        if request.path == "/v1/messages" and _has_exact_user_prompt(request, _PROMPT)
    ]
    assert requests
    request = requests[0]
    assert request.path == "/v1/messages"
    assert "sk-ant-api03-mock000000000000000000000000000000000000000000" in (
        request.headers.get("x-api-key", ""),
        request.headers.get("authorization", ""),
    )
    assert request.body["model"] == "claude-sonnet-4-5"
