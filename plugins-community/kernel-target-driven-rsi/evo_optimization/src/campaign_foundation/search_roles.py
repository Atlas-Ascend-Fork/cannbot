# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Role budgets, handoffs and evidence used by kernel search."""

import json
from pathlib import Path
from .agent_runner import read_role_usage
from .state import _digest
from .execution import CodexAdapter


SEARCH_DEFAULTS = json.loads(
    (Path(__file__).resolve().parents[3] / "config" / "search-defaults.json").read_text(
        encoding="utf-8"
    )
)


_ROLE_TOKENS = SEARCH_DEFAULTS["planned_role_tokens"]


DEFAULT_ROLE_BUDGETS = {
    role: _ROLE_TOKENS[role]
    for role in ("performance", "hypothesis", "candidate", "diagnosis")
}


FOUNDATION_ROLE_BUDGETS = {
    role: _ROLE_TOKENS[role] for role in ("architecture", "foundation")
}


def _single_hypothesis(output):
    """Accept a single proposal wrapped by a role's hypotheses array."""
    if "hypotheses" not in output:
        return output
    proposals = output["hypotheses"]
    if (
        not isinstance(proposals, list)
        or len(proposals) != 1
        or not isinstance(proposals[0], dict)
    ):
        raise ValueError("hypothesis handoff must contain exactly one proposal")
    return proposals[0]


def _is_diagnostic_analysis(raw):
    if not (
        isinstance(raw, dict)
        and isinstance(raw.get("summary"), str)
        and raw["summary"].strip()
    ):
        return False
    if not (
        isinstance(raw.get("observations"), list)
        and raw["observations"]
        and all(
            (
                isinstance(x, dict)
                and isinstance(x.get("claim"), str)
                and x["claim"].strip()
                and isinstance(x.get("evidence"), str)
                and x["evidence"].strip()
                for x in raw["observations"]
            )
        )
    ):
        return False
    return (
        all((isinstance(raw.get(k), list) for k in ("inferences", "unknowns")))
        and "proposed_change" not in raw
    )


def _diagnostic_analysis(raw, evidence):
    """Keep a proposal-shaped performance handoff out of the idea stage."""
    keys = ("summary", "observations", "inferences", "unknowns")
    if _is_diagnostic_analysis(raw):
        return {key: raw[key] for key in keys} | {"format_status": "valid"}
    top = evidence["all_cases"][:2]
    return {
        "summary": (
            f"Official score {evidence['official_score']:.4f}; target gap "
            f"{evidence['target_gap_points']:.4f} points. The two largest "
            f"case gains to their modeled hardware anchors total "
            f"{evidence['top_two_gain_to_hw_points']:.4f} points."
        ),
        "observations": [
            {
                "claim": f"{case['case_id']} measured {case['elapsed_us']} us",
                "evidence": evidence["report"],
            }
            for case in top
        ],
        "inferences": [],
        "unknowns": ["The performance role did not return a diagnostic handoff."],
        "format_status": "controller_fallback",
    }


def _affected_case_ids(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [*value.get("primary", []), *value.get("secondary", [])]
    return []


def _same_idea(first, second):
    """Use a pinned action identity when present, otherwise compare normalized changes."""
    first_action = first.get("action", {})
    second_action = second.get("action", {})
    if first_action.get("change") and second_action.get("change"):
        return first_action["change"] == second_action["change"] and first_action.get(
            "scope"
        ) == second_action.get("scope")

    def normalize(value):
        return " ".join(
            (
                value
                if isinstance(value, str)
                else json.dumps(value, sort_keys=True, ensure_ascii=False)
            )
            .casefold()
            .split()
        )

    return normalize(first["proposed_change"]) == normalize(second["proposed_change"])


def _operator_source_changed(parent, candidate):
    before = Path(parent) / "csrc" / "ops"
    after = Path(candidate) / "csrc" / "ops"
    names = {p.relative_to(before) for p in before.rglob("*") if p.is_file()}
    names.update(p.relative_to(after) for p in after.rglob("*") if p.is_file())
    return bool(names) and any(
        (before / name).read_bytes() != (after / name).read_bytes()
        if (before / name).is_file() and (after / name).is_file()
        else True
        for name in names
    )


def _fixed_scaffold_changed(parent, candidate):
    roots = (Path(parent), Path(candidate))
    files = [
        {
            p.relative_to(root)
            for p in root.rglob("*")
            if p.is_file() and p.relative_to(root).parts[:2] != ("csrc", "ops")
        }
        for root in roots
    ]
    return files[0] != files[1] or any(
        (roots[0] / name).read_bytes() != (roots[1] / name).read_bytes()
        for name in files[0]
    )


def _coding_feedback(exc, campaign, candidate_id, source):
    parts = [str(exc)]
    logdir = getattr(exc, "logdir", None)
    if logdir:
        for name in ("stderr.log", "stdout.log"):
            path = Path(logdir) / name
            if path.is_file():
                parts.append(f"{name}:\n{path.read_text(errors='replace')[-12000:]}")
    result = campaign.root / "preflight" / candidate_id / "result.json"
    if result.is_file():
        try:
            payload = json.loads(result.read_text())
        except (ValueError, OSError):
            payload = None
        if payload and payload.get("source_sha256") == _digest(source):
            parts.append(
                f"preflight result:\n{result.read_text(errors='replace')[-12000:]}"
            )
    return "\n".join(parts)


class CodexSearchAgent:
    """Role output is a concise handoff.json; raw agent events remain in commands/."""

    def __init__(self, campaign, executable="codex"):
        self.adapter = CodexAdapter(campaign, executable)
        self.campaign = campaign

    def role(self, name, workspace, payload, *, timeout_s=None):
        workspace.mkdir(parents=True, exist_ok=True)
        handoff = workspace / "handoff.json"
        handoff.unlink(missing_ok=True)
        logdir = self.adapter.role(
            name, workspace, json.dumps(payload, sort_keys=True), timeout_s=timeout_s
        )
        if not handoff.is_file():
            raise RuntimeError(f"{name} did not write handoff.json")
        output = json.loads(handoff.read_text())
        usage = read_role_usage(logdir)
        if not isinstance(usage, dict):
            raise RuntimeError(f"{name} agent usage missing from completed event")
        output["usage"] = usage
        return output, logdir
