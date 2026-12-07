#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Reviewer wiring for the target HCCL repository's hccl-review norms."""

from __future__ import annotations

import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[2]
REVIEWER = PLUGIN_DIR / "agents" / "hccl-reviewer.md"
PROMPTS = (
    PLUGIN_DIR / "workflows" / "aicpu-task-prompts.md",
    PLUGIN_DIR / "workflows" / "ccu-task-prompts.md",
    PLUGIN_DIR / "workflows" / "task-prompts.md",
)
REVIEW_TEMPLATES = (
    PLUGIN_DIR / "workflows" / "templates" / "aicpu-review-template.md",
    PLUGIN_DIR / "workflows" / "templates" / "ccu-review-template.md",
)
REFERENCE_FILES = (
    "coding-and-security",
    "pr-completeness",
    "async-and-lifecycle",
    "external-api",
    "architecture",
    "markdown-writing",
    "markdown-api-accuracy",
)


class ReviewerRepoSkillTests(unittest.TestCase):
    def test_reviewer_loads_repo_local_hccl_review_norms(self) -> None:
        text = REVIEWER.read_text(encoding="utf-8")
        self.assertIn(".agents/skills/hccl-review", text)
        for reference in REFERENCE_FILES:
            self.assertIn(reference, text)
        self.assertIn("不加载 `gitcode-api.md`", text)

    def test_reviewer_reuses_norms_without_gitcode_pr_side_effects(self) -> None:
        text = REVIEWER.read_text(encoding="utf-8")
        self.assertIn("禁止执行 hccl-review 的 GitCode 步骤", text)
        self.assertIn("不访问 GitCode", text)
        self.assertNotIn("pr_review.py", text)
        self.assertNotIn("--findings", text)

    def test_review_prompts_expose_the_repo_skill_step(self) -> None:
        for prompt in PROMPTS:
            with self.subTest(prompt=prompt.name):
                text = prompt.read_text(encoding="utf-8")
                self.assertIn("hccl-review", text)
                self.assertIn("GitCode", text)

    def test_review_templates_capture_additional_review_section(self) -> None:
        for template in REVIEW_TEMPLATES:
            with self.subTest(template=template.name):
                text = template.read_text(encoding="utf-8")
                self.assertIn("仓内规范附加检视", text)
                self.assertIn("hccl-review", text)


if __name__ == "__main__":
    unittest.main()
