# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Versioned handoff shared by idea agents, implementers, and the search harness."""

SCHEMA_VERSION = 1
REQUIRED_IDEA = (
    "proposed_change",
    "supporting_evidence",
    "falsification_condition",
    "expected_mechanism",
)


def contract(proposal_id, parent):
    return {
        "schema_version": SCHEMA_VERSION,
        "proposal_id": proposal_id,
        "parent_candidate": parent["id"],
        "parent_sha256": parent["sha256"],
    }


def normalize_evidence(value):
    if (
        isinstance(value, list)
        and value
        and all(isinstance(line, str) and line.strip() for line in value)
    ):
        return "\n".join(line.strip() for line in value)
    return value


def _proposal_evidence(proposal):
    entries = {}
    for key in (
        "expected_mechanism",
        "risks",
        "falsification_condition",
        "supporting_evidence",
    ):
        entries[key] = proposal[key]
    return entries


def normalize_foundation_handoff(raw, proposal):
    """Bind nested architecture metadata to the already validated proposal contract."""
    if not isinstance(raw, dict):
        raise ValueError("foundation proposal requires an architecture object")
    architecture = {
        **_proposal_evidence(proposal),
        **raw,
    }
    for key in ("parent", "parent_candidate"):
        if key in architecture and architecture[key] != proposal["parent_candidate"]:
            raise ValueError("architecture parent mismatch")
    architecture.setdefault("parent_candidate", proposal["parent_candidate"])
    architecture.setdefault("kind", "foundation")
    change = architecture.setdefault(
        "architectural_change",
        raw.get("replacement_architecture")
        or raw.get("name")
        or proposal["proposed_change"],
    )
    architecture.setdefault(
        "affected_case_classes", proposal["expected_affected_cases"]
    )
    for key, alias in (
        ("change_type", "foundation_type"),
        ("host_tiling_changes", "host_plan"),
        ("kernel_changes", "kernel_plan"),
        ("launch_changes", "launch_plan"),
        ("affected_computational_files", "computational_files"),
    ):
        if key not in architecture and alias in raw:
            architecture[key] = raw[alias]
    if not isinstance(change, str):
        raise ValueError("architectural_change must be a string")
    return architecture


def _has_open_case_ids(cases, allowed_cases):
    if not isinstance(cases, list) or not cases:
        return False
    return not (
        any((not isinstance(case, str) or case not in allowed_cases for case in cases))
        or len(set(cases)) != len(cases)
    )


def validate_proposal(raw, expected, allowed_cases, *, structured=False):
    if not isinstance(raw, dict):
        raise ValueError("proposal handoff must be an object")
    for key, value in expected.items():
        if raw.get(key) != value:
            raise ValueError(f"proposal {key} does not match its sealed input")
    decision = raw.get("decision")
    if decision == "no_go":
        reason = raw.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("no_go proposal requires a reason")
        return {**expected, "decision": decision, "reason": reason.strip()}
    if decision != "go":
        raise ValueError("proposal decision must be go or no_go")
    if structured:
        raw = {
            **raw,
            "supporting_evidence": normalize_evidence(raw.get("supporting_evidence")),
        }
    idea = {}
    for key in REQUIRED_IDEA:
        value = raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"go proposal requires nonempty {key}")
        idea[key] = value.strip()
    cases = raw.get("expected_affected_cases")
    if not _has_open_case_ids(cases, allowed_cases):
        raise ValueError("proposal affected cases must be unique open case IDs")
    return {
        **expected,
        "decision": decision,
        **idea,
        "expected_affected_cases": cases,
        "risks": raw.get("risks", ""),
        "evidence_status": raw.get("evidence_status", "inference"),
    }


def validate_implementation(raw, expected):
    if not isinstance(raw, dict):
        raise ValueError("implementation handoff must be an object")
    for key, value in expected.items():
        if raw.get(key) != value:
            raise ValueError(f"implementation {key} does not match its proposal")
    if raw.get("decision") not in ("implemented", "no_go"):
        raise ValueError("implementation decision must be implemented or no_go")
    if raw["decision"] == "no_go":
        reason = raw.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("implementation no_go requires a reason")
    elif not isinstance(raw.get("summary"), str) or not raw["summary"].strip():
        raise ValueError("implemented candidate requires a summary")
    return raw
