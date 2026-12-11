#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
"""插件测试夹具：复制插件目录并安装可控制的假 skill 脚本。

hooks 依赖 cannbot-skills 里的 state_ops.py / wm_ops.py / transcript_audit.py。
为了让 UT 只验证本插件的 hook 逻辑，这里在沙箱内提供行为可控的同名脚本。
"""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from runtime import BASH  # noqa: E402


PLUGIN_NAME = "ascendc-ops-perf-evolution"
PLUGIN_SRC = Path(__file__).resolve().parents[2]

FAKE_STATE_OPS = """#!/usr/bin/env python3
import json
import os
import sys


def find_evo_dir(start=None):
    cur = os.path.abspath(start or os.getcwd())
    while True:
        if os.path.isfile(os.path.join(cur, "state.json")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def _option(argv, name):
    if name in argv:
        index = argv.index(name)
        if index + 1 < len(argv):
            return argv[index + 1]
    return ""


def main(argv):
    action = argv[0] if argv else ""
    if action == "validate":
        evo_dir = _option(argv, "--evo-dir")
        issues_file = os.path.join(evo_dir, ".fake_validate_issues")
        issues = []
        if os.path.isfile(issues_file):
            with open(issues_file, encoding="utf-8") as handle:
                issues = [line.strip() for line in handle if line.strip()]
        for issue in issues:
            sys.stderr.write("  - " + issue + "\\n")
        return 1 if issues else 0
    if action in ("infer", "write-partial"):
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
"""

FAKE_WM_OPS = """#!/usr/bin/env python3
import json
import os
import sys


def main(argv):
    if argv and argv[0] == "validate-diagnosis":
        count = int(os.environ.get("FAKE_DIAG_ISSUES", "0"))
        sys.stdout.write(json.dumps({"issues_count": count}) + "\\n")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
"""

FAKE_TRANSCRIPT_AUDIT = """#!/usr/bin/env python3
import os
import sys


def main(argv):
    action = argv[0] if argv else ""
    if action in ("audit-partial", "audit-subagent"):
        message = os.environ.get("FAKE_AUDIT_OUT", "")
        if message:
            sys.stderr.write(message + "\\n")
        return int(os.environ.get("FAKE_AUDIT_RC", "0"))
    if action == "list-calls":
        calls = os.environ.get("FAKE_LIST_CALLS", "")
        if calls:
            sys.stdout.write(calls + "\\n")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
"""


class PluginSandbox:
    """每个用例一份插件副本 + 假 skills + 独立 HOME/项目目录。"""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="t2a-evo-"))
        self.plugin = self.root / "plugins-community" / PLUGIN_NAME
        shutil.copytree(
            PLUGIN_SRC,
            self.plugin,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests"),
        )
        self.skill_scripts = (
            self.root
            / "community"
            / "ops"
            / "ascendc-evolution-world-model"
            / "scripts"
        )
        self.skill_scripts.mkdir(parents=True)
        self._install_fake_skills()
        self.project = self.root / "project"
        self.project.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()

    # ── properties ──────────────────────────────────────────
    @property
    def env(self):
        env = os.environ.copy()
        env["CLAUDE_PLUGIN_ROOT"] = str(self.plugin)
        env["CLAUDE_PROJECT_DIR"] = str(self.project)
        env["HOME"] = str(self.home)
        env.pop("LINGXI_LOOP_HOOK_DISABLE", None)
        return env

    @property
    def hooks(self):
        return self.plugin / "hooks"

    # ── static helpers ──────────────────────────────────────
    @staticmethod
    def write_json(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # ── lifecycle ───────────────────────────────────────────
    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    # ── fixtures ────────────────────────────────────────────
    def make_evo(self, name="evo", state=None, world_model=None):
        evo = self.root / name
        evo.mkdir(parents=True, exist_ok=True)
        self.write_json(evo / "state.json", state if state is not None else {})
        if world_model is not None:
            self.write_json(evo / "world_model.json", world_model)
        return evo

    def add_transcript(self, name="subagent.jsonl", meta=None):
        path = self.root / name
        path.write_text("{}\n", encoding="utf-8")
        if meta is not None:
            Path(str(path).replace(".jsonl", ".meta.json")).write_text(
                json.dumps(meta), encoding="utf-8"
            )
        return path

    # ── runners ─────────────────────────────────────────────
    def run_hook(self, hook_name, payload=None, cwd=None, extra_env=None):
        env = self.env
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [BASH, str(self.hooks / hook_name)],
            input=json.dumps(payload if payload is not None else {}),
            capture_output=True,
            text=True,
            env=env,
            cwd=str(cwd) if cwd else str(self.root),
            timeout=60,
            shell=False,
        )

    def run_hook_raw(self, hook_name, stdin_text, cwd=None, extra_env=None):
        env = self.env
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [BASH, str(self.hooks / hook_name)],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(cwd) if cwd else str(self.root),
            timeout=60,
            shell=False,
        )

    def run_bash(self, script, cwd=None, extra_env=None, stdin_text=""):
        env = self.env
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [BASH, "-c", script],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=env,
            cwd=str(cwd) if cwd else str(self.root),
            timeout=60,
            shell=False,
        )

    # ── internals ───────────────────────────────────────────
    def _install_fake_skills(self):
        for name, content in (
            ("state_ops.py", FAKE_STATE_OPS),
            ("wm_ops.py", FAKE_WM_OPS),
            ("transcript_audit.py", FAKE_TRANSCRIPT_AUDIT),
        ):
            path = self.skill_scripts / name
            path.write_text(content, encoding="utf-8")
