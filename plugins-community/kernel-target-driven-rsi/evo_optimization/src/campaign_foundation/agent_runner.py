# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Launch CRC roles with the selected coding agent CLI and record their usage."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from .codex_runner import MAX_ATTEMPTS, STARTUP_TIMEOUT_S, run_codex
from .process import CommandFailed, CommandTimedOut, ProcessRunner


PROVIDERS = ("codex", "claude", "opencode")
WORKFLOW_PROVIDER_ENV = "CANNBOT_WORKFLOW_PROVIDER"
OPENCODE_IDLE_TIMEOUT_S = 360


@dataclass(frozen=True)
class AgentBackend:
    provider: str
    executable: str
    model: str | None = None


def add_agent_arguments(parser):
    parser.add_argument(
        "--agent-provider",
        choices=PROVIDERS,
        help="CRC role CLI (defaults to the CRC workflow launcher provider or codex)",
    )
    executable = parser.add_mutually_exclusive_group()
    executable.add_argument(
        "--agent-executable", help="override the selected provider's executable"
    )
    executable.add_argument(
        "--codex",
        help="legacy shorthand for --agent-provider codex --agent-executable PATH",
    )
    parser.add_argument(
        "--agent-model", help="override the role model for the selected provider"
    )


def agent_backend(parser, args):
    if args.codex is not None and args.agent_provider not in (None, "codex"):
        parser.error("--codex requires the codex agent provider")
    provider = args.agent_provider or ("codex" if args.codex is not None else None)
    if provider is None:
        workflow_provider = os.getenv(WORKFLOW_PROVIDER_ENV)
        provider = workflow_provider if workflow_provider in PROVIDERS else "codex"
    return AgentBackend(
        provider, args.agent_executable or args.codex or provider, args.agent_model
    )


def _events(path):
    with path.open(encoding="utf-8", errors="replace") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                yield event


def _usage(input_tokens, output_tokens, *, cache_read=0, cache_write=0, reasoning=0):
    counts = (input_tokens, output_tokens, cache_read, cache_write, reasoning)
    if all(type(count) is int and count >= 0 for count in counts):
        return {
            "input_tokens": input_tokens + cache_read + cache_write,
            "output_tokens": output_tokens + reasoning,
            "cached_input_tokens": cache_read,
        }
    return None


def read_role_usage(logdir):
    recorded = logdir / "agent_usage.json"
    if recorded.is_file():
        return json.loads(recorded.read_text(encoding="utf-8"))
    return next(
        (
            event.get("usage")
            for event in reversed(list(_events(logdir / "codex_events.jsonl")))
            if event.get("type") == "turn.completed"
        ),
        None,
    )


def _claude_usage(events, logdir):
    result = next(
        (event for event in reversed(events) if event.get("type") == "result"), None
    )
    if result is None or result.get("is_error") or result.get("subtype") != "success":
        raise RuntimeError(
            f"Claude Code role failed or returned no result; logs: {logdir}"
        )
    tokens = result.get("usage")
    if not isinstance(tokens, dict):
        return None
    return _usage(
        tokens.get("input_tokens"),
        tokens.get("output_tokens"),
        cache_read=tokens.get("cache_read_input_tokens", 0),
        cache_write=tokens.get("cache_creation_input_tokens", 0),
    )


def _opencode_tokens(tokens):
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache", {})
    if not isinstance(cache, dict):
        return None
    return _usage(
        tokens.get("input"),
        tokens.get("output"),
        cache_read=cache.get("read", 0),
        cache_write=cache.get("write", 0),
        reasoning=tokens.get("reasoning", 0),
    )


def _opencode_result(steps):
    if not steps or not all(isinstance(step, dict) for step in steps):
        return False, None
    if steps[-1].get("reason") != "stop":
        return False, None
    total = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0}
    for step in steps:
        usage = _opencode_tokens(step.get("tokens"))
        if usage is None:
            return True, None
        for key in total:
            total[key] += usage[key]
    return True, total


def _completed_steps(data):
    items = []
    for message in data["messages"]:
        for part in message.get("parts", []):
            if part.get("type") != "step-finish":
                continue
            items.append(part)
    return items


