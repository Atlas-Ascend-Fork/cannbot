# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Launch Codex roles and retry transient failures before agent work begins."""

import json
from pathlib import Path
import shutil
import time

from .process import CommandFailed, CommandTimedOut, ProcessRunner


MAX_ATTEMPTS = 4  # Initial call plus three retries.
STARTUP_TIMEOUT_S = 180


def _events(logdir):
    events = []
    for line in (logdir / "stdout.log").read_text().splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            return None
    return events


def _has_agent_work(logdir):
    events = _events(logdir)
    return events is None or any(
        event.get("type") == "turn.completed"
        or event.get("type") == "item.started"
        or (
            event.get("type") == "item.completed"
            and event.get("item", {}).get("type") != "error"
        )
        for event in events
    )


def _retryable_transport_failure(logdir):
    events = _events(logdir)
    if not events or events[-1].get("type") != "turn.failed" or _has_agent_work(logdir):
        return False
    message = events[-1].get("error", {}).get("message", "").lower()
    return any(
        term in message for term in ("timed out", "transport", "connection", "routing")
    )


def _codex_command(executable, campaign, model, workspace):
    resolved = shutil.which(executable)
    if resolved is None:
        raise FileNotFoundError(f"Codex executable not found: {executable}")
    settings = campaign.agent_settings.data if campaign.agent_settings else {}
    command = [
        str(Path(resolved).absolute()),
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--sandbox",
        "danger-full-access",
        *(["-m", model] if model else []),
        "-c",
        f"tool_output_token_limit={settings.get('tool_output_token_limit', 32768)}",
        "-C",
        str(workspace),
        "-",
    ]
    return command


def run_codex(campaign, executable, model, stage, workspace, prompt, timeout):
    command = _codex_command(executable, campaign, model, workspace)
    deadline = time.monotonic() + timeout
    for attempt in range(MAX_ATTEMPTS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{stage} exceeded its time budget")
        try:
            logdir = ProcessRunner(campaign).run(
                stage,
                command,
                workspace,
                remaining,
                prompt=prompt,
                startup_timeout=min(STARTUP_TIMEOUT_S, remaining / 4),
                startup_progress=_has_agent_work,
            )
        except (CommandFailed, CommandTimedOut) as exc:
            shutil.copy2(exc.logdir / "stdout.log", exc.logdir / "codex_events.jsonl")
            retryable = (
                exc.startup and not _has_agent_work(exc.logdir)
                if isinstance(exc, CommandTimedOut)
                else _retryable_transport_failure(exc.logdir)
            )
            if attempt == MAX_ATTEMPTS - 1 or not retryable:
                raise
            available = deadline - time.monotonic()
            if available <= 0:
                raise
            delay = min(2**attempt, available / (MAX_ATTEMPTS - attempt))
            reason = (
                "Codex made no progress before startup timeout"
                if isinstance(exc, CommandTimedOut)
                else "transient Codex transport failure before agent work"
            )
            (exc.logdir / "retry.json").write_text(
                json.dumps(
                    {
                        "attempt": attempt + 1,
                        "max_attempts": MAX_ATTEMPTS,
                        "next_attempt": attempt + 2,
                        "delay_s": delay,
                        "reason": reason,
                    },
                    indent=2,
                )
            )
            time.sleep(delay)
            continue
        shutil.copy2(logdir / "stdout.log", logdir / "codex_events.jsonl")
        return logdir
