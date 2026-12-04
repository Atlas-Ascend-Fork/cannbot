# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run and resume proposal rounds against a fixed parent candidate."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import shutil
from .state import _digest
from .execution import CannBenchSteps, _require_own_kernel
from .decisions import affected_opportunity
from .foundation import (
    sealed_contract,
    validate_architecture,
    prepare_fresh_source,
    verify_generated,
    computational_files,
)
from .proposals import (
    contract as proposal_contract,
    normalize_foundation_handoff,
    validate_proposal,
    validate_implementation,
)
from .actions import SEARCH_AXES, admit_action, semantic_key
from .mechanisms import (
    normalized_source_digest,
    pipe_signal,
    proposal_pipe_rank,
    static_conformance,
)
from .process import CommandFailed, DirtyEnvironment
from .search_roles import (
    SEARCH_DEFAULTS,
    _diagnostic_analysis,
    _same_idea,
    _operator_source_changed,
    _fixed_scaffold_changed,
    _coding_feedback,
    CodexSearchAgent,
)


def _confirmed_slots(search, current):
    items = []
    for s in current["slots"]:
        if s.get("evaluation_state") != "succeeded" or bool(
            search.is_provisional(s["candidate"])
        ):
            continue
        items.append(s)
    return items


def _competing_proposals(current, slot):
    items = []
    for other in current["slots"]:
        if not (
            other is not slot and other.get("proposal", {}).get("decision") == "go"
        ):
            continue
        items.append(other["proposal"])
    return items


def _detached_candidates(search, attached, source_hash, parent):
    items = []
    for c in search.campaign.candidates():
        if not (
            c["id"] != parent["id"]
            and c["id"] not in attached
            and (c["sha256"] == source_hash)
        ):
            continue
        items.append(c)
    return items


def _matching_implementations(rounds, proposal, slot, current):
    for past in rounds:
        for other in past["slots"]:
            if other is slot:
                continue
            yield (
                (
                    other.get("evaluation_state") == "succeeded"
                    or (
                        past is current
                        and other.get("status") in ("proposed", "submitted")
                    )
                    or (
                        other.get("status") == "coding_blocked"
                        and proposal.get("action")
                    )
                )
                and other.get("proposal", {}).get("decision") == "go"
                and _same_idea(other["proposal"], proposal)
            )


def _past_proposal_results(rounds, current):
    items = []
    for past in rounds:
        if past is current:
            continue
        for slot in past["slots"]:
            if not slot.get("proposal"):
                continue
            items.append(
                {
                    **slot["proposal"],
                    "status": slot["status"],
                    "evaluation_state": slot.get("evaluation_state"),
                    "official_score": slot.get("official_score"),
                    "reason": slot.get("reason"),
                    "error": slot.get("error"),
                    "diagnosis": slot.get("diagnosis"),
                }
            )
    return items


def _summarize_other_proposals(current, slot):
    items = []
    for other in current["slots"]:
        if not (
            other is not slot and other.get("proposal", {}).get("decision") == "go"
        ):
            continue
        items.append(
            {
                "proposal_id": other["proposal"]["proposal_id"],
                "proposed_change": other["proposal"]["proposed_change"],
                "expected_affected_cases": other["proposal"]["expected_affected_cases"],
                "action_trial_key": other["proposal"]
                .get("action", {})
                .get("trial_key"),
                "status": other["status"],
            }
        )
    return items


def _is_distinct_proposal(search, proposal, slot, ideas):
    if not (proposal and proposal.get("decision") == "go"):
        return False
    return bool(
        slot["status"]
        not in ("duplicate", "duplicate_source", "blocked", "invalid", "no_go")
        and (
            search.settings.proposal_axes
            or not any((_same_idea(proposal, old) for old in ideas))
        )
    )


def _matches_previous_trial(trial, parent, protocol, key):
    if not (
        trial["parent_source_sha256"] == parent["sha256"]
        and trial["measurement_protocol"] == protocol
    ):
        return False
    return (
        not trial.get("handoff_only_failure")
        and semantic_key((trial.get("hypothesis") or {}).get("action", {})) == key
    )


def _should_recheck_blocked_action(other, round_, current, slot, proposal):
    if other["status"] != "blocked":
        return False
    return (
        round_ is not current
        or slot["status"] == "blocked"
        or proposal["action"]["status"] == "available"
    )


@dataclass(frozen=True)
class RoundEvidence:
    """Evidence captured for the fixed parent before any proposal is generated."""

    parent: dict
    source: Path
    base: Path
    simulator: dict | None
    device_profile: dict | None
    evidence: dict
    priorities: list
    history: list
    signal: dict
    analysis: dict


def _add_axis_retry_guidance(retry_payload, current, parent, axis):
    retry_payload["handoff_schema_reminder"] = (
        "For go, proposed_change, supporting_evidence, falsification_condition and "
        "expected_mechanism must be nonempty strings. Include action even without a catalog "
        "(use family_id custom and "
        "catalog_revision null). Copy all action_identity fields, catalog_revision, "
        "family_id (or custom) and scope into action. Use change {decision, from, to}. Choose decision from "
        "search_axis.decisions. Encode settings as typed integers, booleans, symbolic names "
        "or a flat map with the same typed keys in from and to. If restricted to a "
        "runtime dispatch path, include change.when as a flat map of actual dispatch "
        "conditions (such as dtype or min_elements). Use stable names for "
        "settings, independent of C++ identifiers. Include every independently changed "
        "setting in coordinated plans. Include source_checks with path, contains "
        "and present for actual additions or removals. Include source_invariants (an empty "
        "list is allowed) for code fragments that must stay present or absent, "
        "with the same fields. The controller "
        "checks invariants on both parent and candidate. Use valid_precondition_examples "
        "or documented source_property/UB hardware_check preconditions."
    )
    if current["scope"] == "foundation":
        retry_payload["architecture_fields"] = {
            "kind": "foundation",
            "parent_candidate": parent["id"],
            "allowed_change_types": SEARCH_AXES[axis]["foundation_types"],
            "required": [
                "change_type",
                "affected_computational_files",
                "host_tiling_changes",
                "kernel_changes",
                "launch_changes",
            ],
            "instruction": "Use the listed field names inside architecture. "
            "Choose affected_computational_files from computational_files.",
        }


