# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

from pathlib import Path

from ops_perf_test_paths import ANALYSIS, CONTRACT, ROOT, WRAPPER


SKILL = ROOT / "skills" / "ops-perf-optimize-workflow" / "SKILL.md"
HOOK = ROOT / "hooks" / "session-start-ops-perf-optimize"
QUICKSTART = ROOT / "quickstart.md"


def read(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    references = {
        "ops-perf-analysis": "references/analysis-execution.md",
        "ops-perf-implementation": "references/selection-and-final.md",
    }
    if path.parent.name in references:
        text += (path.parent / references[path.parent.name]).read_text()
    return text


def test_npu_profiling_protocol_is_single_source_and_identity_bound() -> None:
    contract_path = (
        ROOT
        / "skills/ops-perf-acceptance-criteria/references/performance-collection.md"
    )
    contract = read(contract_path)
    analysis = read(ANALYSIS)
    for token in (
        "ops-profiling-report",
        "screening_only",
        "源码、加载二进制、case、Device、CANN、频率",
        "--dry-run",
    ):
        assert token in contract
    assert "](profile-evidence.md)" in contract
    evidence = read(contract_path.with_name("profile-evidence.md"))
    assert "kind=profile_comparison" in evidence
    assert "samples_per_variant/order" in evidence
    assert "summary 收据" in analysis
    assert "MC²" in contract and "unsupported/pending" in contract
    assert "不套用 application 协议" in analysis
    assert "优先复用可信、可比的耗时" in contract


def test_runtime_artifact_model_has_three_truth_layers_and_no_duplicate_summaries() -> (
    None
):
    skill = read(SKILL)
    contract = read(CONTRACT)
    for token in (
        "optimization-request.json",
        "run-manifest.json",
        "workflow-state.json",
        "性能调优报告.md",
    ):
        assert token in skill
        assert token in contract
    assert (
        "每次状态提交" not in skill
    )  # wording stays operational, not implementation chatter
    assert "持续更新" in skill
    assert "](workflows/references/state-reporting.md)" in skill

    prompts = read(
        ROOT / "skills" / "ops-perf-optimize-workflow" / "workflows" / "task-prompts.md"
    )
    assert "](../references/workflow-contract.md)" in prompts
    assert "](workflows/task-prompts.md)" in skill
    assert not (
        ROOT
        / "skills"
        / "ops-perf-optimize-workflow"
        / "workflows"
        / "resume-and-lessons.md"
    ).exists()


def test_stage_guides_share_the_same_checkpoint_options() -> None:
    # Verify that both entry points lead to the alternatives understood by mark.
    checkpoints = SKILL.parent / "workflows/references/state-reporting.md"
    guide = read(checkpoints)
    for name in (
        "source_compatibility",
        "acceptance-run-manifest.json",
        "implementation-contract-<scheme_id>.json",
        "final.performance",
        "VERIFY_REPORT.md",
    ):
        assert name in guide
    for skill in ("ops-perf-baseline-evaluate", "ops-perf-implementation"):
        entry = ROOT / "skills" / skill / "SKILL.md"
        assert "precision-policy.md#功能验收记录" in read(entry)


def test_precision_redlines_are_explicit_in_entry_contract_and_implementation_role() -> (
    None
):
    documents = [read(SKILL), read(CONTRACT)]
    for text in documents:
        assert "known_baseline_failure" in text
        assert "conditional_pass" in text
        assert "不" in text and "终止" in text
        assert "固定持续执行" in text
        assert "persistent" not in text
        assert "interactive" not in text
        assert "token" in text
    contract = documents[1]
    assert "新失败或恶化只淘汰/修复该候选" in read(SKILL)
    assert "其他候选和当前基线继续" in contract
    assert "未证实的失败" in read(SKILL)
    assert "精度诊断没有自动停止预算" in contract
    assert "命令级防挂死 watchdog" in contract


def test_analysis_is_one_atomic_reviewable_result() -> None:
    contract = read(CONTRACT)
    analysis = read(ANALYSIS)
    assert "analysis/roundN/analysis.md" in contract
    assert "analysis/roundN/analysis.md" in analysis
    assert "每个冻结 case 必须恰好出现" in analysis
    assert "implementation-contract-<scheme_id>.json" in analysis
    assert '"implementation_mode": "exact"' in analysis
    assert '"substitution_policy": "forbidden"' in analysis
    assert "不再生成独立代码检视阶段" in analysis


def test_workflow_trigger_requires_explicit_optimization_and_concrete_operator() -> (
    None
):
    skill = read(SKILL)
    wrapper = read(WRAPPER)
    hook = read(HOOK)
    assert "仅当用户明确要求对某个具体 AscendC 算子或代码目录" in skill
    assert "只有同时满足以下两项" in wrapper
    assert "明确的执行意图" in wrapper
    assert "具体 AscendC 算子" in wrapper
    for token in ("安装或使用咨询", "分析已有报告或日志", "精度排障", "普通代码检视"):
        assert token in wrapper
    for token in ("cases.csv", "profiling", "加速比"):
        assert token in skill
        assert token in wrapper
    assert "only when the user explicitly asks" in hook
    assert (
        "without both explicit optimization intent and a concrete operator target"
        in hook
    )


def test_quickstart_covers_installation_and_starting_a_task() -> None:
    quickstart = read(QUICKSTART)
    assert quickstart.index("## 1. 安装") < quickstart.index("## 2. 发起任务")
    for command in (
        "npx @cannbot-plugin/cannbot@latest install ops-perf-optimize",
        "ops-perf-optimize/init.sh project opencode",
    ):
        assert command in quickstart
    for client in ("claude", "codex", "opencode"):
        assert client in quickstart
    for example in ("性能用例 + 现有功能用例", "性能用例 + 自动生成功能用例"):
        assert example in quickstart
    assert "自动化调优" in quickstart
    assert "交互式调优" in quickstart
    assert "optimization-request.json" in quickstart
