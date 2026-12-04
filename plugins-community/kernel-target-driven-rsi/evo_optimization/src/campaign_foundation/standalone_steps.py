# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run a project's pinned evaluator using CRC's locked candidate lifecycle."""

from dataclasses import asdict
import json
import shutil
import sys

from .process import ProcessRunner


class StandaloneSteps:
    def __init__(self, campaign, candidate_id):
        self.config = campaign.config
        self.work = campaign.root / "work" / candidate_id
        self.runner = ProcessRunner(campaign, candidate_id)
        self.manifest = self.work.with_suffix(".campaign.json")

    def build(self, snapshot):
        if self.work.exists():
            shutil.rmtree(self.work)
        shutil.copytree(snapshot, self.work)
        self._run("build", 3600)

    def install(self, snapshot):
        self._run("install", 600)

    def evaluate(self, snapshot, report_path):
        self._run("evaluate", 7200, "--report", str(report_path))

    def _run(self, stage, timeout, *args):
        self.config.verify_sources()
        # The evaluator sees the pinned workload even if an earlier stage wrote
        # build artifacts or modified its local inputs.
        self.manifest.write_text(
            json.dumps({"evaluation_backend": "standalone", **asdict(self.config)}),
            encoding="utf-8",
        )
        self.runner.run(
            stage,
            [
                sys.executable,
                self.config.adapter,
                stage,
                "--campaign",
                str(self.manifest),
                *args,
            ],
            self.work,
            timeout,
        )