def _coding_attempt(slot, payload):
    attempt = slot.get("coding_attempts", 0)
    retry_payload = (
        {
            **payload,
            "repair_attempt": attempt,
            "repair_feedback": slot["repair_feedback"],
        }
        if attempt
        else payload
    )
    return attempt, retry_payload


class ProposalRounds:
    """Run and resume proposal rounds against a fixed parent candidate."""

    @staticmethod
    def _proposal_retry_payload(payload, slot, current, parent, axis):
        retry_payload = {
            **payload,
            "rejected_ideas": slot.get("rejected_ideas", []),
            "handoff_schema_reminder": (
                "For a go decision, proposed_change, "
                "supporting_evidence, falsification_condition, and expected_mechanism "
                "must be nonempty strings. Action change.from and change.to must be "
                "one scalar each (integer, boolean, or a short nonempty string) of "
                "the same type; change.to must appear on a changed computational "
                "source line. Put any multi-part plan in proposed_change instead. "
                "For source_property, expected must be "
                "a boolean, path must name an existing csrc/ops/ file, and contains "
                "must be a literal substring of at most 256 characters. For "
                "hardware_check, provide a complete ub_plan; it checks only aligned "
                "UB capacity, not launch legality or numerical correctness. Never "
                "encode a prose proof as expected or use unsupported check kinds."
            ),
            "valid_precondition_examples": [
                {
                    "name": "pinned_parent",
                    "kind": "parent_source_sha256",
                    "expected": parent["sha256"],
                }
            ],
        }
        if axis:
            _add_axis_retry_guidance(retry_payload, current, parent, axis)
        return retry_payload

    def _refresh_blocked_actions(self):
        """Recheck durable blocked slots when controller evidence has appeared."""
        changed = False
        for round_ in self.data.get("proposal_rounds", []):
            parent = next(
                (c for c in self.campaign.candidates() if c["id"] == round_["parent"]),
                None,
            )
            if not parent:
                continue
            for slot in round_["slots"]:
                proposal = slot.get("proposal") or {}
                if slot.get("status") != "blocked" or not proposal.get("action"):
                    continue
                refreshed = self._readmit_blocked_slot(proposal, parent, slot)
                if refreshed["status"] == "available":
                    self._apply_refreshed_action(
                        proposal, refreshed, round_, slot, parent
                    )
                    changed = True
        if changed:
            self.data["status"] = "running"
            self.save_state()
        return changed

    def _accepted_ideas(self):
        """Count unique, actionable proposals, including failed implementations."""
        ideas = []
        for round_ in self.data.get("proposal_rounds", []):
            for slot in round_["slots"]:
                if round_.get("scope") == "foundation":
                    continue
                proposal = slot.get("proposal")
                if (
                    self.settings.proposal_axes
                    and slot.get("evaluation_state") != "succeeded"
                ):
                    continue
                if _is_distinct_proposal(self, proposal, slot, ideas):
                    ideas.append(proposal)
        return ideas

    def _idea_goal_complete(self):
        return bool(
            self.settings.target_ideas
            and len(self._accepted_ideas()) >= self.settings.target_ideas
            and not any(
                r["status"] == "running" for r in self.data.get("proposal_rounds", [])
            )
        )

    def _finish_idea_goal(self):
        best = self.best_candidate()
        self.data["ideas_generated"] = len(self._accepted_ideas())
        self.data["best_candidate"] = best["id"] if best else None
        self.data["best_official_score"] = best["score"] if best else None
        if best and best["score"] >= self.campaign.config.target_score:
            self.campaign.finish_target_search(best["id"])
        self.data["status"] = "idea target reached"
        self.save_state()

    def _reserved_foundation_rounds(self):
        return sum(
            r.get("scope") == "foundation" for r in self.data.get("proposal_rounds", [])
        )

    def _round_slots(self, rounds, count, scope):
        slots = [{"number": i, "status": "new"} for i in range(1, count + 1)]
        axes = self.settings.proposal_axes
        if axes:
            if scope == "foundation":
                axes = [axis for axis in axes if axis != "tiling"] + [
                    axis for axis in axes if axis == "tiling"
                ]
            used = sum(len(r["slots"]) for r in rounds if r.get("scope") == scope)
            for offset, slot in enumerate(slots, used):
                slot["axis"] = axes[offset % len(axes)]
        return slots

    def _duplicate_trial(self, proposal, current, slot, parent):
        key = semantic_key(proposal["action"])
        protocol = self._measurement_protocol()
        for trial in self.data.get("prior_trials", []):
            if _matches_previous_trial(trial, parent, protocol, key):
                return trial["proposal_id"]
        for round_ in self.data["proposal_rounds"]:
            if round_["parent_sha256"] != parent["sha256"]:
                continue
            for other in round_["slots"]:
                if other is slot or other["status"] not in (
                    "proposed",
                    "submitted",
                    "evaluated",
                    "coding_blocked",
                    "blocked",
                    "duplicate_source",
                ):
                    continue
                if _should_recheck_blocked_action(
                    other, round_, current, slot, proposal
                ):
                    continue
                previous = other.get("proposal") or {}
                if semantic_key(previous.get("action", {})) == key:
                    return previous["proposal_id"]
        return None

    def _duplicate_source(self, source_hash, parent, normalized_hash=None):
        for trial in self.data.get("prior_trials", []):
            same_normalized = normalized_hash and normalized_hash == trial.get(
                "normalized_source_sha256"
            )
            if trial["candidate_source_sha256"] != source_hash and not same_normalized:
                continue
            if (
                trial["measurement_protocol"] == self._measurement_protocol()
                if self.settings.proposal_axes
                else trial["parent_source_sha256"] == parent["sha256"]
            ):
                return trial["source_state"]
        if self.settings.proposal_axes:
            attached = {b.get("candidate") for b in self.data["branches"]} | {
                self.data["baseline"]["candidate"]
            }
            cached = {
                branch["candidate"]: branch.get("normalized_source_sha256")
                for branch in self.data["branches"]
                if branch.get("candidate")
            }
            for row in self.campaign.candidates():
                if row["id"] not in attached:
                    continue
                if row["sha256"] == source_hash:
                    return row["id"]
                if normalized_hash and normalized_hash == (
                    cached.get(row["id"])
                    or normalized_source_digest(Path(row["snapshot"]))
                ):
                    return row["id"]
        return None

    def _can_finish_committed_foundation(self):
        pending = next(
            (b for b in self.data["branches"] if b.get("status") == "generating"), None
        )
        return bool(
            pending
            and any(
                r["role"] == "foundation"
                and r.get("input_hash")
                and r["prompt"].get("selected_architecture") == pending["architecture"]
                and r["prompt"].get("file_boundary") == pending["boundary"]
                for r in self.data["roles"]
            )
        )

    def _run_proposal_rounds(self):
        """Generate independent ideas from one parent, then evaluate each serially."""
        while not self.campaign.is_complete() and not self._idea_goal_complete():
            rounds = self.data.setdefault("proposal_rounds", [])
            current = self._resume_or_create_round(rounds)
            if current is None:
                break
            context = self._prepare_round_evidence(rounds, current)
            if context is None:
                break
            if not self._collect_round_proposals(rounds, current, context):
                return self.data
            if not self._evaluate_round_proposals(current, context):
                return self.data
            if not self._finish_round(rounds, current):
                break
        if self.settings.proposal_axes:
            self.data["ideas_generated"] = len(self._accepted_ideas())
        if self.campaign.is_complete():
            self.data["status"] = "complete"
        elif self._idea_goal_complete():
            self._finish_idea_goal()
        self.save_state()
        return self.data

    def _resume_or_create_round(self, rounds):
        current = next((r for r in rounds if r["status"] == "running"), None)
        if current is not None:
            return current
        reason = self.budget_stop_reason()
        if reason:
            self.data["status"] = reason
            return None
        foundation = (
            self._reserved_foundation_rounds() < self.settings.foundation_trials
        )
        parent = (
            self._foundation_parent()
            if foundation or self.settings.parent_policy == "baseline"
            else self.best_candidate()
        )
        if parent is None or parent["state"] != "succeeded":
            self.data["status"] = "no eligible parent"
            return None
        slots = min(
            self.settings.proposals_per_round,
            self.campaign.config.max_candidates - len(self.campaign.candidates()),
            self.campaign.config.max_cycles
            - sum(c["cycles"] for c in self.campaign.candidates()),
        )
        if foundation:
            slots = 1
        elif self.settings.target_ideas:
            slots = min(slots, self.settings.target_ideas - len(self._accepted_ideas()))
        number = len(rounds) + 1
        scope = "foundation" if foundation else "local"
        current = {
            "number": number,
            "parent": parent["id"],
            "parent_sha256": parent["sha256"],
            "status": "running",
            "slots": self._round_slots(rounds, slots, scope),
        }
        if self.settings.proposal_axes:
            current["scope"] = scope
        rounds.append(current)
        self.save_state()
        return current

    def _prepare_round_evidence(self, rounds, current):
        parent = next(
            c for c in self.campaign.candidates() if c["id"] == current["parent"]
        )
        if (
            parent["sha256"] != current["parent_sha256"]
            or parent["state"] != "succeeded"
        ):
            raise ValueError(
                "proposal round parent changed or did not pass the full gate"
            )
        source = Path(parent["snapshot"])
        captured = self._collect_parent_evidence(parent)
        if captured is None:
            return None
        simulator, device_profile = captured
        base = self.root / "rounds" / f"{current['number']:03d}"
        evidence = self._official_evidence(parent)
        priorities = evidence["all_cases"]
        history = self.data.get("prior_trials", []) + _past_proposal_results(
            rounds, current
        )
        signal = pipe_signal(simulator)
        performance_payload = self._round_performance_payload(
            parent,
            source,
            priorities,
            evidence,
            simulator,
            device_profile,
            signal,
            history,
        )
        analysis = self._round_analysis(current, base, performance_payload, evidence)
        if analysis is None:
            return None
        return RoundEvidence(
            parent=parent,
            source=source,
            base=base,
            simulator=simulator,
            device_profile=device_profile,
            evidence=evidence,
            priorities=priorities,
            history=history,
            signal=signal,
            analysis=analysis,
        )

    def _collect_round_proposals(self, rounds, current, context):
        for slot in current["slots"]:
            if slot["status"] == "new" and not self._collect_slot_idea(
                rounds, current, slot, context
            ):
                return False
        return True

    def _evaluate_round_proposals(self, current, context):
        parent = context.parent
        base = context.base
        for slot in sorted(
            current["slots"],
            key=lambda item: (
                -item.get("proposal", {}).get("selector_rank", (0, 0, 0, ""))[0],
                -item.get("proposal", {}).get("selector_rank", (0, 0, 0, ""))[1],
                -item.get("proposal", {}).get("selector_rank", (0, 0, 0, ""))[2],
                item["number"],
            ),
        ):
            if self.campaign.is_complete() and not self.settings.target_ideas:
                break
            if slot["status"] not in ("proposed", "submitted"):
                continue
            proposal = slot["proposal"]
            workspace = base / f"slot-{slot['number']}"
            branch_source = workspace / "source"
            if slot["status"] == "proposed":
                if not self._submit_proposed_slot(
                    context, slot, proposal, workspace, branch_source
                ):
                    return False
                if slot["status"] != "submitted":
                    continue
            if not self._evaluate_submitted_slot(slot, proposal, parent, workspace):
                return False
        return True

    def _finish_round(self, rounds, current):
        self._rank_round_winner(current)
        if any(s["status"] == "evaluated" for s in current["slots"]):
            return True
        return self._finish_unevaluated_round(rounds, current)

    def _finish_unevaluated_round(self, rounds, current):
        if current.get("scope") == "foundation":
            return True
        blocked = any(s["status"] == "blocked" for s in current["slots"])
        if self.settings.proposal_axes:
            unproductive = []
            for past in reversed(rounds):
                if past.get("scope") != "local" or any(
                    s["status"] == "evaluated" for s in past["slots"]
                ):
                    break
                unproductive.extend(past["slots"])
            if len({s["axis"] for s in unproductive}) < len(
                self.settings.proposal_axes
            ):
                return True
            blocked = any(s["status"] == "blocked" for s in unproductive)
        if self.settings.target_ideas and not blocked:
            attempts = sum(
                s.get("idea_attempts", 0) for r in rounds for s in r["slots"]
            )
            if (
                attempts
                >= SEARCH_DEFAULTS["idea_attempts_per_target"]
                * self.settings.target_ideas
            ):
                self.data["status"] = "distinct idea generation exhausted"
                return False
            return True
        self.data["status"] = (
            "waiting_for_evidence"
            if blocked
            else "no_go: proposal round produced no evaluable candidate"
        )
        return False

    def _proposal_payload(self, current, slot, context, expected):
        prior_slots = _summarize_other_proposals(current, slot)
        payload = {
            "parent": context.parent["id"],
            "parent_source": str(context.source),
            "proposal_contract": expected,
            "analysis": context.analysis,
            "case_priorities": context.priorities,
            "official_evidence": context.evidence,
            "simulator_evidence": context.simulator,
            "device_profile_evidence": context.device_profile,
            "pipe_signal": context.signal,
            "search_brief": self.settings.search_brief,
            "tested_hypotheses": context.history,
            "reserved_round_ideas": prior_slots,
            "recipes": self.data.get("recipes", []),
            "scoped_no_gos": self.data.get("scoped_no_gos", []),
            "catalog_revision": self.data.get("catalog_revision"),
            "idea_families": self.data.get("idea_families", []),
            "action_identity": {
                "schema_version": 2 if slot.get("axis") else 1,
                "operator": self.campaign.config.operator,
                "contract_sha256": self.campaign.config.task_hashes["proto.yaml"],
                "bench_commit": self.campaign.config.bench_commit,
                "soc": self.campaign.config.soc,
                "cann_version": self.campaign.config.cann_version,
                "parent_candidate": context.parent["id"],
                "parent_source_sha256": context.parent["sha256"],
            },
            "allowed_scopes": (
                ["foundation"]
                if self.settings.search_mode == "foundation_only"
                else ["local", "foundation"]
                if self.settings.foundation_enabled
                else ["local"]
            ),
            "instruction": (
                "Create one falsifiable idea distinct from every "
                "reserved round idea and tested hypothesis. "
                "Account for every open case, including those "
                "outside the expected affected set. Estimate "
                "the aggregate score opportunity from the supplied "
                "case rows; state when reaching the target requires "
                "other cases or beating modeled hardware anchors. "
                "Do not inspect sibling slots, edit source, "
                "install, or evaluate. Use exact open case IDs. "
                "Label inferred evidence."
            ),
        }
        return payload

    def _validate_slot_proposal(self, raw, expected, axis, payload, context):
        proposal = validate_proposal(
            raw,
            expected,
            self.campaign.config.case_ids,
            structured=bool(axis),
        )
        if proposal["decision"] == "go":
            proposal["score_opportunity"] = affected_opportunity(
                context.evidence, proposal["expected_affected_cases"]
            )
        if proposal["decision"] == "go" and (axis or self.data.get("catalog_revision")):
            self._admit_proposal_action(raw, context, proposal, axis, payload)
        elif proposal["decision"] == "go":
            proposal["scope"] = raw.get("scope", "local")
            if proposal["scope"] not in payload["allowed_scopes"]:
                raise ValueError("proposal scope is outside search mode")
        if proposal["decision"] == "go":
            self._annotate_proposal_targets(raw, proposal, context, axis)
        return proposal

    def _find_duplicate_proposal(self, proposal, axis, current, parent, slot):
        duplicate_of = None
        if proposal["decision"] == "go":
            if axis:
                duplicate_of = self._duplicate_trial(proposal, current, slot, parent)
            else:
                checked = (
                    self._accepted_ideas()
                    if self.settings.target_ideas
                    else _competing_proposals(current, slot)
                )
                duplicate_of = next(
                    (
                        other["proposal_id"]
                        for other in checked
                        if _same_idea(proposal, other)
                    ),
                    None,
                )
        return duplicate_of

    def _record_slot_proposal(self, rounds, current, slot, proposal, proposal_id, axis):
        duplicate = (
            not axis
            and proposal["decision"] == "go"
            and any(_matching_implementations(rounds, proposal, slot, current))
        )
        if proposal["decision"] == "go" and proposal.get("action"):
            self.data.setdefault("action_ledger", []).append(
                {
                    "event": "admitted" if not duplicate else "duplicate",
                    "proposal_id": proposal_id,
                    "action_id": proposal["action"]["action_id"],
                    "trial_key": proposal["action"]["trial_key"],
                    "status": proposal["action"]["status"],
                }
            )
        if proposal["decision"] == "go" and proposal.get("action", {}).get(
            "status"
        ) in ("blocked", "invalid"):
            slot.update({"proposal": proposal, "status": proposal["action"]["status"]})
        elif duplicate:
            slot.update({"proposal": proposal, "status": "duplicate"})
        else:
            slot.update(
                {
                    "proposal": proposal,
                    "status": "proposed" if proposal["decision"] == "go" else "no_go",
                }
            )
        if self.settings.target_ideas:
            self.data["ideas_generated"] = len(self._accepted_ideas())
        self.save_state()

    def _submit_round_candidate(
        self, slot, parent, workspace, branch_source, source_hash, normalized_hash
    ):
        proposal = slot["proposal"]
        attached = {b["candidate"] for b in self.data["branches"] if b.get("candidate")}
        orphaned = _detached_candidates(self, attached, source_hash, parent)
        if len(orphaned) > 1:
            raise ValueError("ambiguous submitted candidate for proposal recovery")
        cid = orphaned[0]["id"] if orphaned else self.campaign.submit(branch_source)
        row = next(c for c in self.campaign.candidates() if c["id"] == cid)
        branch = {
            "candidate": cid,
            "parent": parent["id"],
            "kind": "proposal",
            "proposal_id": proposal["proposal_id"],
            "hypothesis": proposal,
            "scope": proposal.get("scope", "local"),
            "action_id": proposal.get("action", {}).get("action_id"),
            "trial_key": proposal.get("action", {}).get("trial_key"),
            "source": row["snapshot"],
            "sha256": row["sha256"],
            "workspace": str(workspace),
        }
        if normalized_hash:
            branch["normalized_source_sha256"] = normalized_hash
        self.data["branches"].append(branch)
        slot.update({"candidate": cid, "status": "submitted"})
        if proposal.get("action"):
            self.data.setdefault("action_ledger", []).append(
                {
                    "event": "submitted",
                    "proposal_id": proposal["proposal_id"],
                    "action_id": proposal["action"]["action_id"],
                    "trial_key": proposal["action"]["trial_key"],
                    "candidate": cid,
                }
            )
        self.save_state()

    def _record_action_result(self, slot, parent, row):
        proposal = slot["proposal"]
        cid = slot["candidate"]
        if proposal.get("action"):
            self.data.setdefault("action_ledger", []).append(
                {
                    "event": "evaluated",
                    "proposal_id": proposal["proposal_id"],
                    "action_id": proposal["action"]["action_id"],
                    "trial_key": proposal["action"]["trial_key"],
                    "candidate": cid,
                    "evaluation_state": row["state"],
                    "official_score": row["score"],
                    "report": row["report"],
                }
            )
            comparison = next(
                (
                    t["classification"]
                    for t in self.data.get("near_ties", [])
                    if t["candidate"] == cid
                ),
                None,
            )
            delta = row["score"] - parent["score"] if row["score"] is not None else None
            confirmed_gain = (
                row["state"] == "succeeded"
                and not self.is_provisional(cid)
                and delta > 0
                and (
                    delta > self.settings.near_tie_points
                    or comparison == "confirmed_gain"
                )
            )
            confirmed_loss = (
                row["state"] == "succeeded"
                and delta is not None
                and delta < 0
                and (
                    abs(delta) > self.settings.near_tie_points
                    or comparison == "confirmed_regression"
                )
            )
            self._record_confirmed_recipe(
                confirmed_gain, cid, row, parent, proposal, comparison
            )
            self._record_confirmed_loss(confirmed_loss, cid, row, parent, proposal)

    def _configure_axis_payload(self, axis, payload, current, source, slot):
        payload["search_axis"] = {"name": axis, **SEARCH_AXES[axis]}
        payload["allowed_scopes"] = [current["scope"]]
        payload["measurement_protocol"] = self._measurement_protocol()
        payload.pop("reserved_round_ideas")
        payload["instruction"] = (
            "Propose one falsifiable experiment for the assigned search_axis. "
            + SEARCH_AXES[axis]["instruction"]
            + " Compare against the exact parent. Use the full case set to estimate score opportunity. "
            "Treat trials of the same mechanism on a different parent as evidence. "
            "A contract-preserving, falsifiable mechanism may proceed as a labeled inference "
            "when the measured profile does not isolate its bottleneck. "
            "Return a reasoned no_go if this slot has no defensible experiment."
        )
        if current["scope"] == "foundation":
            payload["sealed_contract"] = sealed_contract(self.campaign.config)
            try:
                payload["computational_files"] = computational_files(
                    source, self.campaign.config.operator
                )
            except ValueError as exc:
                slot.update({"status": "invalid", "reason": str(exc)})
                self.save_state()
                return False
        return True

    def _record_duplicate_idea(self, slot, proposal, duplicate_of, axis, proposal_id):
        slot.setdefault("rejected_ideas", []).append(
            {
                "proposed_change": proposal["proposed_change"],
                "duplicate_of": duplicate_of,
            }
        )
        if slot["idea_attempts"] >= SEARCH_DEFAULTS["max_duplicate_idea_attempts"]:
            slot.update(
                {
                    "proposal": proposal,
                    "status": "duplicate",
                    "reason": f"idea duplicates {duplicate_of} after the duplicate retry budget",
                }
            )
            if axis:
                self.data.setdefault("action_ledger", []).append(
                    {
                        "event": "duplicate",
                        "proposal_id": proposal_id,
                        "action_id": proposal["action"]["action_id"],
                        "trial_key": proposal["action"]["trial_key"],
                        "duplicate_of": duplicate_of,
                    }
                )
            self.save_state()
            return True
        self.save_state()
        return False

    def _collect_slot_idea(self, rounds, current, slot, context):
        parent = context.parent
        source = context.source
        base = context.base
        axis = slot.get("axis")
        proposal_id = f"r{current['number']:03d}-p{slot['number']}"
        expected = proposal_contract(proposal_id, parent)
        workspace = base / f"slot-{slot['number']}"
        payload = self._proposal_payload(current, slot, context, expected)
        if axis and not self._configure_axis_payload(
            axis, payload, current, source, slot
        ):
            return True
        while True:
            attempt = slot.get("idea_attempts", 0)
            attempt_workspace = (
                workspace / "idea"
                if attempt == 0
                else workspace / f"idea-attempt-{attempt + 1}"
            )
            retry_payload = self._proposal_retry_payload(
                payload, slot, current, parent, axis
            )
            reason = self.role_budget("hypothesis", attempt_workspace, retry_payload)
            if reason:
                self.data["status"] = reason
                self.save_state()
                return False
            raw = self.run_role("hypothesis", attempt_workspace, retry_payload)
            slot["idea_attempts"] = attempt + 1
            try:
                proposal = self._validate_slot_proposal(
                    raw, expected, axis, payload, context
                )
            except ValueError as exc:
                if self._record_rejected_idea(slot, exc):
                    break
                continue
            duplicate_of = self._find_duplicate_proposal(
                proposal, axis, current, parent, slot
            )
            if duplicate_of is None:
                break
            if self._record_duplicate_idea(
                slot, proposal, duplicate_of, axis, proposal_id
            ):
                break
        if slot["status"] in ("duplicate", "invalid"):
            return True
        self._record_slot_proposal(rounds, current, slot, proposal, proposal_id, axis)
        return True

    def _record_selected_action(self, proposal, slot, parent):
        if proposal.get("action") and not slot.get("selected"):
            self.data.setdefault("action_ledger", []).append(
                {
                    "event": "selected",
                    "proposal_id": proposal["proposal_id"],
                    "action_id": proposal["action"]["action_id"],
                    "trial_key": proposal["action"]["trial_key"],
                    "parent_source_sha256": parent["sha256"],
                }
            )
            slot["selected"] = True
            self.save_state()

    def _build_implementation_payload(
        self, context, slot, proposal, branch_source, expected
    ):
        parent = context.parent
        source = context.source
        simulator = context.simulator
        boundary = None
        foundation = proposal.get("scope") == "foundation"
        if foundation:
            boundary = slot.get("boundary")
            if boundary is None:
                boundary = prepare_fresh_source(
                    source, branch_source, self.campaign.config.operator
                )
                slot["boundary"] = boundary
                self.save_state()
            payload = {
                "sealed_contract": sealed_contract(self.campaign.config),
                "selected_architecture": proposal["architecture"],
                "file_boundary": boundary,
                "proposal": proposal,
                "implementation_contract": expected,
                "instruction": (
                    "Regenerate every computational file from this "
                    "fresh scaffold. Preserve fixed files."
                ),
            }
            role = "foundation"
        else:
            if not branch_source.exists():
                shutil.copytree(source, branch_source)
            payload = {
                "parent": parent["id"],
                "parent_source": str(source),
                "proposal": proposal,
                "implementation_contract": expected,
                "simulator_evidence": simulator,
                "search_brief": self.settings.search_brief,
                "scope": "Edit only this source copy; do not inspect siblings, install, or evaluate.",
            }
            role = "candidate"
        return payload, role, boundary

    def _check_source_action(self, slot, proposal, source, branch_source):
        if not _operator_source_changed(source, branch_source):
            raise RuntimeError("candidate left operator source unchanged")
        _require_own_kernel(branch_source, self.campaign.config.operator)
        if proposal.get("action"):
            conformance = static_conformance(
                source,
                branch_source,
                proposal["action"]["change"],
                source_checks=proposal["action"].get("source_checks")
                if slot.get("axis")
                else None,
                source_invariants=proposal["action"].get("source_invariants")
                if slot.get("axis")
                else None,
            )
            slot["conformance"] = conformance
            if conformance["status"] != "passed":
                raise RuntimeError(
                    conformance.get("reason", "static conformance unresolved")
                )

    def _record_coding_failure(self, slot, proposal, branch_source, attempt, exc):
        slot["coding_attempts"] = attempt + 1
        slot["repair_feedback"] = _coding_feedback(
            exc,
            self.campaign,
            f"precheck-{proposal['proposal_id']}",
            branch_source,
        )
        slot["error"] = str(exc)
        self.save_state()
        if slot["coding_attempts"] >= 3:
            slot["status"] = "coding_blocked"
            slot["reason"] = "three implementation attempts failed before submission"
            if proposal.get("action"):
                self.data.setdefault("action_ledger", []).append(
                    {
                        "event": "coding_blocked",
                        "proposal_id": proposal["proposal_id"],
                        "action_id": proposal["action"]["action_id"],
                        "trial_key": proposal["action"]["trial_key"],
                        "attempts": slot["coding_attempts"],
                        "error": slot["error"],
                    }
                )
            self.save_state()
            return False
        return True

    def _precheck_proposal(self, proposal, branch_source):
        if isinstance(self.agent, CodexSearchAgent):
            steps = self.evaluation_steps(f"precheck-{proposal['proposal_id']}")
            if isinstance(steps, CannBenchSteps):
                steps.precheck(branch_source)

    def _submit_proposed_slot(self, context, slot, proposal, workspace, branch_source):
        parent = context.parent
        source = context.source
        self._record_selected_action(proposal, slot, parent)
        expected = proposal_contract(proposal["proposal_id"], parent)
        payload, role, boundary = self._build_implementation_payload(
            context, slot, proposal, branch_source, expected
        )
        foundation = role == "foundation"
        while True:
            attempt, retry_payload = _coding_attempt(slot, payload)
            reason = self.role_budget(role, branch_source, retry_payload)
            if reason:
                self.data["status"] = reason
                self.save_state()
                return False
            handoff = self._implementation_handoff(
                role, branch_source, retry_payload, foundation, expected, slot
            )
            try:
                if not self._verify_slot_handoff(
                    foundation, branch_source, boundary, source, handoff, slot
                ):
                    break
                hashes = self._precheck_slot_source(
                    slot, proposal, source, branch_source, parent
                )
                if hashes is None:
                    break
                source_hash, normalized_hash = hashes
            except (CommandFailed, RuntimeError, ValueError) as exc:
                if isinstance(exc, DirtyEnvironment) or (
                    isinstance(exc, ValueError) and not slot.get("axis")
                ):
                    raise
                if not self._record_coding_failure(
                    slot, proposal, branch_source, attempt, exc
                ):
                    break
                continue
            break
        if slot["status"] == "proposed":
            self._submit_round_candidate(
                slot, parent, workspace, branch_source, source_hash, normalized_hash
            )
        return True

    def _evaluate_submitted_slot(self, slot, proposal, parent, workspace):
        cid = slot["candidate"]
        row = next(c for c in self.campaign.candidates() if c["id"] == cid)
        if row["state"] == "queued":
            row = self.evaluate_candidate(cid)
        if row["state"] == "queued":
            self.data["status"] = self.budget_stop_reason() or "evaluation deferred"
            self.save_state()
            return False
        if row["state"] == "succeeded":
            measurements = self.data.setdefault("measurements", [])
            if not any(m["candidate"] == cid for m in measurements):
                measurements.append(self._measurement(row))
                self.save_state()
            self.confirm_near_tie(parent, row)
            row = next(c for c in self.campaign.candidates() if c["id"] == cid)
        elif row["state"] == "failed" and self.role_budget("diagnosis") is None:
            slot["diagnosis"] = self.run_role(
                "diagnosis",
                workspace / "diagnosis",
                {
                    "candidate": cid,
                    "error": row["error"],
                    "report": row["report"],
                    "source": row["snapshot"],
                    "proposal": proposal,
                },
            )
        slot.update(
            {
                "status": "evaluated",
                "official_score": row["score"],
                "evaluation_state": row["state"],
                "error": row["error"],
            }
        )
        if self.settings.proposal_axes:
            self.data["ideas_generated"] = len(self._accepted_ideas())
        self._record_action_result(slot, parent, row)
        self.retain_candidates()
        self.save_state()
        return True

    def _record_confirmed_recipe(
        self, confirmed_gain, cid, row, parent, proposal, comparison
    ):
        if confirmed_gain and not any(
            r["candidate"] == cid for r in self.data.get("recipes", [])
        ):
            self.data.setdefault("recipes", []).append(
                {
                    "candidate": cid,
                    "source_sha256": row["sha256"],
                    "parent": parent["id"],
                    "parent_source_sha256": parent["sha256"],
                    "action_id": proposal["action"]["action_id"],
                    "trial_key": proposal["action"]["trial_key"],
                    "change": proposal["action"]["change"],
                    "parent_score": parent["score"],
                    "official_score": row["score"],
                    "official_report": row["report"],
                    "official_report_sha256": hashlib.sha256(
                        Path(row["report"]).read_bytes()
                    ).hexdigest(),
                    "comparison": comparison or "outside_near_tie_band",
                }
            )

    def _record_confirmed_loss(self, confirmed_loss, cid, row, parent, proposal):
        if confirmed_loss and not any(
            r["candidate"] == cid for r in self.data.get("scoped_no_gos", [])
        ):
            self.data.setdefault("scoped_no_gos", []).append(
                {
                    "candidate": cid,
                    "trial_key": proposal["action"]["trial_key"],
                    "action_id": proposal["action"]["action_id"],
                    "parent_source_sha256": parent["sha256"],
                    "reason": "confirmed full-suite score regression",
                    "parent_score": parent["score"],
                    "official_score": row["score"],
                    "reopen_on": "changed parent, action, or evidence context",
                }
            )

    def _readmit_blocked_slot(self, proposal, parent, slot):
        action = proposal["action"]
        raw = {
            key: value
            for key, value in action.items()
            if key not in ("action_id", "trial_key", "identity", "status")
        }
        refreshed = admit_action(
            raw,
            self.campaign.config,
            parent,
            proposal["expected_affected_cases"],
            self.data.get("catalog_revision"),
            set(self.data.get("idea_families", [])),
            hardware=self.hardware_evidence(parent),
            axis=slot.get("axis"),
            measurement_protocol=self._measurement_protocol(),
        )
        return refreshed

    def _apply_refreshed_action(self, proposal, refreshed, round_, slot, parent):
        proposal["action"] = refreshed
        duplicate_of = (
            self._duplicate_trial(proposal, round_, slot, parent)
            if slot.get("axis")
            else None
        )
        if duplicate_of:
            slot.update(
                {
                    "status": "duplicate",
                    "reason": f"idea duplicates {duplicate_of}",
                }
            )
        else:
            slot["status"] = "proposed"
            round_["status"] = "running"

    def _round_performance_payload(
        self,
        parent,
        source,
        priorities,
        evidence,
        simulator,
        device_profile,
        signal,
        history,
    ):
        performance_payload = {
            "parent": parent["id"],
            "parent_sha256": parent["sha256"],
            "report": parent["report"],
            "source": str(source),
            "score": parent["score"],
            "case_priorities": priorities,
            "official_evidence": evidence,
            "target_gap": evidence["target_gap_points"],
            "profile_review": self.profile_evidence(),
            "profile_sha256": self.settings.profile_sha256,
            "simulator_evidence": simulator,
            "device_profile_evidence": device_profile,
            "pipe_signal": signal,
            "search_brief": self.settings.search_brief,
            "tested_hypotheses": history,
            "recipes": self.data.get("recipes", []),
            "scoped_no_gos": self.data.get("scoped_no_gos", []),
            "instruction": (
                "Diagnose the complete case set. Separate measured "
                "facts, inferences, and unknowns. Explain the "
                "score gap and score-anchor device match. Do "
                "not propose a code change or treat simulation "
                "as score."
            ),
        }
        return performance_payload

    def _rank_round_winner(self, current):
        current["status"] = (
            "complete" if not self.campaign.is_complete() else "target_met"
        )
        parent = next(
            c for c in self.campaign.candidates() if c["id"] == current["parent"]
        )
        eligible = _confirmed_slots(self, current)
        best_child = (
            max(eligible, key=lambda s: s["official_score"]) if eligible else None
        )
        current["winner"] = (
            best_child["candidate"]
            if best_child and best_child["official_score"] > parent["score"]
            else parent["id"]
        )
        current["winning_score"] = (
            max(parent["score"], best_child["official_score"])
            if best_child
            else parent["score"]
        )
        self.save_state()

    def _validate_foundation_proposal(self, raw, axis, proposal, context):
        selected = raw.get("architecture")
        if axis:
            selected = normalize_foundation_handoff(selected, proposal)
        architecture = validate_architecture(selected, context.parent["id"])
        if architecture["kind"] != "foundation" or not set(
            architecture["affected_computational_files"]
        ).issubset(computational_files(context.source, self.campaign.config.operator)):
            raise ValueError("foundation proposal names invalid computational files")
        if (
            axis
            and architecture["change_type"] not in SEARCH_AXES[axis]["foundation_types"]
        ):
            raise ValueError(
                f"foundation change_type is outside the assigned {axis} axis"
            )
        proposal["architecture"] = architecture

    def _admit_proposal_action(self, raw, context, proposal, axis, payload):
        action = admit_action(
            raw.get("action"),
            self.campaign.config,
            context.parent,
            proposal["expected_affected_cases"],
            self.data.get("catalog_revision"),
            set(self.data.get("idea_families", [])),
            hardware=self.hardware_evidence(context.parent),
            axis=axis,
            measurement_protocol=self._measurement_protocol(),
        )
        if action["scope"] not in payload["allowed_scopes"]:
            raise ValueError("action scope is outside search mode")
        if action["status"] == "invalid":
            failed = [
                c["name"]
                for c in action["preconditions"]
                if c["status"] in ("failed", "invalid")
            ]
            raise ValueError(f"action has invalid preconditions: {failed}")
        proposal["action"] = action
        proposal["scope"] = action["scope"]

    def _annotate_proposal_targets(self, raw, proposal, context, axis):
        targets = raw.get("targets_pipe", [])
        if not isinstance(targets, list) or any(
            not isinstance(p, str) for p in targets
        ):
            raise ValueError("targets_pipe must be a list of pipe names")
        proposal["targets_pipe"] = targets
        proposal["structural_change"] = raw.get("structural_change") is True
        proposal["selector_rank"] = proposal_pipe_rank(
            proposal,
            context.signal,
            context.priorities,
            self.data.get("recipes", []),
        )
        if proposal["scope"] == "foundation":
            self._validate_foundation_proposal(raw, axis, proposal, context)

    def _record_rejected_idea(self, slot, exc):
        slot.setdefault("rejected_ideas", []).append(
            {
                "validation_error": str(exc),
                "attempt": slot["idea_attempts"],
            }
        )
        exhausted = slot["idea_attempts"] >= SEARCH_DEFAULTS["max_idea_attempts"]
        if exhausted:
            slot.update({"status": "invalid", "reason": str(exc)})
        self.save_state()
        return exhausted

    def _precheck_slot_source(self, slot, proposal, source, branch_source, parent):
        self._check_source_action(slot, proposal, source, branch_source)
        source_hash = _digest(branch_source)
        normalized_hash = (
            normalized_source_digest(branch_source) if slot.get("axis") else None
        )
        duplicate_source = self._duplicate_source(source_hash, parent, normalized_hash)
        if duplicate_source:
            slot.update(
                {
                    "status": "duplicate_source",
                    "reason": f"source already submitted in {duplicate_source}",
                }
            )
            self.save_state()
            return None
        self._precheck_proposal(proposal, branch_source)
        return source_hash, normalized_hash

    def _collect_parent_evidence(self, parent):
        try:
            simulator = self._simulator_evidence(parent)
        except Exception as exc:
            self.data["status"] = f"simulator unavailable: {exc}"
            self.data["simulator_error"] = {
                "parent": parent["id"],
                "error": str(exc),
            }
            return None
        try:
            device_profile = self._device_profile_evidence(parent)
        except Exception as exc:
            self.data["status"] = f"device profile unavailable: {exc}"
            self.data["device_profile_error"] = {
                "parent": parent["id"],
                "error": str(exc),
            }
            return None
        return simulator, device_profile

    def _round_analysis(self, current, base, performance_payload, evidence):
        analysis = current.get("analysis") if self.settings.proposal_axes else None
        if analysis is None:
            reason = self.role_budget(
                "performance", base / "analysis", performance_payload
            )
            if reason:
                self.data["status"] = reason
                return None
            analysis = _diagnostic_analysis(
                self.run_role("performance", base / "analysis", performance_payload),
                evidence,
            )
            current["analysis"] = analysis
            self.save_state()
        return analysis

    def _implementation_handoff(
        self, role, branch_source, retry_payload, foundation, expected, slot
    ):
        output = self.run_role(role, branch_source, retry_payload)
        handoff = output if foundation else validate_implementation(output, expected)
        (branch_source / "handoff.json").unlink(missing_ok=True)
        slot["implementation"] = handoff
        return handoff

    def _verify_slot_handoff(
        self, foundation, branch_source, boundary, source, handoff, slot
    ):
        if foundation:
            verify_generated(branch_source, boundary)
        elif _fixed_scaffold_changed(source, branch_source):
            raise ValueError("proposal implementation changed fixed project scaffold")
        if not foundation and handoff["decision"] == "no_go":
            slot["status"] = "no_go"
            slot["reason"] = handoff["reason"]
            self.save_state()
            return False
        return True
