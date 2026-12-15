# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Build role-specific instructions for kernel evaluation and search."""

import json

from .config import StandaloneConfig, full_support


def _ascend_compile_notes(cfg):
    if getattr(cfg, "dsl", "ascend-c") != "ascend-c" or "910" not in cfg.soc:
        return ""
    if cfg.cann_version.split(".")[:2] != ["9", "0"]:
        return ""
    return (
        "For a dependent Ascend C queue type, use q.template AllocTensor<T>() "
        "and q.template DeQue<T>(). With deduced arguments use q.EnQue(t) and "
        "q.FreeTensor(t). For DataCopyPad with DataCopyParams, blockLen counts bytes. "
        "Use DataCopyPad(local, global, params, padParams) for GM to UB and "
        "DataCopyPad(global, local, params) for UB to GM. Check device support in "
        "the installed headers.\n"
    )


def _common_instructions(campaign, role):
    cfg = campaign.config
    resources = campaign.agent_settings.resources(
        "hypothesis" if role == "explore" else role, cfg
    )
    skills = (
        "\n".join(resources["skills"]) if resources["skills"] else "None for this role."
    )
    references = (
        "\n".join(resources["code_references"])
        if resources["code_references"]
        else "None for this role."
    )
    evidence = json.dumps(resources["reference_evidence"], ensure_ascii=False)
    ideas = (
        f"Ideas directory: {resources['ideas_directory']}.\n"
        if resources["ideas_directory"]
        else ""
    )
    target = campaign.agent_settings.target_result(cfg)
    standalone = isinstance(cfg, StandaloneConfig)
    dsl = getattr(cfg, "dsl", "ascend-c")
    code_first = not full_support(cfg.soc, dsl, getattr(cfg, "projection_310p3_platform", None))
    kernel_language = "Ascend C" if dsl == "ascend-c" else dsl
    evaluator = (
        f"Standalone project evaluator {cfg.adapter}. Contract: {cfg.description}. Cases: {json.dumps(cfg.cases)}"
        if standalone
        else f"CANN Bench {cfg.bench_version} commit {cfg.bench_commit}"
    )
    common = (
        f"{evaluator}; operator {cfg.operator}; "
        f"case IDs: {', '.join(cfg.case_ids)}; SoC {cfg.soc}; CANN {cfg.cann_version}.\n"
        f"Target result: {json.dumps(target, sort_keys=True)}.\n"
        f"Applicable SKILL.md files (read before work):\n{skills}\n"
        f"Code and task references (read relevant parts):\n{references}\n"
        f"Reference excerpts and SHA256 hashes: {evidence}\n"
        f"{ideas}"
        f"The submission must contain its own {kernel_language} device kernel and preserve the baseline's "
        "build layout and public API. "
        "never call a stock aclnn implementation of this operator. "
        "The campaign evaluation report establishes correctness and score.\n"
    )
    common += (
        "Mathematical reformulation, alternative algorithms and intermediate precision changes are "
        "permitted by default within the supplied scope. Preserve the operator interface and satisfy "
        "the sealed benchmark numerical tolerances and special-value behavior.\n"
    )
    return common, standalone, code_first


def _contract_prompt(common, workspace, extra):
    return (
        common
        + (
            f"Analyze operator semantics, attrs, dtype, special values, all open cases, and callable ABI. "
            f"Write only {workspace}/CONTRACT.md. Do not edit source or claim correctness.\n"
        )
        + extra
    )


def _implementation_prompt(common, workspace, extra, standalone, code_first):
    location = (
        "its existing project layout"
        if standalone
        else f"{workspace}/csrc/ops and {workspace}/cann_bench"
    )
    if code_first:
        return (
            common
            + (
                f"Input: the example project in {workspace} and a code-first "
                "optimization idea supplied below (no execution plan). Implement "
                f"the idea directly inside {location}. Keep the project buildable "
                "and the benchmark interface unchanged. "
                "Permitted outputs: candidate source files and IMPLEMENTATION.md. "
                "Do not install or evaluate.\n"
            )
            + extra
        )
    return (
        common
        + (
            f"Input: {workspace}/CONTRACT.md and example project in {workspace}. "
            f"Implement the operator inside {location}. "
            "Keep the project buildable and honor any selected CostModel contract supplied below. "
            "Permitted outputs: candidate source files, IMPLEMENTATION.md and implementation.json "
            "when requested by the handoff. Do not install or evaluate.\n"
        )
        + extra
    )


