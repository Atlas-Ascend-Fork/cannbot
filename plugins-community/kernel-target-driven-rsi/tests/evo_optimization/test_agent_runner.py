# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import argparse
import json
from pathlib import Path
import subprocess
import sys

import pytest

from campaign_foundation.agent_runner import (
    AgentBackend,
    WORKFLOW_PROVIDER_ENV,
    add_agent_arguments,
    agent_backend,
    read_role_usage,
    run_role,
)
from campaign_foundation.process import CommandTimedOut
from campaign_foundation.state import Campaign
from test_foundation import source_fixture


def test_provider_selection(monkeypatch):
    parser = argparse.ArgumentParser()
    add_agent_arguments(parser)
    monkeypatch.delenv(WORKFLOW_PROVIDER_ENV, raising=False)
    assert agent_backend(parser, parser.parse_args([])) == AgentBackend(
        "codex", "codex"
    )
    monkeypatch.setenv(WORKFLOW_PROVIDER_ENV, "opencode")
    assert agent_backend(parser, parser.parse_args([])) == AgentBackend(
        "opencode", "opencode"
    )
    assert agent_backend(
        parser, parser.parse_args(["--agent-provider", "claude"])
    ) == AgentBackend("claude", "claude")
    assert agent_backend(
        parser, parser.parse_args(["--codex", "/bin/custom"])
    ) == AgentBackend("codex", "/bin/custom")

    def reject_option(message):
        raise argparse.ArgumentError(None, message)

    monkeypatch.setattr(parser, "error", reject_option)
    with pytest.raises(
        argparse.ArgumentError, match="--codex requires the codex agent provider"
    ):
        agent_backend(
            parser,
            parser.parse_args(["--agent-provider", "claude", "--codex", "/bin/custom"]),
        )


