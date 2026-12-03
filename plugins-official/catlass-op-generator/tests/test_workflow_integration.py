# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Three-repository installation and CLI integration for the six-stage workflow."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
SKILLS = Path(os.environ.get("CANNBOT_SKILLS_ROOT", REPO / "vendor/cannbot-skills"))
KNOWLEDGE = Path(
    os.environ.get("CANNBOT_KNOWLEDGE_ROOT", REPO / "vendor/cannbot-knowledge")
)
STAGES = ("interface", "reference", "design", "develop", "test", "perf-tune")


def test_plugin_installs_exact_current_skills():
    data = json.loads((PLUGIN / "plugin-sources.json").read_text(encoding="utf-8"))
    assert set(data["skills"]) == {
        *(f"ops/catlass-op-{s}" for s in STAGES),
        "ops/npu-arch",
    }
    for relative in data["skills"]:
        assert (SKILLS / relative / "SKILL.md").is_file(), relative


def test_required_knowledge_matches_installed_repository():
    data = json.loads((PLUGIN / "plugin-install.json").read_text(encoding="utf-8"))
    for dependency in data["dependencies"]:
        assert dependency["name"] == "cannbot-knowledge"
        for relative in dependency["requiredPaths"]:
            assert (KNOWLEDGE / relative).is_file(), relative
        shared = set()
        for stage in STAGES:
            for path in (SKILLS / ("ops/catlass-op-" + stage)).rglob("*.md"):
                shared.update(
                    re.findall(
                        r"knowledge/ops/shared/[A-Za-z0-9_./-]+\.md",
                        path.read_text(encoding="utf-8"),
                    )
                )
        assert shared <= set(dependency["requiredPaths"]), (
            "Declare shared runtime knowledge dependencies"
        )


def test_metadata_names_and_stage_descriptions():
    for path in [
        *(PLUGIN.glob(".*-plugin/*.json")),
        REPO / ".claude-plugin/marketplace.json",
    ]:
        data = json.loads(path.read_text(encoding="utf-8"))
        # Restrict the root marketplace check to this plugin.
        if path.parent.parent == REPO:
            data = [p for p in data["plugins"] if p["name"] == "catlass-op-generator"]
        text = json.dumps(data, ensure_ascii=False)
        assert "catlass-cpp-" not in text and "五阶段" not in text
    cursor = json.loads(
        (PLUGIN / ".cursor-plugin/plugin.json").read_text(encoding="utf-8")
    )
    assert cursor["displayName"] == "CATLASS C++/DSL Operator Generator"


def test_entry_installed_skill_routing():
    entry = (PLUGIN / "AGENTS.md").read_text(encoding="utf-8")
    for short in STAGES:
        assert "catlass-op-" + short in entry
    assert "template_execution" in entry and "optimization" in entry
    assert "target_architecture_reset" not in entry
    assert "catlass-op-knowledge" not in entry


def _run_workflow_cli(script, *arguments):
    return subprocess.run(
        [sys.executable, "-X", "utf8", str(script), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_initialization_and_language_boundary_through_real_cli(tmp_path):
    script = SKILLS / "ops/catlass-op-interface/scripts/init_operator_project.py"
    arguments = ["sample", "--work-dir", str(tmp_path)]
    assert _run_workflow_cli(script, *arguments).returncode != 0
    result = _run_workflow_cli(script, *arguments, "--target-architecture", "ascend950")
    assert result.returncode == 0, result.stdout + result.stderr
    root = tmp_path / "operators/sample"
    marker = root / "docs/workflow.json"
    state = json.loads(marker.read_text())
    assert (
        state["target_architecture"] == "ascend950"
        and state["implementation_language"] == "pending"
    )
    assert state["stage"] == "interface" and not state["templates"]
    assert state["schema_version"] == 2
    assert "current_record" not in state
    transition = script.with_name("transition_workflow.py")
    request = root / "request.json"
    request.write_text('{"confirmed":true}')
    result = _run_workflow_cli(
        transition,
        "--workflow",
        str(marker),
        "--event",
        "implementation_language_selected",
        "--implementation-language",
        "catlass_cpp",
        "--request",
        str(request),
    )
    assert result.returncode != 0
    assert json.loads(marker.read_text()) == state