def _exploration_prompt(common, workspace, extra, code_first):
    if code_first:
        return (
            common
            + (
                f"Read the supplied stage input. Write only {workspace}/handoff.json "
                "as an object with an ideas array. Read the verified parent source and "
                "idea catalog for context. Each idea needs id, title, "
                "expected_mechanism, affected_case_ids, and affected_computational_files. "
                "Do NOT author an execution plan (no cases field): describe each change "
                "in natural language and name the files to edit. Return up to max_ideas "
                "distinct options with unique IDs, or an empty array if none is warranted. "
                "Compare their fit to the stage, the bottlenecks in the parent report, "
                "feasibility on this device and numerical risk. Set recommended_idea_id "
                "to the best option and explain why it should be measured first in "
                "selection_reason. Order equally suitable options by preference.\n"
            )
            + extra
        )
    return (
        common
        + (
            f"Read the supplied stage input. Write only {workspace}/handoff.json "
            "as an object with an ideas array. Read the verified parent source, "
            "sealed task, and idea catalog for context. Each idea needs id, title, "
            "expected_mechanism, affected_case_ids, and cases. Set cases to an array "
            "of complete execution plan objects in the same format as the supplied "
            "reference array. Include one plan for each name in affected_case_ids "
            "and preserve the reference shapes and weights. "
            "Use distinct realizable plans and return fewer ideas when warranted. "
            "Actively look for mathematical reformulations, alternative algorithms and "
            "intermediate precision changes within the supplied stage scope; explain their "
            "mechanism and numerical risks in the ideas. "
            "The controller will validate scope and run CostModel.\n"
        )
        + extra
    )


def _architecture_prompt(common, workspace, extra):
    mode = json.loads(extra).get("search_mode", "general")
    choice = (
        (
            "foundation or no_go only; a local idea is out "
            "of scope and should be labeled local, not relabeled "
            "foundation"
        )
        if mode in ("foundation_only", "exploratory_foundation")
        else "local, foundation, or no_go"
    )
    exploratory = (
        (
            " In exploratory_foundation, a single coherent "
            "experiment may proceed from the pinned diagnostic "
            "review. Distinguish measured counters from "
            "a bottleneck inference and from unsupported "
            "absolute bandwidth claims. Label the proposed "
            'mechanism inference. Include evidence_status="inference", '
            "measurement_limitations, novelty_against_prior, "
            "and predicted_case_effects for the priority "
            "case IDs in the input. A reasoned no_go remains "
            "valid."
        )
        if mode == "exploratory_foundation"
        else ""
    )
    return (
        common
        + (
            f"Read the input JSON. Decide kind {choice} using "
            f"case score gaps and available measurement evidence. "
            f"A foundation decision changes algorithm, dataflow, "
            f"kernel organization, or shape-aware host tiling. "
            f"Identity-attribute arithmetic omission is local. "
            f"Never invent profiling or a foundation change.{exploratory} "
            f"Write {workspace}/handoff.json with parent_candidate "
            f"and kind. For no_go include reason. For foundation "
            f"include change_type, affected_computational_files, "
            f"architectural_change, affected_case_classes, "
            f"host_tiling_changes, kernel_changes, launch_changes, "
            f"expected_mechanism, risks, falsification_condition, "
            f"supporting_evidence. Do not edit source or "
            f"evaluate.\n"
        )
        + extra
    )


def _foundation_prompt(common, workspace, extra):
    return (
        common
        + (
            f"Fresh implementation context. Input JSON contains "
            f"the sealed contract, selected architecture "
            f"and exact file boundary. Regenerate every listed "
            f"computational file as one coherent implementation, "
            f"including kernel, host tiling and launch logic. "
            f"Fixed scaffold files must remain byte-identical. "
            f"A documented TQue<..., 2> pipeline is allowed "
            f"when its UB budget and dependencies are checked. "
            f"Write {workspace}/handoff.json with summary "
            f"and regenerated_files. Do not build, install "
            f"or evaluate.\n"
        )
        + extra
    )


