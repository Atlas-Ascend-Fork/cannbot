# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software; you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""cannbot-knowledge wiring: install-time dependency and graceful stage references.

The plugin clones the knowledge repository; its consumer installer owns Query
and index preparation. Dispatch carries the repository root; stages consume
selected full cards and degrade to kb_unavailable without blocking the workflow.
"""

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
CONTRACT = (
    ROOT
    / "skills"
    / "ops-perf-optimize-workflow"
    / "references"
    / "workflow-contract.md"
)
ENTRY_SKILL = ROOT / "skills" / "ops-perf-optimize-workflow" / "SKILL.md"
ANALYSIS = ROOT / "skills" / "ops-perf-analysis" / "SKILL.md"
ANALYSIS_EXEC = (
    ROOT / "skills" / "ops-perf-analysis" / "references" / "analysis-execution.md"
)
IMPL = ROOT / "skills" / "ops-perf-implementation" / "SKILL.md"
WRAPPER = ROOT / "AGENTS.md"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_install_declares_knowledge_repo_without_bundling_legacy_query() -> None:
    dependencies = json.loads(read(ROOT / "plugin-install.json"))["dependencies"]
    knowledge = [dep for dep in dependencies if dep["name"] == "cannbot-knowledge"]
    assert knowledge and knowledge[0]["repository"].endswith("cannbot-knowledge.git")
    # The knowledge base needs no project-root exposure: stages read it under
    # .cannbot/dependencies, unlike the asc-devkit/cann-samples reference repos.
    assert "expose" not in knowledge[0]
    sources = json.loads(read(ROOT / "plugin-sources.json"))["skills"]
    assert not any("cannbot-knowledge" in source for source in sources)
    manifest = json.loads(read(ROOT / ".claude-plugin" / "plugin.json"))
    assert manifest["dependencies"] == [
        "ops-perf-optimize-skills",
        "gitcode-toolkit-skill",
        "tool-npu-compute-skill",
        "tool-npu-objdump-skill",
    ]


def test_marketplace_does_not_reinstall_the_legacy_query_bundle() -> None:
    marketplace = json.loads(read(REPO / ".claude-plugin" / "marketplace.json"))
    entries = {entry["name"]: entry for entry in marketplace["plugins"]}
    manifest = json.loads(read(ROOT / ".claude-plugin" / "plugin.json"))
    assert "ops-perf-optimize-kb-skills" not in entries
    assert entries["ops-perf-optimize"]["dependencies"] == manifest["dependencies"]
    quickstart = read(ROOT / "quickstart.md")
    assert "ops-perf-install-check" in quickstart
    installer = read(ROOT / "installer" / "install-knowledge.sh")
    assert (
        '"$TARGET" "$PROFILE" --knowledge-root "$DESTINATION" --skip-repository-update'
        in installer
    )
    assert "discover --json" in installer


def test_perf_marketplace_matches_shared_skill_sources() -> None:
    sources = json.loads(read(ROOT / "plugin-sources.json"))
    gitlink = subprocess.check_output(
        ["git", "ls-files", "-s", "--", sources["skillsRepository"]],
        cwd=REPO,
        text=True,
    ).split()[1]
    entries = {
        p["name"]: p
        for p in json.loads(read(REPO / ".claude-plugin/marketplace.json"))["plugins"]
    }
    expanded = []
    for name in entries[ROOT.name]["dependencies"]:
        plugin = entries[name]
        source = plugin["source"]
        assert source["source"] == "git-subdir"
        assert source["sha"] == gitlink
        assert source["url"] == "https://gitcode.com/cann/cannbot-skills.git"
        if name.startswith("tool-npu-"):
            assert source["path"] == "tools"
            assert plugin["skills"] == [f"./{name.removesuffix('-skill')}"]
        expanded.extend(str(Path(source["path"]) / skill) for skill in plugin["skills"])
    assert sorted(expanded) == sorted(sources["skills"])


def test_default_dispatch_omits_optional_root_fields() -> None:
    workflows = ENTRY_SKILL.parent / "workflows"
    for path in (workflows / "task-prompts.md", *(workflows / "prompts").glob("*.md")):
        prompt = read(path)
        assert "KB_ROOT:" not in prompt, path


def test_workflow_supports_optional_local_knowledge() -> None:
    contract = read(CONTRACT)
    assert "CANNBOT_KNOWLEDGE_ROOT" in contract
    assert ".cannbot/knowledge.env" in contract
    assert "discover --json" in contract
    assert "`KB_ROOT`" in contract
    assert "kb_unavailable" in contract


def test_analysis_records_actually_adopted_kb_cards() -> None:
    analysis = read(ANALYSIS)
    assert "`knowledge-query`" in analysis
    execution = read(ANALYSIS_EXEC)
    assert "`KB_ROOT`" in execution and "`--knowledge-root`" in execution
    assert "$KB_ROOT" not in execution
    assert "`TARGET_SOCS`" in execution
    assert "`search`" in execution
    assert "`local_path` 阅读完整正文" in execution
    assert '"card_sha256"' in execution and "receipt" in execution


def test_runtime_instructions_do_not_use_retired_query_commands_or_fields() -> None:
    for path in (CONTRACT, ENTRY_SKILL, ANALYSIS, ANALYSIS_EXEC, IMPL):
        content = read(path)
        for retired in (
            "preflight --task",
            "read_first",
            "$KB_ROOT/<doc-id>",
            'knowledge_query.py --knowledge-root "$KB_ROOT" build',
        ):
            assert retired not in content, (path, retired)


def test_wrapper_stays_thin_and_carries_no_kb_bootstrap() -> None:
    wrapper = read(WRAPPER)
    assert "CANNBOT_KNOWLEDGE_ROOT" not in wrapper
    assert "kb_cards" not in wrapper
