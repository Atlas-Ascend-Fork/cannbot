#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Launch a CRC workflow with the same backend for the harness and CRC roles."""

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import shlex
import subprocess
import sys


try:
    from scripts.plugin_paths import PLUGIN_ROOT
except ImportError:  # Direct execution places scripts/ on the import path.
    from plugin_paths import PLUGIN_ROOT

from campaign_foundation.agent_runner import PROVIDERS, WORKFLOW_PROVIDER_ENV


def _bash_permissions(interpreters, scripts):
    items = []
    for python in interpreters:
        for script in scripts:
            for path in (shlex.quote(str(script)), f'"{script}"'):
                items.append(f"Bash({python} {path} *)")
    return items


def run_claude_workflow(orchestrator_path, workflow_args):
    orchestrator_path = Path(orchestrator_path).resolve(strict=True)
    harness = orchestrator_path.parent
    sys.path.insert(0, str(harness))
    spec = spec_from_file_location("crc_workflow_orchestrator", orchestrator_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load workflow orchestrator: {orchestrator_path}")
    orchestrator = module_from_spec(spec)
    spec.loader.exec_module(orchestrator)
    sys.argv = [str(orchestrator_path), *workflow_args]

    scripts = (
        PLUGIN_ROOT / "scripts" / "run_optimization.py",
        harness / "verdict_pass.py",
        harness / "verdict_fail.py",
    )
    interpreters = dict.fromkeys(("python", "python3", shlex.quote(sys.executable)))
    permissions = _bash_permissions(interpreters, scripts)
    env = {**os.environ, WORKFLOW_PROVIDER_ENV: "claude"}
    env.pop("CLAUDECODE", None)

    def execute(entry, work_dir, session_path):
        command = [
            "claude",
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--permission-mode",
            "acceptEdits",
            "--agent",
            entry["agent"],
            "--allowedTools",
            *permissions,
        ]
        with open(session_path, "wb") as output:
            result = subprocess.run(
                command,
                input=entry["prompt"].encode(),
                cwd=work_dir,
                env={**env, "PWD": str(Path(work_dir).resolve())},
                stdout=output,
                stderr=subprocess.PIPE,
            )
            if result.returncode:
                output.write(f"\nexit={result.returncode}\n".encode() + result.stderr)
        return (
            "executed" if entry["_phase"] == "execute" else ""
        ), result.returncode != 0

    return orchestrator.main(task_executor=execute, args=orchestrator.parse_args())


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Pass --yaml, --work-dir and other workflow options to the orchestrator.",
        allow_abbrev=False,
    )
    parser.add_argument("--orchestrator", required=True, help="path to orchestrator.py")
    parser.add_argument("--provider", choices=PROVIDERS, required=True)
    args, workflow_args = parser.parse_known_args()
    workflow_args = ["--provider", args.provider, *workflow_args]
    if args.provider == "claude":
        return run_claude_workflow(args.orchestrator, workflow_args)
    env = {**os.environ, WORKFLOW_PROVIDER_ENV: args.provider}
    return subprocess.run(
        [sys.executable, args.orchestrator, *workflow_args], env=env
    ).returncode


if __name__ == "__main__":
    sys.exit(main())
