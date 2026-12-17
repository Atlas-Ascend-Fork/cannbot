# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Consume the shared validator report without implementing scheduling checks."""

import hashlib
from collections import Counter

from .plan_semantics import load_semantic_plan, parse_plan


ACTIONS = {
    "invalid": "repair_schedule_before_comparison",
    "conditional": "resolve_validation_conditions",
    "valid": "review_timing_evidence",
}


def load_schedule_plan(path):
    payload = path.read_bytes()
    return parse_plan(payload), hashlib.sha256(payload).hexdigest()


def timing_basis(template, timing_evidence=None):
    """Summarize declared evidence only. Swimlane expands repeats and measures spans."""
    basis = {
        "clock": template.get("clock"),
        "scenario": template.get("scenario"),
        "reference_frequency_mhz": template.get("reference_frequency_mhz"),
        "unknowns": len(template.get("unknowns", [])),
    }
    # Only the validator sees resolved cost_ref, repeats and the physical clock.
    # Older reports have no such evidence; do not infer it from the rendering.
    basis["timing_evidence"] = timing_evidence
    if template.get("repeat"):
        basis["coverage"] = "query_expanded_plan"
    if isinstance(timing_evidence, dict) and "service_evidence" in timing_evidence:
        return {
            **basis,
            "coarse_tasks": timing_evidence.get("coarse_tasks"),
            "service_evidence": timing_evidence["service_evidence"],
        }
    if template.get("repeat"):
        return basis
    tasks = template.get("tasks", [])
    evidence = Counter()
    for task in tasks:
        for instance in task.get("instances", []):
            services = instance.get("events", [])
            evidence.update(
                (event.get("cost") or {}).get("evidence", "unknown")
                for event in services
                if event.get("kind") == "service"
            )

    return {
        **basis,
        "coarse_tasks": sum(not task.get("instances") for task in tasks),
        "service_evidence": dict(evidence),
    }


def _match_templates(plan, report, template):
    templates = plan.get("templates", [plan])
    expected = [(item.get("id"), item.get("revision")) for item in templates]
    observed = report.get("templates", [report])
    if not isinstance(observed, list) or not all(
        isinstance(item, dict) for item in observed
    ):
        raise ValueError("validation report has invalid template results")
    actual = [
        (row.get("id", row.get("template")), row.get("revision")) for row in observed
    ]
    duplicates = len(actual) != len(set(actual)) or len(expected) != len(set(expected))
    if not actual or duplicates or set(actual) != set(expected):
        raise ValueError("stale validation report: template or revision mismatch")
    if "templates" in report and "status" in report:
        statuses = {row.get("status") for row in observed}
        aggregate = next((value for value in ACTIONS if value in statuses), None)
        if not statuses <= ACTIONS.keys() or aggregate != report["status"]:
            raise ValueError("validation status contradicts template results")
    if template is not None and not any(
        candidate == template for candidate, _ in expected
    ):
        raise ValueError(f"unknown validation template {template}")
    return templates, expected, observed, actual


def _check_diagnostics(result):
    status = result.get("status")
    diagnostics = result.get("diagnostics")
    if (
        status not in ACTIONS
        or not isinstance(diagnostics, list)
        or any(
            not isinstance(row, dict) or not row.get("code") or not row.get("severity")
            for row in diagnostics
        )
    ):
        raise ValueError(
            "validation report is missing a structured status or diagnostics"
        )
    if status != "invalid" and any(d["severity"] == "error" for d in diagnostics):
        raise ValueError("validation status contradicts error diagnostics")
    if status == "valid" and any(
        d["severity"] == "warning" and d.get("category") != "projection"
        for d in diagnostics
    ):
        raise ValueError("validation status contradicts schedule warnings")
    return status, diagnostics


def validation_feedback(plan, report, input_sha256, template=None):
    if report.get("version") != 1:
        raise ValueError("unsupported schedule validation report version")
    if not report.get("input_sha256"):
        raise ValueError("validation report is missing the input SHA-256")
    if report["input_sha256"] != input_sha256:
        raise ValueError("stale validation report: input SHA-256 mismatch")

    templates, expected, observed, actual = _match_templates(plan, report, template)

    rows = []
    for (key, revision), result in zip(actual, observed):
        if template is not None and key != template:
            continue
        status, diagnostics = _check_diagnostics(result)

        source = templates[expected.index((key, revision))]
        if status == "valid" and not source.get("schedule_contract"):
            raise ValueError(
                "a plan without a schedule contract cannot have valid status"
            )
        rows.append(
            {
                "id": key,
                "revision": revision,
                "status": status,
                "diagnostics": diagnostics[:8],
                "omitted_diagnostics": max(0, len(diagnostics) - 8),
                "action": ACTIONS[status],
                "timing_basis": (
                    timing_basis(source, result.get("timing_evidence"))
                    if status != "invalid"
                    else None
                ),
                "eligible_for_verified_ranking": False,
            }
        )
    severity = next(k for k in ACTIONS if any(row["status"] == k for row in rows))
    return {
        "status": severity,
        "input_sha256": input_sha256,
        "action": ACTIONS[severity],
        # Retain the old key for consumers. A single report cannot prove that
        # workloads, completion boundaries and cost models match across plans.
        "eligible_for_verified_ranking": False,
        "templates": rows,
    }


def read_validation(plan_path, report_path, template=None):
    plan, input_sha256 = load_schedule_plan(plan_path)
    return validation_feedback(
        plan, load_semantic_plan(report_path), input_sha256, template
    )
