#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------

"""Use the public harness callback to launch each phase in its own context."""

import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys

from workspace import SKILL_DIRS, load_context, prepare_phase, validate_graph_context

sys.dont_write_bytecode = True
LOGGER = logging.getLogger(__name__)


class HermesProvider:
    name = "hermes"

    def build_command(self, agent, prompt):
        return [self.name, "chat", "-Q", "-q", prompt]


def phase_command(provider, prepared):
    role, prompt = prepared["role"], prepared["prompt"]
    if provider.name == "pi":
        # Only expose the bound phase Skills, never those of a parent project.
        command = ["pi", "-p", "--mode", "json", "--no-session", "--no-skills"]
        if prepared["skills"]:
            command.extend(["--skill", str(Path(prepared["cwd"]) / SKILL_DIRS["pi"])])
        return [*command, prompt]
    if provider.name == "hermes":
        # A phase directory isn't a trusted Git root. Use the bound files even
        # when Hermes cannot discover project skills or sees an ancestor's PM.
        directory = Path(prepared["cwd"]) / SKILL_DIRS["hermes"]
        files = [str(directory / name / "SKILL.md") for name in sorted(prepared["skills"])]
        prompt = ("先读取当前阶段的 AGENTS.md，按该角色执行。需要技能时直接读取下列阶段文件，"
                  "不要按名称从父项目加载。\n" + "\n".join(files) + "\n" + prompt)
    command = provider.build_command(role, prompt)
    if provider.name == "claude" and prepared.get("claude_model"):
        command.extend(["--model", prepared["claude_model"]])
    return command


def main():
    # All arguments after this one belong to the unchanged public harness parser.
    harness = Path(sys.argv.pop(1)).resolve(strict=True)
    sys.path.insert(0, str(harness / "scripts"))
    import orchestrator

    # Register the CLI only in this direct-invoke process.
    orchestrator.PROVIDERS.setdefault("hermes", HermesProvider())
    args = orchestrator.parse_args()
    if args.provider in {"pi", "hermes"} and not args.dry_run and not shutil.which(args.provider):
        raise ValueError(f"找不到 {args.provider} 命令，请在工作流运行环境中安装该客户端并检查 PATH。")
    context = load_context(args.work_dir)
    if context["provider"] != args.provider:
        raise ValueError("provider differs from the frozen run")
    validate_graph_context(args.yaml, args.work_dir, context)
    provider = orchestrator.PROVIDERS.get(args.provider)
    if provider is None:
        raise ValueError(f"unsupported CLI provider: {args.provider}")

    status_path = Path(args.work_dir) / ".workflow/status.json"
    if args.provider == "opencode" and not args.dry_run and not status_path.exists():
        # OpenCode initializes its shared SQLite store on first use. Do that
        # before dispatching concurrent agents so migration cannot consume a task retry.
        result = subprocess.run(
            ["opencode", "session", "list", "--max-count", "1", "--format", "json"],
            cwd=args.work_dir, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        if result.returncode:
            raise ValueError(f"OpenCode session initialization failed: {result.stderr.strip()}")

    def execute(entry, work_dir, session_path):
        prepared = prepare_phase(entry, work_dir, context)
        with open(session_path, "wb") as output:
            result = subprocess.run(
                phase_command(provider, prepared),
                cwd=prepared["cwd"], env={**os.environ, **prepared["env"]},
                stdin=subprocess.DEVNULL if args.provider in {"pi", "hermes"} else None,
                stdout=output, stderr=subprocess.PIPE,
            )
        if result.returncode:
            with open(session_path, "ab") as output:
                output.write(f"\nexit={result.returncode}\n".encode() + result.stderr)
        return ("executed" if entry["_phase"] == "execute" else ""), result.returncode != 0

    return orchestrator.main(task_executor=execute, args=args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as error:
        LOGGER.error("[ops-direct-invoke] %s", error)
        sys.exit(2)
