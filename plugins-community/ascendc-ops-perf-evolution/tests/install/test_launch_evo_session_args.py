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
"""launch_evo_session.sh CLI 参数解析与边界 UT。

运行：python3 tests/install/test_launch_evo_session_args.py
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PLUGIN_ROOT / "scripts" / "launch_evo_session.sh"
TESTS_DIR = Path(__file__).resolve().parents[1]
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from helpers import runtime  # noqa: E402


VALUE_OPTIONS = (
    "--workdir",
    "--prompt",
    "--evo-dir",
    "--device",
    "--model",
    "--round",
    "--variant",
    "--session-id",
)


def run_launch(*args, cwd=None, env=None):
    return subprocess.run(
        [runtime.BASH, str(SCRIPT), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
        timeout=5,
        check=False,
    )


def _write_stub_claude(tmp_dir: Path, capture_file: Path) -> Path:
    stub_claude = tmp_dir / "claude"
    stub_claude.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json
            import os
            import sys
            from pathlib import Path

            payload = {{
                "cwd": os.getcwd(),
                "argv": sys.argv[1:],
                "device": os.environ.get("ASCEND_RT_VISIBLE_DEVICES"),
                "round": os.environ.get("CANNBOT_EVO_ROUND"),
                "variant": os.environ.get("CANNBOT_EVO_VARIANT"),
                "session_id": os.environ.get("CANNBOT_SESSION_ID"),
                "event_log": os.environ.get("CANNBOT_KNOWLEDGE_EVENT_LOG"),
            }}
            Path({str(capture_file)!r}).write_text(
                json.dumps(payload),
                encoding="utf-8",
            )
            """
        ),
        encoding="utf-8",
    )
    stub_claude.chmod(0o755)
    return stub_claude


class LaunchEvoSessionArgsTest(unittest.TestCase):
    def test_help_succeeds(self):
        proc = run_launch("--help")
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("--workdir", proc.stdout)

    def test_unknown_arg_exits_with_2(self):
        proc = run_launch("--not-a-valid-flag")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown arg", proc.stderr)

    def test_missing_trailing_value_rejected(self):
        for opt in VALUE_OPTIONS:
            with self.subTest(opt=opt):
                proc = run_launch(opt)
                self.assertEqual(proc.returncode, 2, msg=f"{opt}: {proc.stderr}")
                self.assertIn("requires a non-empty value", proc.stderr)

    def test_empty_value_rejected(self):
        for opt in VALUE_OPTIONS:
            with self.subTest(opt=opt):
                proc = run_launch(opt, "")
                self.assertEqual(proc.returncode, 2, msg=f"{opt}: {proc.stderr}")
                self.assertIn("requires a non-empty value", proc.stderr)

    def test_flag_as_value_rejected(self):
        for opt in VALUE_OPTIONS:
            with self.subTest(opt=opt):
                proc = run_launch(opt, "--foreground")
                self.assertEqual(proc.returncode, 2, msg=f"{opt}: {proc.stderr}")
                self.assertIn("requires a non-empty value", proc.stderr)

    def test_all_value_options_parsed_end_to_end(self):
        session_uuid = "123e4567-e89b-12d3-a456-426614174000"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            workdir = tmp / "work"
            workdir.mkdir()
            evo_dir = tmp / "evo_out"
            prompt_file = tmp / "prompt.txt"
            prompt_file.write_text("hello evo", encoding="utf-8")
            capture_file = tmp / "captured.json"
            stub_claude = _write_stub_claude(tmp, capture_file)
            env = dict(os.environ, CLAUDE_BIN=str(stub_claude))
            proc = run_launch(
                "--workdir",
                str(workdir),
                "--prompt",
                str(prompt_file),
                "--evo-dir",
                str(evo_dir),
                "--device",
                "3",
                "--model",
                "custom-model",
                "--round",
                "7",
                "--variant",
                "parallel_2",
                "--session-id",
                session_uuid,
                "--foreground",
                env=env,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            captured = json.loads(capture_file.read_text(encoding="utf-8"))
            self.assertEqual(Path(captured["cwd"]).resolve(), workdir.resolve())
            self.assertEqual(captured["device"], "3")
            self.assertEqual(captured["round"], "7")
            self.assertEqual(captured["variant"], "parallel_2")
            self.assertEqual(captured["session_id"], session_uuid)
            self.assertEqual(
                Path(captured["event_log"]).resolve(),
                (evo_dir / "knowledge_events.jsonl").resolve(),
            )
            self.assertIn("hello evo", captured["argv"])
            self.assertIn("custom-model", captured["argv"])
            self.assertIn(session_uuid, captured["argv"])

    def test_hyphen_prefixed_relative_paths_accepted(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            workdir = tmp / "-workspace"
            workdir.mkdir()
            prompt_file = tmp / "-prompt.txt"
            prompt_file.write_text("hyphen prompt", encoding="utf-8")
            capture_file = tmp / "captured.json"
            stub_claude = _write_stub_claude(tmp, capture_file)
            env = dict(os.environ, CLAUDE_BIN=str(stub_claude))
            proc = run_launch(
                "--workdir",
                "-workspace",
                "--prompt",
                "-prompt.txt",
                "--evo-dir",
                "-evo_out",
                "--foreground",
                cwd=tmp,
                env=env,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            captured = json.loads(capture_file.read_text(encoding="utf-8"))
            self.assertEqual(Path(captured["cwd"]).resolve(), workdir.resolve())
            self.assertIn("hyphen prompt", captured["argv"])
            self.assertEqual(
                Path(captured["event_log"]).resolve(),
                (tmp / "-evo_out" / "knowledge_events.jsonl").resolve(),
            )


if __name__ == "__main__":
    unittest.main()
