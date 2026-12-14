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

"""Regression tests for escaping task IDs in rollback advice session lookup."""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import get_task  # noqa: E402


class TestRollbackAdviceSessions(unittest.TestCase):
    def test_glob_metachar_task_id_excludes_sibling_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = os.path.join(tmp, ".workflow", "sessions")
            os.makedirs(sess_dir, exist_ok=True)
            own = os.path.join(sess_dir, "retry*.execute.20260101T000000.jsonl")
            sibling = os.path.join(sess_dir, "retry-other.execute.20260101T000000.jsonl")
            Path(own).write_text("{}\n", encoding="utf-8")
            Path(sibling).write_text("{}\n", encoding="utf-8")

            plan = types.SimpleNamespace(
                exhausted_task="retry*",
                rollback_target="retry*",
                history_abs=os.path.join(tmp, "history"),
                advice_abs=os.path.join(tmp, "advice-1.md"),
                range_ids={"retry*"},
            )
            entry = get_task.build_advice_entry(tmp, plan)
            self.assertIn(own, entry["prompt"])
            self.assertNotIn(sibling, entry["prompt"])

    def test_plain_task_id_matches_all_phases_sorted(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_dir = os.path.join(tmp, ".workflow", "sessions")
            os.makedirs(sess_dir, exist_ok=True)
            s1 = os.path.join(sess_dir, "build.execute.20260101T000001.jsonl")
            s2 = os.path.join(sess_dir, "build.verify.20260101T000002.jsonl")
            other = os.path.join(sess_dir, "build-extra.execute.20260101T000003.jsonl")
            for fpath in (s1, s2, other):
                Path(fpath).write_text("{}\n", encoding="utf-8")

            plan = types.SimpleNamespace(
                exhausted_task="build",
                rollback_target="build",
                history_abs=os.path.join(tmp, "history"),
                advice_abs=os.path.join(tmp, "advice-2.md"),
                range_ids={"build"},
            )
            entry = get_task.build_advice_entry(tmp, plan)
            self.assertIn(s1, entry["prompt"])
            self.assertIn(s2, entry["prompt"])
            self.assertNotIn(other, entry["prompt"])


if __name__ == "__main__":
    unittest.main()
