# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Real CLI/filesystem tests for concurrent approval mailbox writes."""

import json
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import chain
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import approve_task  # noqa: E402


class AtomicApprovalWriteTest(unittest.TestCase):
    @staticmethod
    def _arguments(directory, task, payload):
        arguments = [
            "--work-dir",
            directory,
            "--task-id",
            task,
            "--decision",
            payload["decision"],
        ]
        if payload.get("comment"):
            arguments.extend(["--comment", payload["comment"]])
        return arguments

    @staticmethod
    def _prepare_status(directory, tasks):
        path = Path(directory) / ".workflow" / "status.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {"tasks": {task: {"status": "awaiting_approval"} for task in tasks}}
            )
        )
        return path

    def test_concurrent_decisions_for_distinct_tasks(self):
        self._concurrent_writes(shared_path=False)

    def test_concurrent_decisions_for_one_task(self):
        self._concurrent_writes(shared_path=True)

    def test_failed_publication_preserves_target_and_cleans_temporary_file(self):
        with tempfile.TemporaryDirectory(prefix="wo-appr-write-") as directory:
            status_path = self._prepare_status(directory, ["task/审批"])
            original_status = status_path.read_bytes()
            target = Path(approve_task.approval_file_path(directory, "task/审批"))
            target.mkdir(parents=True)
            marker = target / "existing"
            marker.write_bytes(b"preserved")
            with self.assertLogs(level="ERROR"):
                result = approve_task.main(
                    self._arguments(directory, "task/审批", {"decision": "approve"})
                )
            self.assertEqual(result, 2)
            self.assertEqual(marker.read_bytes(), b"preserved")
            self.assertEqual(list(target.parent.iterdir()), [target])
            self.assertEqual(status_path.read_bytes(), original_status)

    def _concurrent_writes(self, shared_path):
        with tempfile.TemporaryDirectory(prefix="wo-appr-write-") as directory:
            tasks = [
                "task/审批" if shared_path else f"task/{index}" for index in range(8)
            ]
            status_path = self._prepare_status(directory, tasks)
            original_status = status_path.read_bytes()
            barrier = threading.Barrier(8)
            payloads = [
                {
                    "decision": approve_task.DECISIONS[i % 3],
                    "comment": f"writer-{i}-审批-" + "x" * (i * 51),
                }
                for i in range(8)
            ]

            def write_decisions(index):
                arguments = self._arguments(directory, tasks[index], payloads[index])
                barrier.wait(timeout=10)
                return [approve_task.main(arguments) for _ in range(100)]

            with (
                self.assertLogs(level="INFO"),
                ThreadPoolExecutor(max_workers=8) as pool,
            ):
                results = list(pool.map(write_decisions, range(8)))
            failures = [code for code in chain.from_iterable(results) if code != 0]
            self.assertFalse(failures, f"{len(failures)}/800 CLI calls failed")
            paths = list((Path(directory) / ".workflow" / "approvals").iterdir())
            self.assertEqual(len(paths), 1 if shared_path else 8)
            for path in paths:
                self.assertIn(json.loads(path.read_text(encoding="utf-8")), payloads)
            self.assertEqual(status_path.read_bytes(), original_status)


if __name__ == "__main__":
    unittest.main()