@pytest.mark.parametrize("provider", ["codex", "opencode"])
def test_workflow_launcher_sets_provider(tmp_path, monkeypatch, provider):
    launcher = Path(__file__).resolve().parents[2] / "scripts" / "run_workflow.py"
    orchestrator = tmp_path / "orchestrator.py"
    orchestrator.write_text(
        "import json, os, sys\n"
        f"print(json.dumps([sys.argv[1:], os.environ[{WORKFLOW_PROVIDER_ENV!r}]]))\n"
        "raise SystemExit(7)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(WORKFLOW_PROVIDER_ENV, "stale")
    workflow_args = ["--yaml", "workflow.yaml", "--work-dir", "run dir", "--dry-run"]

    result = subprocess.run(
        [
            sys.executable,
            str(launcher),
            "--orchestrator",
            str(orchestrator),
            "--provider",
            provider,
            *workflow_args,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 7, result.stderr
    assert json.loads(result.stdout) == [
        ["--provider", provider, *workflow_args],
        provider,
    ]


def test_claude_workflow_uses_scoped_permissions(tmp_path, monkeypatch):
    launcher = Path(__file__).resolve().parents[2] / "scripts" / "run_workflow.py"
    harness = tmp_path / "orchestrator.py"
    harness.write_text(
        "import sys\n"
        "def parse_args(): return sys.argv[1:]\n"
        "def main(*, task_executor, args):\n"
        "    assert args == ['--provider', 'claude', '--work-dir', '.']\n"
        "    for phase, result in [('execute', 'executed'), ('verify', '')]:\n"
        "        entry = {'_phase': phase, 'agent': phase, 'prompt': 'task prompt'}\n"
        "        assert task_executor(entry, '.', phase + '.jsonl') == (result, False)\n"
        "    return 0\n"
    )
    fake = tmp_path / "claude"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "assert 'CLAUDECODE' not in os.environ\n"
        "assert os.environ['CANNBOT_WORKFLOW_PROVIDER'] == 'claude'\n"
        "assert '--dangerously-skip-permissions' not in sys.argv\n"
        "assert sys.argv[sys.argv.index('--permission-mode')+1] == 'acceptEdits'\n"
        "rules = sys.argv[sys.argv.index('--allowedTools')+1:]\n"
        "assert any(rule.endswith('/run_optimization.py *)') for rule in rules)\n"
        "assert any(rule.endswith('/verdict_pass.py *)') for rule in rules)\n"
        "assert sys.stdin.read() == 'task prompt'\n"
        "print(sys.argv[sys.argv.index('--agent')+1])\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv(WORKFLOW_PROVIDER_ENV, "codex")
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    result = subprocess.run(
        [
            sys.executable,
            str(launcher),
            "--orchestrator",
            str(harness),
            "--provider",
            "claude",
            "--work-dir",
            ".",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "execute.jsonl").read_text().strip() == "execute"
    assert (tmp_path / "verify.jsonl").read_text().strip() == "verify"


def _role_provider_protocol(provider):
    if provider == "claude":
        events = [
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "usage": {
                    "input_tokens": 11,
                    "output_tokens": 7,
                    "cache_creation_input_tokens": 5,
                    "cache_read_input_tokens": 3,
                },
            },
        ]
        command = [
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "acceptEdits",
        ]
    else:
        events = [
            {
                "type": "step_finish",
                "sessionID": "ses_test",
                "part": {
                    "reason": "tool-calls",
                    "tokens": {"input": 11, "output": 4, "cache": {"read": 5}},
                },
            },
            {
                "type": "step_finish",
                "sessionID": "ses_test",
                "part": {
                    "reason": "stop",
                    "tokens": {
                        "input": 2,
                        "output": 1,
                        "reasoning": 2,
                        "cache": {"write": 1},
                    },
                },
            },
        ]
        command = ["run", "--format", "json", "--auto", "--thinking"]
    return events, command


def _write_fake_role_provider(provider, fake):
    events, command = _role_provider_protocol(provider)
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        f"assert sys.argv[1:] == {command + ['--model', 'test-model']!r}\n"
        f"assert {provider!r} != 'claude' or 'CLAUDECODE' not in os.environ\n"
        "assert os.environ['PWD'] == os.getcwd()\n"
        "Path('role-output').write_text(sys.stdin.read())\n"
        f"for event in {events!r}: print(json.dumps(event))\n"
    )
    fake.chmod(0o755)


@pytest.mark.parametrize("provider", ["claude", "opencode"])
def test_role_process_and_usage(tmp_path, monkeypatch, provider):
    monkeypatch.setenv("CLAUDECODE", "1")
    fake = tmp_path / provider
    _write_fake_role_provider(provider, fake)
    campaign = Campaign(
        tmp_path / "run",
        source_fixture(tmp_path),
        agent_backend=AgentBackend(provider, str(fake), "test-model"),
    )
    prompt = "First line\nSecond line"
    logdir = run_role(campaign, "codex", "codex_candidate", tmp_path, prompt, 5)
    assert (tmp_path / "role-output").read_text() == prompt
    assert (logdir / "prompt.txt").read_text() == prompt
    assert read_role_usage(logdir) == {
        "input_tokens": 19,
        "output_tokens": 7,
        "cached_input_tokens": 3 if provider == "claude" else 5,
    }


@pytest.mark.parametrize("major", [1, 2])
def test_opencode_recovers_usage_from_export(tmp_path, major):
    fake = tmp_path / "opencode"
    tokens = {"input": 3, "output": 4, "reasoning": 1, "cache": {"read": 2}}
    step = {"type": "step-finish", "reason": "stop", "tokens": tokens}
    exported = (
        {"messages": [{"parts": [step]}]}
        if major == 1
        else {
            "info": {"outcome": "succeeded", "tokens": {"input": 20, "output": 10}},
            "messages": [{"type": "assistant", "finish": "stop", "tokens": tokens}],
        }
    )
    export = ["export"] if major == 1 else ["session", "export"]
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        f"if args == ['--version']: print('opencode v{major}.0.1')\n"
        f"elif args == {export + ['ses_test']!r}: print(json.dumps({exported!r}))\n"
        "else:\n"
        "    sys.stdin.read()\n"
        "    print(json.dumps({'type': 'text', 'sessionID': 'ses_test'}))\n"
    )
    fake.chmod(0o755)
    campaign = Campaign(
        tmp_path / "run",
        source_fixture(tmp_path),
        agent_backend=AgentBackend("opencode", str(fake)),
    )
    logdir = run_role(campaign, "codex", "codex_candidate", tmp_path, "prompt", 5)
    assert read_role_usage(logdir) == {
        "input_tokens": 5,
        "output_tokens": 5,
        "cached_input_tokens": 2,
    }


@pytest.mark.parametrize(
    ("provider", "event"),
    [
        ("claude", {"type": "result", "subtype": "success", "is_error": True}),
        ("opencode", {"type": "error", "sessionID": "ses_test"}),
    ],
)
def test_role_rejects_provider_error_with_zero_exit_status(tmp_path, provider, event):
    executable = tmp_path / provider
    executable.write_text(f"#!{sys.executable}\nprint({json.dumps(event)!r})\n")
    executable.chmod(0o755)
    campaign = Campaign(
        tmp_path / "run",
        source_fixture(tmp_path),
        agent_backend=AgentBackend(provider, str(executable)),
    )
    with pytest.raises(RuntimeError, match="role .*error|role failed"):
        run_role(campaign, "codex", "codex_candidate", tmp_path, "prompt", 5)


def test_opencode_retries_only_before_session_start(tmp_path, monkeypatch):
    monkeypatch.setattr("campaign_foundation.agent_runner.STARTUP_TIMEOUT_S", 0.3)
    fake = tmp_path / "opencode"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        "from pathlib import Path\n"
        "assert sys.stdin.read() == 'prompt'\n"
        "attempt = Path('attempted')\n"
        "if not attempt.exists():\n"
        "    attempt.touch()\n"
        "    time.sleep(60)\n"
        "print(json.dumps({'type': 'step_finish', 'sessionID': 'session', 'part':\n"
        "    {'reason': 'stop', 'tokens': {'input': 2, 'output': 3}}}))\n"
    )
    fake.chmod(0o755)
    campaign = Campaign(
        tmp_path / "run",
        source_fixture(tmp_path),
        agent_backend=AgentBackend("opencode", str(fake)),
    )
    logdir = run_role(campaign, "codex", "codex_candidate", tmp_path, "prompt", 8)
    assert read_role_usage(logdir)["output_tokens"] == 3
    assert len(list((campaign.root / "commands").glob("*/retry.json"))) == 1
    assert campaign.active_process() is None


