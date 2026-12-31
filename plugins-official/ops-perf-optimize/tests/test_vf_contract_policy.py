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


ROOT = Path(__file__).resolve().parents[1]


def read(relative: str) -> str:
    path = ROOT / relative
    text = path.read_text(encoding="utf-8")
    references = {
        "ops-perf-analysis": "references/analysis-execution.md",
        "ops-perf-implementation": "references/selection-and-final.md",
    }
    if path.parent.name in references:
        text += (path.parent / references[path.parent.name]).read_text()
    return text


def test_phase_templates_and_loop_guides_cover_required_inputs() -> None:
    base = "skills/ops-perf-optimize-workflow/workflows/prompts"
    baseline = read(f"{base}/baseline.md")
    assert "ops-perf-baseline-evaluate" in baseline
    assert "run-manifest.json" in baseline and "execution-identity.json" in baseline
    assert "](generation.md)" in baseline
    generation = read(f"{base}/generation.md")
    assert "performance-full-cases.csv" in generation
    assert "generalization-full-cases.csv" in generation

    analysis = read("skills/ops-perf-analysis/SKILL.md")
    assert "standard" in analysis and "generalization" in analysis
    assert "generalization-selection.md" in analysis
    assert "MC²/多 rank" in analysis
    impl = read("skills/ops-perf-implementation/SKILL.md")
    assert "implementation-contract-<scheme_id>.json" in impl
    assert "scheme-conformance-gate.json" in impl
    assert "integration-safety-gate.json" in read(f"{base}/integration.md")


def test_vf_discovery_readiness_and_real_build_gate_are_preserved() -> None:
    analysis = read("skills/ops-perf-analysis/SKILL.md")
    impl = read("skills/ops-perf-implementation/SKILL.md")
    contract = read("skills/ops-perf-optimize-workflow/references/workflow-contract.md")
    combined = "\n".join((analysis, impl, contract))
    for token in (
        "reference/common/arch35/regbase/catalog.json",
        "readiness",
        "example_build_contract",
    ):
        assert token in combined
    for token in (
        "reference/common/arch35/regbase/catalog.json",
        "readiness",
        "example_build_contract",
    ):
        assert token in analysis or token in contract


def test_deterministic_rope_quant_and_family_routing_remain_explicit() -> None:
    analysis = read("skills/ops-perf-analysis/SKILL.md")
    impl = read("skills/ops-perf-implementation/SKILL.md")
    contract = read("skills/ops-perf-optimize-workflow/references/workflow-contract.md")
    combined = "\n".join((analysis, impl, contract))
    for token in (
        "paired-segment-rotate",
        "quant_vf_route",
        "shared-exponent-pack",
        "two-pass-amax-cast",
        "no_matching_vf_example",
        "Gather",
        "Scatter",
        "SIMT",
    ):
        assert token in combined
    assert "算子名不能锁定单一族" in analysis
    assert "只有族级终选仍使用 SIMT" in analysis


def test_exact_implementation_contract_and_conformance_gate_are_mechanical() -> None:
    analysis = read("skills/ops-perf-analysis/SKILL.md")
    impl = read("skills/ops-perf-implementation/SKILL.md")
    read("skills/ops-perf-optimize-workflow/references/workflow-contract.md")
    for token in (
        '"implementation_mode": "exact"',
        '"substitution_policy": "forbidden"',
        '"target_socs"',
        '"public_contract": "unchanged"',
        '"non_target_socs": "unchanged"',
        '"required_features"',
    ):
        assert token in analysis
    assert "validate_implementation_conformance.py" in impl
    assert "scheme-conformance.json" in impl
    assert "scheme-conformance-gate.json" in impl


def test_soc_isolation_and_public_contract_span_workflow_agents_skills() -> None:
    skill = read("skills/ops-perf-optimize-workflow/SKILL.md")
    contract = read("skills/ops-perf-optimize-workflow/references/workflow-contract.md")
    analysis = read("skills/ops-perf-analysis/SKILL.md")
    impl = read("skills/ops-perf-implementation/SKILL.md")
    integrate = read("skills/ops-perf-postprocess/references/merge-protocol.md")
    mechanics = read("skills/ops-perf-postprocess/references/integration-mechanics.md")
    integration_prompt = read(
        "skills/ops-perf-optimize-workflow/workflows/prompts/integration.md"
    )
    combined = "\n".join(
        (skill, contract, analysis, impl, integrate, mechanics, integration_prompt)
    )
    for token in (
        "TARGET_SOCS",
        "SUPPORTED_SOCS",
        "SOC_COMPATIBILITY_MATRIX.md",
        "target guard",
        "non-target fallback",
        "validate_integration_safety.py",
        "integration-safety-gate.json",
        "op_api",
        "支持 dtype",
    ):
        assert token in combined
    assert "验证范围不是支持范围" in integrate
    assert "共享实现先复制后单独路由" in skill
    assert all(key in integration_prompt for key in ("API", "约束", "dtype", "不变"))


def test_case_freezing_is_deterministic_and_not_agent_work() -> None:
    skill = read("skills/ops-perf-optimize-workflow/SKILL.md")
    read("skills/ops-perf-optimize-workflow/references/workflow-contract.md")
    case_designer = read(
        "skills/ops-perf-baseline-evaluate/references/case-generation.md"
    )
    assert "prepare_case_sets.py" in skill
    assert "optimization-request.json" in skill
    assert "validate-request" in skill
    freezing = read("skills/ops-perf-baseline-evaluate/references/input-freezing.md")
    assert "coverage-v1" in freezing
    assert "禁止默认取前 N" in freezing
    assert "existing" in case_designer and "reuse_performance" in case_designer
    assert "不得另派用例 Agent" in case_designer
    assert (
        "只处理 standard 的 `FUNCTIONAL_MODE=generate`，或 generalization 的泛化用例生成"
        in case_designer
    )


def test_reviewed_mode_analysis_and_acceptance_guards_remain_explicit() -> None:
    skill = read("skills/ops-perf-optimize-workflow/SKILL.md")
    read("skills/ops-perf-optimize-workflow/references/workflow-contract.md")
    analysis = read("skills/ops-perf-analysis/SKILL.md")
    case_designer = read(
        "skills/ops-perf-baseline-evaluate/references/case-generation.md"
    )
    sources = read("plugin-sources.json")

    for text in (skill, case_designer):
        assert "| 项目 | `standard`" in text
        assert "| `generalization` |" in text
    assert "不得被删除或退化为 `standard`" in skill
    assert "完整覆盖两种模式" in case_designer

    for text in (
        read("skills/ops-perf-analysis/references/analysis-execution.md"),
        analysis,
    ):
        assert "《性能分析报告》" in text
        assert "MC²/多 rank" in text
        assert "Broadcast" in text and "Gather" in text and "Scatter" in text
    assert "输入与测量身份" in analysis and "实施契约" in analysis
    assert "ascendc-mc2-best-practice" in analysis
    assert "ascendc-mc2-best-practice" in sources
    assert "ops/ascendc-mc2-best-practice" in sources