def _proposal_prompt(common, workspace, extra):
    structured_action = (
        "Follow handoff_schema_reminder and use the assigned search_axis and scope. "
        if json.loads(extra).get("search_axis")
        else "If catalog_revision is present, include action with "
        "every field copied from action_identity, catalog_revision, family_id (or custom), "
        "scope, change {path, from, to} using typed "
        "values, and named preconditions with kind and expected value when known. "
    )
    return (
        common
        + (
            f"Independent proposal slot. Read the input JSON and write {workspace}/handoff.json. "
            "Copy schema_version, proposal_id, parent_candidate, parent_sha256 exactly from proposal_contract. "
            "Set decision to go or no_go. For go include nonempty proposed_change, supporting_evidence, "
            "falsification_condition, expected_mechanism and expected_affected_cases as unique exact open case IDs; "
            "also state risks and evidence_status. For no_go give a nonempty reason. "
            "Choose a scope from allowed_scopes. "
            + structured_action
            + "The controller determines precondition status; do not assert hardware legality. "
            "For foundation scope include an architecture object satisfying the foundation decision "
            "contract with complete host, kernel, and launch plans and affected computational files. "
            "Use the complete official_evidence case table to compare the total gain to the target gap. "
            "Treat the modeled hardware anchor as a planning point, not a hard ceiling. "
            "Use only the configured resources and supplied evidence; do not inspect unconfigured refs. "
            "Do not inspect sibling proposals or source copies, edit code, install, or evaluate.\n"
        )
        + extra
    )


def _candidate_prompt(common, workspace, extra):
    return (
        common
        + (
            f"Implement only the supplied proposal in this isolated source copy. "
            f"Write {workspace}/handoff.json with schema_version, proposal_id, parent_candidate, parent_sha256 "
            "copied exactly from implementation_contract. Set decision=implemented with a nonempty summary, "
            "or decision=no_go with a nonempty reason. Do not inspect sibling proposals or source, "
            "install, evaluate, or change the benchmark contract. If repair_feedback is present, "
            "use its compiler or preflight evidence to correct this source and keep the same proposal.\n"
        )
        + extra
    )


def _performance_prompt(common, workspace, extra):
    return (
        common
        + (
            f"Role: performance diagnosis. Read the complete official_evidence "
            f"case table and source. Write {workspace}/handoff.json as an object with "
            "summary (string), observations (nonempty list of objects with claim and "
            "evidence strings), inferences (list), and unknowns (list). Explain the "
            "score gap, large-case throughput, and whether score anchors match the exact "
            "device. Distinguish official timings, device profiles, and simulation. "
            "Do not include proposed_change or recommend a code edit. Use only "
            "configured resources and supplied evidence; do not inspect unconfigured refs.\n"
        )
        + extra
    )


def _search_prompt(common, workspace, extra, role):
    return (
        common
        + (
            f"Role: {role}. Read the input JSON below. Write a concise structured handoff "
            f"to {workspace}/handoff.json. A hypothesis must contain parent_candidate, "
            "proposed_change, expected_affected_cases, supporting_evidence, and "
            "falsification_condition as top-level fields for exactly one proposal. "
            "A hypothesis must account for the complete official_evidence case table "
            "and compare affected-case score opportunity to the target gap. "
            "Diagnosis inspects evidence only; "
            "candidate edits source only. Do not install or evaluate.\n"
        )
        + extra
    )


def _diagnosis_prompt(common, workspace, extra):
    return (
        common
        + (
            f"Input: {workspace}/CONTRACT.md, candidate source and the captured build/eval logs/report. "
            f"Write only {workspace}/DIAGNOSIS.md with failure cause and proposed edits. "
            "Do not edit source, install, or assert a score.\n"
        )
        + extra
    )


def role_prompt(campaign, role, workspace, extra=""):
    common, standalone, code_first = _common_instructions(campaign, role)
    if role == "contract":
        return _contract_prompt(common, workspace, extra)
    if role == "implement":
        common += _ascend_compile_notes(campaign.config)
        return _implementation_prompt(common, workspace, extra, standalone, code_first)
    if role == "explore":
        return _exploration_prompt(common, workspace, extra, code_first)
    if role == "architecture":
        return _architecture_prompt(common, workspace, extra)
    if role == "foundation":
        return _foundation_prompt(common, workspace, extra)
    if role == "hypothesis" and extra and "proposal_contract" in json.loads(extra):
        return _proposal_prompt(common, workspace, extra)
    if role == "candidate" and extra and "implementation_contract" in json.loads(extra):
        return _candidate_prompt(common, workspace, extra)
    if role == "performance":
        return _performance_prompt(common, workspace, extra)
    if role in ("hypothesis", "candidate", "diagnosis"):
        return _search_prompt(common, workspace, extra, role)
    return _diagnosis_prompt(common, workspace, extra)
