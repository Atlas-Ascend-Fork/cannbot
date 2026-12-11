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
"""launch_evo_session.sh 的 UT：参数校验 + 会话环境注入 + 前后台启动。

覆盖：
  * 功能：默认/覆盖 device/model/round/variant；prompt 策略签名注入；事件日志创建；
    后台 run.pid/run.log；前台 exec 与退出码透传；
  * 异常：缺必需参数、prompt/workdir 不存在、非法 UUID、未知参数、选项缺值；
  * 边界：空 prompt、多段 sig 取第一段、路径含空格、默认 round/variant、env 非法 UUID。

运行：python3 tests/scripts/test_launch_evo_session.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


TESTS = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = TESTS.parent
LAUNCHER = PLUGIN_ROOT / "scripts" / "launch_evo_session.sh"
BASH = shutil.which("bash") or "/bin/bash"

FAKE_CLAUDE = """#!/bin/bash
tmp="${FAKE_CLAUDE_OUT}.tmp.$$"
{
  printf 'ARG:%s\\n' "$@"
  env | grep -E '^(CANNBOT_|ASCEND_RT_VISIBLE_DEVICES=|CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=)' | sort
} > "$tmp"
mv "$tmp" "$FAKE_CLAUDE_OUT"
exit "${FAKE_CLAUDE_RC:-0}"
"""


class LaunchEvoSessionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="t2a-evo-launch-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.workdir = self.root / "work"
        self.workdir.mkdir()
        self.evo = self.root / "evo"
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_text("optimize attention P1 P2\n", encoding="utf-8")
        self.fake = self.root / "bin" / "fake-claude"
        self.fake.parent.mkdir()
        self.fake.write_text(FAKE_CLAUDE, encoding="utf-8")
        self.fake.chmod(0o755)
        self.fake_out = self.root / "fake_claude.txt"

    # -- helpers --
    def base_args(self, *extra):
        return [
            "--workdir",
            str(self.workdir),
            "--prompt",
            str(self.prompt),
            "--evo-dir",
            str(self.evo),
            *extra,
        ]

    def run_launcher(self, *args, extra_env=None):
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(self.home),
                "CLAUDE_BIN": str(self.fake),
                "FAKE_CLAUDE_OUT": str(self.fake_out),
            }
        )
        for key in (
            "CANNBOT_STRATEGY_SIG",
            "CANNBOT_KNOWLEDGE_EVENT_LOG",
            "CANNBOT_SESSION_ID",
            "CANNBOT_EVO_ROUND",
            "CANNBOT_EVO_VARIANT",
            "CANNBOT_AGENT_ROLE",
            "ASCEND_RT_VISIBLE_DEVICES",
            "EVO_MODEL",
        ):
            env.pop(key, None)
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [BASH, str(LAUNCHER), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            shell=False,
        )

    def wait_for(self, path, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if path.exists():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {path}")

    def fake_lines(self):
        self.wait_for(self.fake_out)
        return self.fake_out.read_text(encoding="utf-8").splitlines()

    def fake_args(self):
        args = []
        for line in self.fake_lines():
            if line.startswith("ARG:"):
                args.append(line[4:])
        return args

    def fake_env(self):
        values = {}
        for line in self.fake_lines():
            if line.startswith("ARG:") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key] = value
        return values

    def install_sig_helper(self, output="P1,P2"):
        helper = (
            self.workdir
            / ".claude"
            / "skills"
            / "ascendc-evolution-strategies"
            / "scripts"
            / "knowledge_sig.py"
        )
        helper.parent.mkdir(parents=True)
        source = (
            "import sys\n"
            "\n"
            "expected = ['ids', '--prompt', {prompt!r}]\n"
            "if sys.argv[1:] != expected:\n"
            "    sys.stderr.write('unexpected args: %r\\n' % (sys.argv[1:],))\n"
            "    raise SystemExit(2)\n"
            "print({output!r})\n"
        ).format(prompt=str(self.prompt), output=output)
        helper.write_text(source, encoding="utf-8")
        return helper

    # -- functional --
    def test_help_shows_usage(self):
        proc = self.run_launcher("--help")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--workdir", proc.stdout)
        self.assertIn("--evo-dir", proc.stdout)

    def test_background_injects_default_environment(self):
        proc = self.run_launcher(*self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("event log:", proc.stdout)
        self.assertTrue((self.evo / "knowledge_events.jsonl").is_file())
        self.wait_for(self.evo / "run.pid")
        self.assertTrue((self.evo / "run.log").is_file())
        self.assertGreater(
            int((self.evo / "run.pid").read_text(encoding="utf-8").strip()), 0
        )
        env = self.fake_env()
        self.assertEqual(
            env["CANNBOT_KNOWLEDGE_EVENT_LOG"],
            str(self.evo / "knowledge_events.jsonl"),
        )
        self.assertEqual(env["CANNBOT_SESSION_ID"], self.evo.name)
        self.assertEqual(env["CANNBOT_EVO_ROUND"], "1")
        self.assertEqual(env["CANNBOT_EVO_VARIANT"], "parallel_0")
        self.assertEqual(env["CANNBOT_AGENT_ROLE"], "lingxi-evo")
        self.assertEqual(env["ASCEND_RT_VISIBLE_DEVICES"], "0")
        self.assertEqual(env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0")
        args = self.fake_args()
        self.assertIn("-p", args)
        self.assertIn("optimize attention P1 P2", args)
        self.assertIn("--permission-mode", args)
        self.assertIn("bypassPermissions", args)
        self.assertIn("--model", args)
        self.assertIn("deepseek-v4-flash[1m]", args)
        self.assertIn("--output-format", args)
        self.assertIn("stream-json", args)
        self.assertIn("--verbose", args)

    def test_cli_flags_override_defaults(self):
        proc = self.run_launcher(
            *self.base_args(
                "--device",
                "3",
                "--model",
                "custom-model",
                "--round",
                "5",
                "--variant",
                "parallel_2",
            )
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        env = self.fake_env()
        self.assertEqual(env["ASCEND_RT_VISIBLE_DEVICES"], "3")
        self.assertEqual(env["CANNBOT_EVO_ROUND"], "5")
        self.assertEqual(env["CANNBOT_EVO_VARIANT"], "parallel_2")
        self.assertIn("custom-model", self.fake_args())

    def test_environment_defaults_are_used(self):
        proc = self.run_launcher(
            *self.base_args(),
            extra_env={
                "CANNBOT_EVO_ROUND": "7",
                "CANNBOT_EVO_VARIANT": "parallel_9",
                "EVO_MODEL": "env-model",
            },
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        env = self.fake_env()
        self.assertEqual(env["CANNBOT_EVO_ROUND"], "7")
        self.assertEqual(env["CANNBOT_EVO_VARIANT"], "parallel_9")
        self.assertIn("env-model", self.fake_args())

    def test_valid_uuid_is_forwarded_in_foreground(self):
        session_id = "123e4567-e89b-12d3-a456-426614174000"
        proc = self.run_launcher(
            *self.base_args("--foreground", "--session-id", session_id)
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        args = self.fake_args()
        self.assertIn("--session-id", args)
        self.assertIn(session_id, args)
        self.assertEqual(self.fake_env()["CANNBOT_SESSION_ID"], session_id)
        self.assertFalse((self.evo / "run.pid").exists())

    def test_strategy_signature_is_injected(self):
        self.install_sig_helper("P1,P2")
        proc = self.run_launcher(*self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("knowledge sig: P1,P2", proc.stdout)
        self.assertEqual(self.fake_env()["CANNBOT_STRATEGY_SIG"], "P1,P2")

    def test_no_sig_helper_prints_none(self):
        proc = self.run_launcher(*self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("knowledge sig: <none>", proc.stdout)
        self.assertNotIn("CANNBOT_STRATEGY_SIG", self.fake_env())

    def test_empty_sig_helper_output_prints_none(self):
        self.install_sig_helper("")
        proc = self.run_launcher(*self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("knowledge sig: <none>", proc.stdout)

    def test_sig_helper_rejects_wrong_arguments(self):
        helper = self.install_sig_helper("P1,P2")
        proc = subprocess.run(
            [sys.executable, str(helper), "env", "--prompt", str(self.prompt)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unexpected args", proc.stderr)

    def test_foreground_preserves_fake_exit_code(self):
        proc = self.run_launcher(
            *self.base_args("--foreground"),
            extra_env={"FAKE_CLAUDE_RC": "3"},
        )
        self.assertEqual(proc.returncode, 3)

    # -- exception --
    def test_missing_required_arguments(self):
        proc = self.run_launcher()
        self.assertEqual(proc.returncode, 2)
        self.assertIn("required", proc.stderr)

    def test_prompt_file_missing(self):
        proc = self.run_launcher(
            "--workdir",
            str(self.workdir),
            "--prompt",
            str(self.root / "nope.txt"),
            "--evo-dir",
            str(self.evo),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("prompt file not found", proc.stderr)

    def test_prompt_path_is_directory(self):
        prompt_dir = self.root / "prompt-dir"
        prompt_dir.mkdir()
        proc = self.run_launcher(
            "--workdir",
            str(self.workdir),
            "--prompt",
            str(prompt_dir),
            "--evo-dir",
            str(self.evo),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("prompt file not found", proc.stderr)

    def test_workdir_missing(self):
        proc = self.run_launcher(
            "--workdir",
            str(self.root / "nope"),
            "--prompt",
            str(self.prompt),
            "--evo-dir",
            str(self.evo),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("workdir not found", proc.stderr)

    def test_workdir_path_is_file(self):
        file_path = self.root / "not-a-dir"
        file_path.write_text("x", encoding="utf-8")
        proc = self.run_launcher(
            "--workdir",
            str(file_path),
            "--prompt",
            str(self.prompt),
            "--evo-dir",
            str(self.evo),
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("workdir not found", proc.stderr)

    def test_invalid_session_id_flag(self):
        proc = self.run_launcher(*self.base_args("--session-id", "not-a-uuid"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("valid UUID", proc.stderr)

    def test_invalid_session_id_environment(self):
        proc = self.run_launcher(
            *self.base_args(), extra_env={"CANNBOT_SESSION_ID": "not-a-uuid"}
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("valid UUID", proc.stderr)

    def test_unknown_argument(self):
        proc = self.run_launcher(*self.base_args("--bogus"))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown arg", proc.stderr)

    def test_option_missing_value(self):
        proc = self.run_launcher("--workdir")
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.evo / "run.pid").exists())

    # -- boundary --
    def test_empty_prompt_is_accepted(self):
        self.prompt.write_text("", encoding="utf-8")
        proc = self.run_launcher(*self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("", self.fake_args())

    def test_paths_with_spaces(self):
        workdir = self.root / "work dir"
        workdir.mkdir()
        evo = self.root / "evo dir"
        prompt = self.root / "prompt file.txt"
        prompt.write_text("P1 task", encoding="utf-8")
        proc = self.run_launcher(
            "--workdir",
            str(workdir),
            "--prompt",
            str(prompt),
            "--evo-dir",
            str(evo),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((evo / "knowledge_events.jsonl").is_file())

    def test_sig_helper_multiple_segments_uses_first(self):
        # launcher 只消费 helper 的 ids 输出；多段策略的取舍由 knowledge_sig.py
        # 自己的 UT 覆盖，这里验证 launcher 原样透传第一段输出。
        self.install_sig_helper("P3,P4")
        proc = self.run_launcher(*self.base_args())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.fake_env()["CANNBOT_STRATEGY_SIG"], "P3,P4")


if __name__ == "__main__":
    unittest.main(verbosity=2)