def test_opencode_idle_session_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr("campaign_foundation.agent_runner.STARTUP_TIMEOUT_S", 0.3)
    monkeypatch.setattr("campaign_foundation.agent_runner.OPENCODE_IDLE_TIMEOUT_S", 0.8)
    fake = tmp_path / "opencode"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import time\n"
        'print(\'{"type":"step_start","sessionID":"ses_test"}\', flush=True)\n'
        "time.sleep(60)\n"
    )
    fake.chmod(0o755)
    campaign = Campaign(
        tmp_path / "run",
        source_fixture(tmp_path),
        agent_backend=AgentBackend("opencode", str(fake)),
    )
    with pytest.raises(CommandTimedOut, match="waiting for output"):
        run_role(campaign, "codex", "codex_candidate", tmp_path, "prompt", 8)
    assert len(list((campaign.root / "commands").glob("*/command.json"))) == 1
    assert campaign.active_process() is None


def test_opencode_rejects_incomplete_zero_exit_status(tmp_path):
    fake = tmp_path / "opencode"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[1:] == ['--version']: print('2.4.3')\n"
        'elif sys.argv[1] == \'session\': print(\'{"info": {"outcome": "failed"}}\')\n'
        'else: print(\'{"type":"step_start","sessionID":"ses_test"}\')\n'
    )
    fake.chmod(0o755)
    campaign = Campaign(
        tmp_path / "run",
        source_fixture(tmp_path),
        agent_backend=AgentBackend("opencode", str(fake)),
    )
    with pytest.raises(RuntimeError, match="did not complete; session: ses_test"):
        run_role(campaign, "codex", "codex_candidate", tmp_path, "prompt", 5)