def _export_opencode_result(
    runner, executable, stage, workspace, session, deadline, env
):
    # Some OpenCode releases exit before the final step_finish reaches stdout.
    # Read all steps from the saved session to avoid counting earlier steps twice.
    try:
        version = subprocess.run(
            [executable, "--version"],
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=min(10, max(0, deadline - time.monotonic())),
        ).stdout.strip()
        major = re.fullmatch(r"(?:opencode\s+)?v?(\d+)\.\d+\.\d+.*", version)
        remaining = deadline - time.monotonic()
        if major is None or remaining <= 0:
            return False, None
        export = ["export"] if major[1] == "1" else ["session", "export"]
        logs = runner.run(
            f"{stage}_export",
            [executable, *export, session],
            workspace,
            min(30, remaining),
            env=env,
        )
        data = json.loads((logs / "stdout.log").read_text(encoding="utf-8"))
        if major[1] != "1":
            if data["info"].get("outcome") != "succeeded":
                return False, None
            return _opencode_result(
                [
                    {"reason": message.get("finish"), "tokens": message.get("tokens")}
                    for message in data["messages"]
                    if message.get("type") == "assistant"
                ]
            )
        return _opencode_result(_completed_steps(data))
    except (
        CommandFailed,
        CommandTimedOut,
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        return False, None


def _run_opencode(runner, stage, command, workspace, prompt, deadline, env):
    def started(logdir):
        # A session in the stream may still be running on the OpenCode service.
        # Retry only when the CLI never published a session.
        return any(event.get("sessionID") for event in _events(logdir / "stdout.log"))

    for attempt in range(MAX_ATTEMPTS):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"{stage} exceeded its time budget")
        try:
            return runner.run(
                stage,
                command,
                workspace,
                remaining,
                prompt=prompt,
                env=env,
                startup_timeout=min(STARTUP_TIMEOUT_S, remaining / MAX_ATTEMPTS),
                startup_progress=started,
                idle_timeout=OPENCODE_IDLE_TIMEOUT_S,
            )
        except CommandTimedOut as exc:
            if not exc.startup or started(exc.logdir) or attempt == MAX_ATTEMPTS - 1:
                raise
            (exc.logdir / "retry.json").write_text(
                json.dumps(
                    {
                        "attempt": attempt + 1,
                        "reason": "OpenCode published no session before the startup timeout",
                    }
                ),
                encoding="utf-8",
            )
            time.sleep(min(2**attempt, max(0, deadline - time.monotonic()) / 4))


def _role_command(backend, workspace):
    resolved = shutil.which(backend.executable)
    if resolved is None:
        raise FileNotFoundError(
            f"{backend.provider} executable not found: {backend.executable}"
        )
    resolved = str(Path(resolved).absolute())
    env = {**os.environ, "PWD": str(Path(workspace).resolve())}
    if backend.provider == "claude":
        # Claude Code rejects a nested invocation when this session marker is inherited.
        env.pop("CLAUDECODE", None)
        flags = [
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "acceptEdits",
        ]
    else:
        flags = ["run", "--format", "json", "--auto", "--thinking"]
    if backend.model:
        flags.extend(("--model", backend.model))

    return resolved, env, flags


def _opencode_session(events, logdir):
    if any(event.get("type") == "error" for event in events):
        raise RuntimeError(f"OpenCode role returned an error; logs: {logdir}")
    session = next(
        (event.get("sessionID") for event in events if event.get("sessionID")), None
    )
    steps = [
        event.get("part") or {}
        for event in events
        if event.get("type") == "step_finish"
    ]
    if not session:
        raise RuntimeError(f"OpenCode role returned no session events; logs: {logdir}")
    completed, usage = _opencode_result(steps)
    return session, completed, usage


def run_role(campaign, executable, stage, workspace, prompt, timeout):
    backend = campaign.agent_backend or AgentBackend("codex", executable)
    if backend.provider == "codex":
        return run_codex(
            campaign,
            backend.executable,
            backend.model or campaign.config.codex_model,
            stage,
            workspace,
            prompt,
            timeout,
        )
    resolved, env, flags = _role_command(backend, workspace)
    runner = ProcessRunner(campaign)
    deadline = time.monotonic() + timeout
    command = [resolved, *flags]
    if backend.provider == "opencode":
        logdir = _run_opencode(runner, stage, command, workspace, prompt, deadline, env)
    else:
        logdir = runner.run(stage, command, workspace, timeout, prompt=prompt, env=env)
    events = list(_events(logdir / "stdout.log"))
    if backend.provider == "claude":
        usage = _claude_usage(events, logdir)
    else:
        session, completed, usage = _opencode_session(events, logdir)
        if usage is None:
            exported, exported_usage = _export_opencode_result(
                runner, resolved, stage, workspace, session, deadline, env
            )
            completed = completed or exported
            usage = exported_usage
        if not completed:
            raise RuntimeError(
                f"OpenCode role did not complete; session: {session}; logs: {logdir}"
            )
    (logdir / "agent_usage.json").write_text(json.dumps(usage), encoding="utf-8")
    return logdir
