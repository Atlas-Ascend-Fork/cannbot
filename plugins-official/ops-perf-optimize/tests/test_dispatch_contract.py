# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Check isolation boundaries at the standalone and embedded workflow entries."""

import re
from pathlib import Path

from stage_skill_contract import check_context_routes


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "skills" / "ops-perf-optimize-workflow"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_optional_tasks_are_not_phase_dispatches() -> None:
    check_context_routes(WORKFLOW)
    routes = read(WORKFLOW / "workflows/task-prompts.md")
    assert "绝对路径" in routes and "相对路径" in routes
    assert "模型" in routes and "思考强度" in routes
    assert "RESOURCE_DISCIPLINE" in routes
    # A small task shouldn't pull in either full loop guide or its old envelope.
    for phase in ("analysis", "implementation"):
        assert f"prompts/{phase}.md" not in routes
        assert not (WORKFLOW / f"workflows/prompts/{phase}.md").exists()
    for skill in ("ops-perf-analysis", "ops-perf-implementation"):
        entry = read(ROOT / "skills" / skill / "SKILL.md")
        assert "派发信封" not in entry
        assert "ROLE:" not in entry


def test_probe_and_patch_return_evidence_and_code_to_primary() -> None:
    tasks = read(WORKFLOW / "workflows/task-prompts.md")
    sections = {}
    for name, body in re.findall(
        r"^### [^\n]*?\b(probe|patch)\s*\n(.*?)(?=^### |\Z)",
        tasks,
        flags=re.M | re.S,
    ):
        sections[name] = body
    probe, patch = sections.get("probe", ""), sections.get("patch", "")
    assert probe and patch
    assert all(key in probe for key in ("对照", "专用副本", "诊断", "主 Agent"))
    assert all(key in patch for key in ("父提交", "scope", "补丁", "主 Agent"))
    assert all(key in patch for key in ("采集", "分析", "选择"))


def test_embedded_run_keeps_the_primary_in_the_loop() -> None:
    harness = read(WORKFLOW / "perf-optimize.yaml")
    assert "ROLE=analysis" not in harness and "ROLE=implementation" not in harness
    for guide in ("ops-perf-analysis", "ops-perf-implementation"):
        assert guide in harness
    assert "INPUT_ARTIFACTS" in harness
    assert "primary Agent" in harness
    assert "probe" in harness and "patch" in harness
    assert "workflow_state.py verify" in harness


def test_knowledge_query_note_defers_to_its_own_skill() -> None:
    """不把 knowledge-query 的 CLI 细节钉死在本插件文案里。"""
    for skill in ("ops-perf-analysis",):
        entry = read(ROOT / "skills" / skill / "SKILL.md")
        assert "先读其 SKILL 与 `references/cli.md`" in entry, skill
        assert "确认任务目标平台" in entry, skill
        assert "--limit" not in entry, skill
        assert "--platform" not in entry, skill
