# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Bounded, auditable search over immutable full-evaluation candidates."""

from dataclasses import dataclass
from dataclasses import field
import hashlib
import json
import math
from pathlib import Path
import shutil
import time
from datetime import datetime, timezone
from .state import _digest
from .execution import CannBenchSteps, _require_own_kernel
from .decisions import official_evidence, affected_opportunity
from .foundation import (
    sealed_contract,
    validate_architecture,
    prepare_fresh_source,
    verify_generated,
    computational_files,
)
from .research import ResearchConfig
from .simulator import SimulatorPlan, collect as collect_simulator
from .device_profile import DeviceProfilePlan, collect as collect_device_profile
from .actions import SEARCH_AXES, catalog_revision, catalog_records
from .search_rounds import ProposalRounds
from .search_evaluation import CandidateEvaluation
from .search_roles import (
    SEARCH_DEFAULTS,
    _ROLE_TOKENS as _ROLE_TOKENS,
    DEFAULT_ROLE_BUDGETS,
    FOUNDATION_ROLE_BUDGETS,
    _single_hypothesis,
    _diagnostic_analysis,
    _affected_case_ids,
    _same_idea as _same_idea,
    _operator_source_changed,
    _fixed_scaffold_changed as _fixed_scaffold_changed,
    _coding_feedback as _coding_feedback,
    CodexSearchAgent,
)


def _has_valid_search_limits(settings):
    if settings.pool_size not in (2, 3) or settings.max_elapsed_s < 0:
        return False
    return not (
        type(settings.max_codex_tokens) is not int or settings.max_codex_tokens < 0
    )


def _has_valid_role_budgets(settings):
    if (
        settings.max_role_calls < 0
        or type(settings.target_ideas) is not int
        or settings.target_ideas < 0
    ):
        return False
    if (
        not math.isfinite(settings.near_tie_points)
        or settings.near_tie_points < 0
        or settings.max_near_tie_repeats_per_candidate not in (0, 1, 2)
    ):
        return False
    return (
        set(settings.planned_role_tokens) == set(DEFAULT_ROLE_BUDGETS)
        or set(settings.planned_role_tokens)
        == set(DEFAULT_ROLE_BUDGETS | FOUNDATION_ROLE_BUDGETS)
    ) and (
        not any(
            (
                type(x) is not int or x <= 0
                for x in settings.planned_role_tokens.values()
            )
        )
    )


def _has_valid_foundation_trials(settings):
    if type(settings.foundation_trials) is not int or settings.foundation_trials < 0:
        return False
    return not (
        settings.foundation_trials
        and (not settings.foundation_enabled or not settings.proposal_axes)
        or (settings.proposal_axes and settings.search_mode != "general")
    )


def _missing_exploration_evidence(settings):
    if settings.search_mode != "exploratory_foundation":
        return False
    return (
        not settings.profile_review
        or len(settings.profile_sha256) != 64
        or settings.max_near_tie_repeats_per_candidate != 2
    )


def _valid_case_ids(cases):
    return (
        isinstance(cases, list)
        and all(isinstance(case, str) and case for case in cases)
        and len(set(cases)) == len(cases)
    )


def _valid_prior_state(item):
    if not isinstance(item, dict) or not {"path", "sha256"} <= item.keys():
        return False
    if item.keys() - {"path", "sha256", "perf_batch_cases"}:
        return False
    return (
        isinstance(item["path"], str)
        and bool(item["path"])
        and isinstance(item["sha256"], str)
        and len(item["sha256"]) == 64
        and isinstance(item.get("perf_batch_cases", False), bool)
    )


def _has_valid_evaluation_settings(settings):
    if not isinstance(settings.simulator_required, bool):
        return False
    if not _valid_case_ids(settings.simulator_cases) or (
        settings.simulator_required and not settings.simulator_cases
    ):
        return False
    if (
        not math.isfinite(settings.simulator_max_kernel_s)
        or settings.simulator_max_kernel_s <= 0
    ):
        return False
    if (
        type(settings.simulator_max_proxy_elements) is not int
        or settings.simulator_max_proxy_elements < 0
    ):
        return False
    if not _valid_case_ids(settings.device_profile_cases):
        return False
    if not isinstance(settings.prior_search_states, list) or not all(
        _valid_prior_state(item) for item in settings.prior_search_states
    ):
        return False
    timeouts = (
        settings.simulator_timeout_s,
        settings.device_profile_timeout_s,
        settings.evaluation_timeout_s,
    )
    return all(type(timeout) is int and timeout > 0 for timeout in timeouts)


@dataclass(frozen=True)
class SearchConfig:
    baseline_source: str
    baseline_sha256: str
    source_campaign: str
    pool_size: int = SEARCH_DEFAULTS["pool_size"]
    max_elapsed_s: int = 86400
    max_codex_tokens: int = SEARCH_DEFAULTS["max_codex_tokens"]
    planned_role_tokens: dict = field(
        default_factory=lambda: DEFAULT_ROLE_BUDGETS.copy()
    )
    max_role_calls: int = 12
    near_tie_points: float = 0.5
    max_near_tie_repeats_per_candidate: int = SEARCH_DEFAULTS[
        "max_near_tie_repeats_per_candidate"
    ]
    foundation_enabled: bool = False
    foundation_evidence: str = ""
    search_mode: str = "general"
    profile_review: str = ""
    profile_sha256: str = ""
    search_brief: str = ""
    research_evidence: str = ""
    research_sha256: str = ""
    simulator_cases: list[str] = field(default_factory=list)
    simulator_required: bool = True
    simulator_max_kernel_s: float = 6.0
    simulator_timeout_s: int = 1200
    simulator_max_proxy_elements: int = 0
    device_profile_cases: list[str] = field(default_factory=list)
    device_profile_timeout_s: int = 900
    prior_search_states: list[dict] = field(default_factory=list)
    evaluation_timeout_s: int = 7200
    parent_policy: str = "baseline"
    proposals_per_round: int = SEARCH_DEFAULTS["proposals_per_round"]
    target_ideas: int = SEARCH_DEFAULTS["target_ideas"]
    proposal_axes: list[str] = field(default_factory=list)
    foundation_trials: int = SEARCH_DEFAULTS["foundation_trials"]
    preflight_max_elements: int = 65536
    preflight_max_cases: int = 6

    def __post_init__(self):
        if not _has_valid_search_limits(self):
            raise ValueError(
                "invalid search budgets; zero Codex tokens disables that cap"
            )
        if not _has_valid_role_budgets(self):
            raise ValueError("invalid role or confirmation budget")
        if len(self.baseline_sha256) != 64:
            raise ValueError("baseline_sha256 must be SHA256")
        self._validate_search_mode()
        self._validate_proposal_policy()
        self._validate_search_evidence()
        if not _has_valid_evaluation_settings(self):
            raise ValueError("invalid simulator settings")

    @classmethod
    def load(cls, path):
        return cls(**json.loads(Path(path).read_text()))

    def _validate_search_mode(self):
        if self.search_mode not in (
            "general",
            "foundation_only",
            "exploratory_foundation",
        ):
            raise ValueError("unknown search mode")
        if self.parent_policy not in ("baseline", "best"):
            raise ValueError("unknown parent policy")
        if self.parent_policy == "best" and self.search_mode != "general":
            raise ValueError("best parent policy requires general search mode")
        if self.target_ideas and (
            self.search_mode != "general" or self.parent_policy != "best"
        ):
            raise ValueError(
                "idea target requires general search with best parent policy"
            )

    def _validate_proposal_policy(self):
        if (
            type(self.proposals_per_round) is not int
            or not 1 <= self.proposals_per_round <= 3
        ):
            raise ValueError("proposals_per_round must be an integer from 1 to 3")
        if (
            not isinstance(self.proposal_axes, list)
            or any(
                not isinstance(axis, str) or axis not in SEARCH_AXES
                for axis in self.proposal_axes
            )
            or len(set(self.proposal_axes)) != len(self.proposal_axes)
        ):
            raise ValueError(
                "proposal_axes must list distinct tiling, dataflow or math axes"
            )
        if not _has_valid_foundation_trials(self):
            raise ValueError(
                "foundation trial budget requires enabled foundation and axes in general search"
            )
        if (
            self.proposals_per_round > 1
            and self.search_mode == "exploratory_foundation"
        ):
            raise ValueError("exploratory foundation allows one trial")
        if (
            self.proposals_per_round > 1
            and self.search_mode == "general"
            and self.parent_policy != "best"
        ):
            raise ValueError("general proposal rounds require best parent policy")
        if (
            type(self.preflight_max_elements) is not int
            or not 16 <= self.preflight_max_elements <= 1048576
        ):
            raise ValueError("preflight_max_elements must be between 16 and 1048576")

    def _validate_search_evidence(self):
        if type(
            self.preflight_max_cases
        ) is not int or self.preflight_max_cases not in (5, 6):
            raise ValueError("preflight_max_cases must be 5 or 6")
        if self.search_mode != "general" and not self.foundation_enabled:
            raise ValueError("foundation search requires foundation_enabled")
        if self.search_mode != "general" and not set(FOUNDATION_ROLE_BUDGETS).issubset(
            self.planned_role_tokens
        ):
            raise ValueError(
                "foundation search requires architecture and foundation role allowances"
            )
        if _missing_exploration_evidence(self):
            raise ValueError(
                "exploratory foundation requires a pinned profile and two paired repeats"
            )
        if bool(self.profile_review) != bool(self.profile_sha256) or (
            self.profile_sha256 and len(self.profile_sha256) != 64
        ):
            raise ValueError("profile review path and SHA256 must be pinned together")
        if bool(self.research_evidence) != bool(self.research_sha256) or (
            self.research_sha256 and len(self.research_sha256) != 64
        ):
            raise ValueError(
                "research evidence path and SHA256 must be pinned together"
            )


def _rejected_ideas(search):
    items = []
    for b in search.data["branches"]:
        if not (
            b.get("decision", "").startswith("rejected")
            or b.get("decision", "").startswith("provisional")
        ):
            continue
        items.append(b.get("hypothesis") or b.get("architecture"))
    return items


def _matching_prior_trials(search, source_hash, parent):
    for trial in search.data.get("prior_trials", []):
        if not (
            trial["parent_source_sha256"] == parent["sha256"]
            and trial["candidate_source_sha256"] == source_hash
        ):
            continue
        yield trial


def _matching_foundation_roles(search, branch):
    for r in search.data["roles"]:
        if not (
            r["role"] == "foundation"
            and r["prompt"].get("selected_architecture") == branch["architecture"]
            and (r["prompt"].get("file_boundary") == branch["boundary"])
        ):
            continue
        yield r


def _recoverable_handoffs(search):
    items = []
    for b in search.data["branches"]:
        if (
            b.get("status") != "failed_before_evaluation"
            or b.get("error") != "foundation agent changed fixed scaffold: handoff.json"
            or bool(b.get("candidate"))
        ):
            continue
        items.append(b)
    return items


def _branch_history(search):
    items = []
    for branch in search.data["branches"]:
        if branch.get("status") in ("generating", "failed_before_evaluation"):
            continue
        items.append(
            {
                "candidate": branch.get("candidate"),
                "parent": branch.get("parent"),
                "hypothesis": branch.get("hypothesis") or branch.get("architecture"),
                "decision": branch.get("decision"),
                "diagnosis": branch.get("diagnosis"),
                "official_score": (branch.get("build_and_evaluation") or {}).get(
                    "score"
                ),
            }
        )
    return items


def _matches_baseline_environment(search, baseline, metadata, hardware):
    if (
        not search.settings.proposal_axes
        and baseline.get("sha256") != search.settings.baseline_sha256
        or not baseline.get("sha256")
    ):
        return False
    if (
        metadata.get("bench_commit") != search.campaign.config.bench_commit
        or metadata.get("task_hashes") != search.campaign.config.task_hashes
    ):
        return False
    return not (
        hardware.get("soc") != search.campaign.config.soc
        or hardware.get("cann") != search.campaign.config.cann_version
        or hardware.get("device") != search.campaign.config.device
    )


def _is_api_only_change(extra, source, no_kernel_change, no_tiling_change):
    if not (
        extra and all(("/op_api/" in rel and (source / rel).is_file() for rel in extra))
    ):
        return False
    return bool(no_kernel_change and no_tiling_change)


def _architecture_instruction(search_mode, simulator):
    return (
        (
            "Use the pinned diagnostic review. One exploratory "
            "foundation trial is allowed as an inference. "
            "Choose a coherent change to the operator dataflow "
            "or kernel based on the supplied case evidence, "
            "or return reasoned no_go. Name affected computational "
            "files, predict effects for the priority case "
            "IDs, and state precision risks and a full-case, "
            "paired-score falsification condition. Set evidence_status "
            "to inference and describe measurement_limitations "
            "and novelty_against_prior. Never claim that "
            "pipeline activity proves the limiting bottleneck "
            "or that an inconsistent absolute bandwidth "
            "value is reliable."
        )
        if search_mode == "exploratory_foundation"
        else (
            "Choose a coherent foundation change to algorithm, "
            "dataflow, kernel organization, or shape-aware "
            "host tiling, or reasoned no_go. Name affected "
            "computational files and case classes. Identity-attribute "
            "arithmetic shortcut is local and out of scope. "
            "Never invent a change or profiling."
        )
        if search_mode == "foundation_only"
        else (
            "Use the simulator traces and official report "
            "to choose one novel, legal, falsifiable local "
            "or foundation experiment. Choose local if the "
            "plan requires inspecting or preserving exact "
            "prior computational files or generated device "
            "code; the foundation agent receives a fresh "
            "scaffold without those files. A speculative "
            "mechanism is acceptable when labeled as an "
            "inference and bounded by the full-case score "
            "test. Do not demand a proven bottleneck or "
            "a predicted one-step target hit. Return reasoned "
            "no_go only if no distinct testable change remains; "
            "explain what was ruled out. Distinguish simulated "
            "instruction activity from measured device bottlenecks."
        )
        if simulator
        else "Choose local, foundation, or reasoned no_go; label speculation and missing profiles."
    )


def _uses_proposal_rounds(search):
    if (
        search.settings.proposal_axes
        or search.settings.target_ideas
        or search.settings.proposals_per_round > 1
    ):
        return True
    return bool(
        search.data.get("catalog_revision")
        and search.settings.search_mode != "exploratory_foundation"
    )


@dataclass(frozen=True)
class BranchContext:
    parent: dict
    workspace: Path
    source: Path
    evidence: dict
    priorities: list
    history: list
    simulator: dict
    device_profile: dict
    pending_foundation: dict | None


def _prior_measurement_protocol(baseline, item, path):
    protocol = baseline.get("measurement_protocol")
    if "perf_batch_cases" in item:
        declared = {
            "eval_seed": 0,
            "perf_batch_cases": item["perf_batch_cases"],
        }
        if protocol is not None and protocol != declared:
            raise ValueError(
                f"prior search state has a different measurement protocol: {path}"
            )
        protocol = declared
    return protocol


def _collect_blocked_trials(old, trials, path, protocol):
    for round_ in old.get("proposal_rounds", []):
        for slot in round_["slots"]:
            if slot["status"] != "coding_blocked":
                continue
            if slot.get("proposal", {}).get("action"):
                trials.append(
                    {
                        "source_state": str(path),
                        "parent_source_sha256": round_["parent_sha256"],
                        "candidate_source_sha256": None,
                        "hypothesis": slot["proposal"],
                        "proposal_id": slot["proposal"]["proposal_id"],
                        "measurement_protocol": protocol,
                        "handoff_only_failure": str(slot.get("error", "")).startswith(
                            "expected source change"
                        ),
                        "decision": slot["status"],
                        "official_score": None,
                    }
                )


def _normalize_affected_cases(decision, changes):
    if (
        not decision.get("architectural_change")
        and isinstance(decision.get("experiment"), str)
        and decision["experiment"].strip()
    ):
        decision["architectural_change"] = decision["experiment"]
        changes.append("experiment used as architectural_change")
    if (
        not decision.get("architectural_change")
        and isinstance(decision.get("proposed_change"), str)
        and decision["proposed_change"].strip()
    ):
        decision["architectural_change"] = decision["proposed_change"]
        changes.append("proposed_change used as architectural_change")
    if (
        isinstance(decision.get("affected_case_classes"), str)
        and decision["affected_case_classes"].strip()
    ):
        decision["affected_case_classes"] = [decision["affected_case_classes"]]
        changes.append("case class string wrapped as a list")
    if (
        not decision.get("affected_case_classes")
        and isinstance(decision.get("expected_affected_cases"), list)
        and decision["expected_affected_cases"]
    ):
        decision["affected_case_classes"] = decision["expected_affected_cases"]
        changes.append("expected_affected_cases used as affected_case_classes")


def _normalize_mechanism(decision, changes):
    if not decision.get("expected_mechanism") and isinstance(
        decision.get("supporting_evidence"), list
    ):
        mechanism = next(
            (
                item
                for item in decision["supporting_evidence"]
                if isinstance(item, str) and "potential reduction" in item.lower()
            ),
            None,
        )
        if mechanism:
            decision["expected_mechanism"] = mechanism
            changes.append(
                "explicit potential reduction evidence used as expected_mechanism"
            )


def _summarize_simulator_cases(record):
    summaries = []
    for case in record["cases"]:
        full = json.loads(Path(case["summary_path"]).read_text())
        critical = full["critical_core"]
        summaries.append(
            {
                "case_id": full["case_id"],
                "official_elapsed_us": full["official_elapsed_us"],
                "simulated_median_core_span_us": full["median_core_span_us"],
                "simulated_max_core_span_us": full["max_core_span_us"],
                "core_count": full["core_count"],
                "official_case_elements": full["official_case_elements"],
                "simulated_elements": full["simulated_elements"],
                "shape_is_sampled": full["shape_is_sampled"],
                "critical_core": critical["name"],
                "critical_pipe_busy_us": critical["pipe_busy_us"],
                "critical_pipe_share": critical["pipe_share"],
                "top_instructions": full["top_instructions_critical_core"][:8],
                "summary_path": case["summary_path"],
            }
        )
    return summaries


class EvolutionSearch(ProposalRounds, CandidateEvaluation):
    def __init__(
        self,
        campaign,
        settings: SearchConfig,
        agent,
        steps_factory=None,
        amend_token_budget_reason=None,
    ):
        self.campaign, self.settings, self.agent = campaign, settings, agent
        self.steps_factory = steps_factory or (
            lambda cid: CannBenchSteps(campaign, cid)
        )
        self.root = campaign.root / "search"
        self._validate_campaign_budget(settings, campaign)
        self.root.mkdir(exist_ok=True)
        self.manifest = self.root / "state.json"
        if self.manifest.exists():
            saved_settings = self._read_saved_settings()
            if saved_settings != settings.__dict__:
                self._amend_token_budget(
                    saved_settings, settings, amend_token_budget_reason
                )
        else:
            self._start_search_state(settings)

    @staticmethod
    def _input_hash(name, workspace, payload):
        raw = json.dumps(
            {"role": name, "workspace": str(workspace.resolve()), "payload": payload},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        return hashlib.sha256(raw).hexdigest()

    def repair_handoff_artifact(self):
        """Resume a committed foundation role blocked only by a legacy handoff file seal."""
        matches = _recoverable_handoffs(self)
        if len(matches) != 1:
            raise ValueError("no unique legacy handoff artifact failure to repair")
        branch = matches[0]
        committed = next(
            (_matching_foundation_roles(self, branch)),
            None,
        )
        if committed is None or not committed.get("input_hash"):
            raise ValueError("foundation handoff was not committed")
        source = Path(branch["agent_context"])
        verified_hash = verify_generated(source, branch["boundary"])
        branch["status"] = "generating"
        branch.pop("error", None)
        self.data.setdefault("repairs", []).append(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "kind": "legacy_handoff_artifact",
                "workspace": str(source),
                "source_sha256": verified_hash,
                "foundation_input_hash": committed["input_hash"],
            }
        )
        self.save_state()
        return verified_hash

    def run(self):
        self._pin_search_inputs()
        if self.campaign.is_complete():
            self.data["status"] = "complete"
            self.save_state()
            return self.data
        self._resume_baseline_evaluations()
        if (
            self.settings.proposal_axes
            and self.data.get("status") == "idea target reached"
        ):
            return self.data
        if (
            self.data.get("status") == "waiting_for_evidence"
            and not self._refresh_blocked_actions()
        ):
            return self.data
        if _uses_proposal_rounds(self):
            if self.campaign.is_complete():
                self.data["status"] = "complete"
                self.save_state()
                return self.data
            return self._run_proposal_rounds()
        return self._run_single_branch_search()

    def save_state(self):
        temp = self.manifest.with_suffix(".tmp")
        temp.write_text(json.dumps(self.data, indent=2, sort_keys=True))
        temp.replace(self.manifest)

    def budget_stop_reason(self):
        if self.data.get("usage_unknown") and self.settings.max_codex_tokens:
            return "Codex usage unknown after failed role; inspect command logs"
        if (
            self.settings.max_elapsed_s
            and time.time() - self.data["started"] >= self.settings.max_elapsed_s
        ):
            return "elapsed time budget exhausted"
        if (
            self.settings.max_codex_tokens
            and self.data["tokens"] >= self.settings.max_codex_tokens
        ):
            return "Codex usage budget exhausted"
        if (
            self.settings.max_role_calls
            and self.data.get("role_calls_started", len(self.data["roles"]))
            >= self.settings.max_role_calls
        ):
            return "role call budget exhausted"
        if (
            sum(c["cycles"] for c in self.campaign.candidates())
            >= self.campaign.config.max_cycles
        ):
            return "cycle budget exhausted"
        if len(self.campaign.candidates()) >= self.campaign.config.max_candidates:
            return "candidate budget exhausted"
        return None

    def research_context(self):
        if not self.settings.research_evidence:
            return None
        path = Path(self.settings.research_evidence).resolve(strict=True)
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.settings.research_sha256:
            raise ValueError("pinned research evidence changed")
        record = json.loads(raw)
        if (
            record.get("source_sha256") != self.settings.baseline_sha256
            or record.get("bench_commit") != self.campaign.config.bench_commit
            or record.get("interpretation")
            != "Static advisory only; CANN Bench remains the correctness and score gate."
        ):
            raise ValueError(
                "research evidence does not match search baseline or benchmark"
            )
        bundle = ResearchConfig(
            record["research_checkout"],
            record["research_commit"],
            record["exact_soc"],
            record["profile_sha256"],
            record["role_skills"],
        )
        bundle.verify(self.campaign.config.soc)
        static_path = Path(record["static_report"]).resolve(strict=True)
        if (
            static_path.parent != path.parent
            or not static_path.is_file()
            or hashlib.sha256(static_path.read_bytes()).hexdigest()
            != record.get("static_report_sha256")
        ):
            raise ValueError("research static report is missing or changed")
        return {"record": record, "bundle": bundle, "static_report": static_path}

    def prior_trials(self):
        """Import pinned history only when task, hardware, and baseline match."""
        trials = []
        for item in self.settings.prior_search_states:
            path, old, baseline = self._read_prior_baseline(item)
            branches = old.get("branches", [])
            parents = {
                branch["candidate"]: branch["sha256"]
                for branch in branches
                if branch.get("candidate") and branch.get("sha256")
            }
            parents[baseline.get("candidate")] = baseline["sha256"]
            protocol = _prior_measurement_protocol(baseline, item, path)
            self._collect_prior_branches(
                branches, baseline, path, parents, protocol, trials
            )
            if self.settings.proposal_axes:
                _collect_blocked_trials(old, trials, path, protocol)
        return trials

    def prepare_role_payload(self, name, payload):
        payload = {
            **payload,
            "target_result": self.campaign.agent_settings.target_result(
                self.campaign.config
            ),
            "agent_resources": self.campaign.agent_settings.resources(
                name, self.campaign.config
            ),
        }
        if self.data.get("catalog_revision"):
            payload["catalog_revision"] = self.data["catalog_revision"]
            if name in ("hypothesis", "architecture"):
                revision, records = catalog_records(
                    payload["agent_resources"]["ideas_directory"]
                )
                if revision != self.data["catalog_revision"]:
                    raise ValueError("ideas catalog changed after campaign pin")
                payload["idea_records"] = records
        if "research_reference" in payload:
            return payload
        context = self.research_context()
        if context is None:
            return payload
        bundle, record = context["bundle"], context["record"]
        skills = [
            str(Path(bundle.checkout) / rel) for rel in bundle.role_skills.get(name, [])
        ]
        return {
            **payload,
            "research_reference": {
                "exact_soc": bundle.exact_soc,
                "profile_sha256": bundle.profile_sha256,
                "source_sha256": record["source_sha256"],
                "static_summary": record["static_summary"],
                "static_report": str(context["static_report"]),
                "skills": skills,
                "instruction": (
                    "Read relevant parts as research references. "
                    "Static checks are advisory; do not run the "
                    "external porting orchestrator, claim simulator "
                    "validation, change its shared knowledge base, "
                    "or replace the official CANN Bench gate."
                ),
            },
        }

    def role_budget(self, name, workspace=None, payload=None):
        if workspace is not None and self._committed_role(name, workspace, payload):
            return None

        def active_budget():
            reason = self.budget_stop_reason()
            return (
                None
                if name == "diagnosis"
                and reason in ("candidate budget exhausted", "cycle budget exhausted")
                else reason
            )

        if self.settings.max_codex_tokens == 0:
            return active_budget()
        if (
            self.settings.search_mode in ("foundation_only", "exploratory_foundation")
            and not self.data.get("catalog_revision")
            and name in ("performance", "architecture")
        ):
            sequence = ("performance", "architecture", "foundation")
            reserve = sum(
                self.settings.planned_role_tokens[r]
                for r in sequence[sequence.index(name):]
            )
            if reserve > self.settings.max_codex_tokens - self.data["tokens"]:
                return (
                    "planned foundation sequence does not fit remaining Codex allowance"
                )
        return active_budget() or (
            "planned role budget does not fit remaining Codex allowance"
            if self.settings.planned_role_tokens.get(
                name,
                FOUNDATION_ROLE_BUDGETS[name] if name in FOUNDATION_ROLE_BUDGETS else 0,
            )
            > self.settings.max_codex_tokens - self.data["tokens"]
            else None
        )

    def run_role(self, name, workspace, payload):
        payload = self.prepare_role_payload(name, payload)
        committed = self._committed_role(name, workspace, payload)
        if committed:
            return committed["output"]
        reason = self.role_budget(name, workspace, payload)
        if reason:
            raise RuntimeError(reason)
        planned = self.settings.planned_role_tokens.get(
            name, FOUNDATION_ROLE_BUDGETS.get(name, 0)
        )
        deadline_remaining = (
            self.settings.max_elapsed_s - (time.time() - self.data["started"])
            if self.settings.max_elapsed_s
            else None
        )
        if deadline_remaining is not None and deadline_remaining <= 0:
            raise RuntimeError("elapsed time budget exhausted")
        self.data["role_calls_started"] = (
            self.data.get("role_calls_started", len(self.data["roles"])) + 1
        )
        self.save_state()
        try:
            if isinstance(self.agent, CodexSearchAgent):
                output, logdir = self.agent.role(
                    name, workspace, payload, timeout_s=deadline_remaining
                )
            else:
                output, logdir = self.agent.role(name, workspace, payload)
        except Exception:
            self.data["usage_unknown"] = True
            self.save_state()
            raise
        if not isinstance(output, dict):
            raise ValueError("role handoff must be an object")
        self._record_role_usage(output, name, payload, workspace, planned, logdir)
        return output

    def hardware_evidence(self, parent):
        path = self.campaign.root / "hardware" / f"{parent['id']}.json"
        if not path.is_file():
            return None
        record = json.loads(path.read_text())
        if (
            record.get("soc") != self.campaign.config.soc
            or record.get("device_id") != self.campaign.config.device
            or record.get("cann_version") != self.campaign.config.cann_version
        ):
            return None
        platform = record.get("platform_ub") or {}
        file = Path(platform.get("platform_file", "")).resolve()
        toolkit = Path("/usr/local/Ascend/ascend-toolkit/latest").resolve()
        if (
            not file.is_relative_to(toolkit)
            or not file.is_file()
            or hashlib.sha256(file.read_bytes()).hexdigest()
            != platform.get("platform_sha256")
        ):
            return None
        return platform

    def profile_evidence(self):
        if not self.settings.profile_review:
            return ""
        raw = Path(self.settings.profile_review).read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.settings.profile_sha256:
            raise ValueError("pinned profile review changed")
        evidence = raw.decode("utf-8")
        for pin in (
            self.settings.baseline_sha256,
            self.campaign.config.bench_commit,
            self.campaign.config.skills_commit,
        ):
            if pin not in evidence:
                raise ValueError("profile review does not match campaign pins")
        return evidence

    def architecture_payload(
        self, parent, priorities, analysis, simulator=None, device_profile=None
    ):
        prior = ""
        if self.settings.foundation_evidence:
            evidence = Path(self.settings.foundation_evidence).read_text()
            prior = evidence.split("## Protocol and evidence")[0]
            if "## Score variation and paired differences" in evidence:
                prior += (
                    "## Score variation and paired differences"
                    + evidence.split("## Score variation and paired differences", 1)[
                        1
                    ].split("## Case-level elapsed time", 1)[0]
                )
        payload = {
            "parent": parent["id"],
            "sealed_contract": sealed_contract(self.campaign.config),
            "search_mode": self.settings.search_mode,
            "case_priorities": priorities,
            "target_gap": self.campaign.config.target_score - parent["score"],
            "measurement_history": [
                {
                    "candidate": m["candidate"],
                    "official_score": m["official_score"],
                    "report": m["report"],
                }
                for m in self.data.get("measurements", [])
            ],
            "available_profiling_evidence": self.data.get("profiles", []),
            "rejected_hypotheses": _rejected_ideas(self),
            "prior_evidence": prior,
            "profile_review": self.profile_evidence(),
            "profile_sha256": self.settings.profile_sha256,
            "performance_analysis": analysis,
            "simulator_evidence": simulator,
            "device_profile_evidence": device_profile,
            "instruction": _architecture_instruction(
                self.settings.search_mode, simulator
            ),
        }
        if self.settings.search_brief:
            payload["search_brief"] = self.settings.search_brief
        return payload

    def normalize_architecture(self, raw, source, parent_id):
        """Record the narrow case where a fixed ACLNN API edit was mislabeled foundation."""
        if not isinstance(raw, dict):
            return raw
        decision = dict(raw)
        changes = []
        _normalize_affected_cases(decision, changes)
        _normalize_mechanism(decision, changes)
        if (
            decision.get("kind") == "foundation"
            and self.settings.search_mode == "general"
        ):
            self._normalize_foundation_scope(decision, changes, source)
        if changes and not any(
            item.get("parent") == parent_id
            and item.get("raw") == raw
            and item.get("normalized") == decision
            for item in self.data.get("architecture_adaptations", [])
        ):
            self.data.setdefault("architecture_adaptations", []).append(
                {
                    "parent": parent_id,
                    "raw": raw,
                    "normalized": decision,
                    "reasons": changes,
                }
            )
            self.save_state()
        return decision

    def _cycles_per_trial(self):
        return 2 + 2 * self.settings.max_near_tie_repeats_per_candidate

    def _measurement_protocol(self):
        runtime = self.campaign.runtime_config
        return {
            "eval_seed": 0,
            "perf_batch_cases": runtime is None or runtime.perf_batch_cases,
        }

    def _committed_role(self, name, workspace, payload):
        digest = self._input_hash(
            name, workspace, self.prepare_role_payload(name, payload)
        )
        return next(
            (
                r
                for r in self.data["roles"]
                if r.get("input_hash") == digest and r["role"] == name
            ),
            None,
        )

    def _skills(self, name):
        return self.campaign.agent_settings.resources(name, self.campaign.config)[
            "skills"
        ]

    def _official_evidence(self, parent):
        hardware_path = self.campaign.root / "hardware" / f"{parent['id']}.json"
        hardware = (
            json.loads(hardware_path.read_text()) if hardware_path.is_file() else {}
        )
        return official_evidence(
            parent["report"],
            self.campaign.config,
            device_name=hardware.get("device_name"),
        )

    def _foundation_parent(self):
        """Keep the imported baseline as the foundation parent."""
        cid = self.data["baseline"]["candidate"]
        return next(c for c in self.campaign.candidates() if c["id"] == cid)

    def _simulator_evidence(self, parent):
        """Make instruction traces mandatory before the next design decision."""
        if not self.settings.simulator_cases:
            if self.settings.simulator_required:
                raise ValueError("simulator cases are required before design roles")
            return None
        plan = SimulatorPlan(
            tuple(self.settings.simulator_cases),
            self.settings.simulator_max_kernel_s,
            self.settings.simulator_timeout_s,
            self.settings.simulator_max_proxy_elements,
        )
        manifest = collect_simulator(self.campaign, parent["id"], plan)
        record = json.loads(Path(manifest).read_text())
        summaries = _summarize_simulator_cases(record)
        evidence = {
            "manifest": str(manifest),
            "source_sha256": record["source_sha256"],
            "official_report_sha256": record["official_report_sha256"],
            "current_official_report_sha256": hashlib.sha256(
                Path(parent["report"]).read_bytes()
            ).hexdigest(),
            "exact_soc": record["exact_soc"],
            "cases": summaries,
            "interpretation": (
                "Diagnostic simulated instruction traces; sampled "
                "shapes cannot predict full-shape time; official "
                "CANN Bench remains the score gate."
            ),
        }
        self.data.setdefault("simulator", {})[parent["id"]] = {
            "manifest": str(manifest),
            "case_ids": list(plan.case_ids),
            "source_sha256": record["source_sha256"],
        }
        self.save_state()
        return evidence

    def _device_profile_evidence(self, parent):
        if not self.settings.device_profile_cases:
            return None
        plan = DeviceProfilePlan(
            tuple(self.settings.device_profile_cases),
            self.settings.device_profile_timeout_s,
        )
        manifest = collect_device_profile(self.campaign, parent["id"], plan)
        record = json.loads(Path(manifest).read_text())
        summaries = [
            json.loads(Path(item["summary_path"]).read_text())
            for item in record["cases"]
        ]
        evidence = {
            "manifest": str(manifest),
            "source_sha256": record["source_sha256"],
            "official_report_sha256": record["official_report_sha256"],
            "current_official_report_sha256": hashlib.sha256(
                Path(parent["report"]).read_bytes()
            ).hexdigest(),
            "cases": summaries,
            "interpretation": (
                "Measured device pipe counters; ratios can overlap. "
                "Official CANN Bench remains the score gate."
            ),
        }
        self.data.setdefault("device_profiles", {})[parent["id"]] = {
            "manifest": str(manifest),
            "case_ids": list(plan.case_ids),
            "source_sha256": record["source_sha256"],
        }
        self.save_state()
        return evidence

    def _pin_search_inputs(self):
        if not set(self.settings.simulator_cases).issubset(
            self.campaign.config.case_ids
        ):
            raise ValueError("simulator cases must be open campaign cases")
        if not set(self.settings.device_profile_cases).issubset(
            self.campaign.config.case_ids
        ):
            raise ValueError("device profile cases must be open campaign cases")
        self.campaign.config.verify_sources()
        prior_trials = self.prior_trials()
        if self.data.get("prior_trials") != prior_trials:
            self.data["prior_trials"] = prior_trials
            self.save_state()
        self.research_context()
        self.profile_evidence()  # Check the sealed diagnostic record before any new NPU work.
        executable = (
            self.agent.adapter.executable
            if isinstance(self.agent, CodexSearchAgent)
            else "codex"
        )
        self.campaign.ensure_agent_settings(executable)
        ideas = self.campaign.agent_settings.data.get("ideas_directory")
        if self.data.get("catalog_revision") and not ideas:
            raise ValueError("pinned ideas catalog is missing from agent settings")
        if ideas:
            revision, families = catalog_revision(ideas)
            if self.data.get("catalog_revision") not in (None, revision):
                raise ValueError("ideas catalog changed after campaign pin")
            self.data["catalog_revision"] = revision
            self.data["idea_families"] = sorted(families)
            self.save_state()

    def _resume_baseline_evaluations(self):
        if "baseline" not in self.data:
            self.evaluate_baseline()
        else:
            queued = [c for c in self.campaign.candidates() if c["state"] == "queued"]
            for candidate in queued:
                self.evaluate_candidate(candidate["id"])
            pending = [
                c
                for c in self.campaign.candidates()
                if c["state"] == "pending_confirmation"
            ]
            for candidate in pending:
                if self.budget_stop_reason() in (
                    "elapsed time budget exhausted",
                    "cycle budget exhausted",
                ):
                    break
                first_report = candidate["report"]
                if (
                    self.campaign.run_next(
                        self.evaluation_steps(candidate["id"]),
                        confirmation_for=candidate["id"],
                        continue_after_target=bool(self.settings.target_ideas),
                    )
                    != candidate["id"]
                ):
                    raise RuntimeError(
                        "exclusive evaluation worker busy during target confirmation"
                    )
                repeated = next(
                    c for c in self.campaign.candidates() if c["id"] == candidate["id"]
                )
                self.data.setdefault("confirmations", []).append(
                    {
                        "candidate": candidate["id"],
                        "first_report": first_report,
                        "repeat_report": repeated["report"],
                        "state": repeated["state"],
                    }
                )
                self.data.setdefault("measurements", []).append(
                    self._measurement(repeated)
                )
                self.save_state()
        self._resume_pairing()

    def _next_branch(self):
        parent = (
            self._foundation_parent()
            if self.settings.foundation_enabled
            and self.settings.parent_policy == "baseline"
            else self.best_candidate()
        )
        if parent is None:
            self.data["status"] = "no eligible parent"
            return None

        pending_foundation = next(
            (b for b in self.data["branches"] if b.get("status") == "generating"),
            None,
        )
        index = (
            int(Path(pending_foundation["workspace"]).name)
            if pending_foundation
            else len(self.data["branches"]) + 1
        )
        workspace = self.root / "branches" / f"{index:03d}"
        workspace.mkdir(parents=True, exist_ok=True)
        source = Path(parent["snapshot"])
        evidence = self._official_evidence(parent)
        priorities = evidence["all_cases"]
        history = self.data.get("prior_trials", []) + _branch_history(self)
        captured = self._collect_parent_evidence(parent)
        if captured is None:
            self.save_state()
            return None
        simulator, device_profile = captured
        return BranchContext(
            parent,
            workspace,
            source,
            evidence,
            priorities,
            history,
            simulator,
            device_profile,
            pending_foundation,
        )

    def _branch_analysis(self, branch):
        performance_payload = {
            "parent": branch.parent["id"],
            "report": branch.parent["report"],
            "source": str(branch.source),
            "score": branch.parent["score"],
            "target_gap": branch.evidence["target_gap_points"],
            "case_priorities": branch.priorities,
            "official_evidence": branch.evidence,
            "profile_review": self.profile_evidence(),
            "profile_sha256": self.settings.profile_sha256,
            "search_brief": self.settings.search_brief,
            "simulator_evidence": branch.simulator,
            "device_profile_evidence": branch.device_profile,
            "tested_hypotheses": branch.history,
            "instruction": (
                "Diagnose the complete case set and score-anchor "
                "device match. Separate measured facts, inferences, "
                "and unknowns. Do not propose a code change. "
                "Use the simulator only as diagnostic evidence, "
                "never as an official score."
            ),
        }
        reason = self.role_budget(
            "performance", branch.workspace / "analysis", performance_payload
        )
        if reason:
            self.data["status"] = reason
            return None
        analysis = _diagnostic_analysis(
            self.run_role(
                "performance", branch.workspace / "analysis", performance_payload
            ),
            branch.evidence,
        )
        return analysis

    def _branch_architecture(self, branch, analysis):
        architecture_payload = self.architecture_payload(
            branch.parent,
            branch.priorities,
            analysis,
            branch.simulator,
            branch.device_profile,
        )
        reason = self.role_budget(
            "architecture", branch.workspace / "architecture", architecture_payload
        )
        if reason:
            self.data["status"] = reason
            return None

        raw_architecture = self.run_role(
            "architecture", branch.workspace / "architecture", architecture_payload
        )
        architecture = validate_architecture(
            self.normalize_architecture(
                raw_architecture, branch.source, branch.parent["id"]
            ),
            branch.parent["id"],
            foundation_only=self.settings.search_mode
            in ("foundation_only", "exploratory_foundation"),
            exploratory=self.settings.search_mode == "exploratory_foundation",
            priority_cases=tuple(item["case_id"] for item in branch.priorities[:3]),
        )
        if architecture["kind"] == "no_go" or (
            architecture["kind"] == "local" and self.settings.search_mode != "general"
        ):
            self.data["architecture_decision"] = architecture
            self.data["status"] = (
                "no_go: " + architecture["reason"]
                if architecture["kind"] == "no_go"
                else "local decision out of scope for foundation_only"
                if self.settings.search_mode == "foundation_only"
                else "local decision out of scope for exploratory_foundation"
            )
            return None
        return architecture

    def _prepare_foundation_branch(self, branch, architecture, branch_source):
        if branch.pending_foundation:
            record = branch.pending_foundation
            if (
                record["parent"] != branch.parent["id"]
                or record["architecture"] != architecture
            ):
                raise ValueError("pending foundation branch input changed")
            boundary = record["boundary"]
        else:
            boundary = prepare_fresh_source(
                branch.source, branch_source, self.campaign.config.operator
            )
            record = {
                "kind": "foundation",
                "parent": branch.parent["id"],
                "architecture": architecture,
                "workspace": str(branch.workspace),
                "agent_context": str(branch_source),
                "boundary": boundary,
                "status": "generating",
            }
            self.data["branches"].append(record)
            self.save_state()
        return record, boundary

    def _implement_foundation(self, branch_source, architecture, boundary, record):
        implementation = self.run_role(
            "foundation",
            branch_source,
            {
                "sealed_contract": sealed_contract(self.campaign.config),
                "selected_architecture": architecture,
                "file_boundary": boundary,
                "fixed_aclnn_interface": (
                    f"Preserve the ACLNN interface for {self.campaign.config.operator}, "
                    "op registration, plugin, CMake and packaging."
                ),
                "instruction": (
                    "Regenerate all computational files; no sibling "
                    "source or prior implementation context."
                ),
            },
        )
        (branch_source / "handoff.json").unlink(missing_ok=True)
        source_hash = verify_generated(branch_source, boundary)
        _require_own_kernel(branch_source, self.campaign.config.operator)
        cid = self.campaign.submit(branch_source)
        row = next(c for c in self.campaign.candidates() if c["id"] == cid)
        record.update(
            {
                "candidate": cid,
                "source": row["snapshot"],
                "sha256": source_hash,
                "implementation": implementation,
                "status": "submitted",
            }
        )
        self.save_state()
        return cid

    def _evaluate_foundation(self, branch, cid, architecture, record):
        evaluated = self.evaluate_candidate(cid)
        if evaluated["state"] == "succeeded" and branch.parent["state"] == "succeeded":
            self.confirm_near_tie(
                branch.parent,
                evaluated,
                force=self.settings.search_mode == "exploratory_foundation",
            )
        if evaluated["state"] == "failed" and self.role_budget("diagnosis") is None:
            record["diagnosis"] = self.run_role(
                "diagnosis",
                branch.workspace / "diagnosis",
                {
                    "candidate": cid,
                    "error": evaluated["error"],
                    "report": evaluated["report"],
                    "source": record.get("source"),
                    "architecture": architecture,
                    "instruction": "Diagnose only; do not edit source or rerun the evaluator.",
                },
            )
            self.save_state()
        self.retain_candidates()

    def _run_foundation_branch(self, branch, architecture):
        allowed = set(computational_files(branch.source, self.campaign.config.operator))
        if not set(architecture["affected_computational_files"]).issubset(allowed):
            raise ValueError(
                "foundation decision names files outside computational boundary"
            )
        if not branch.pending_foundation:
            reason = self.role_budget("foundation")
            if reason:
                self.data["status"] = reason
                return False
        branch_source = branch.workspace / "source"
        record, boundary = self._prepare_foundation_branch(
            branch, architecture, branch_source
        )
        try:
            cid = self._implement_foundation(
                branch_source, architecture, boundary, record
            )
            self._evaluate_foundation(branch, cid, architecture, record)
        except Exception as exc:
            if isinstance(exc, ValueError):
                record.update(
                    {
                        "status": "failed_before_evaluation",
                        "error": str(exc),
                    }
                )
            else:
                record["interruption"] = str(exc)
            self.save_state()
            raise
        return True

    def _branch_hypothesis(self, branch, architecture, analysis):
        reason = self.role_budget("hypothesis")
        if reason:
            self.data["status"] = reason
            return None

        hypothesis = self.run_role(
            "hypothesis",
            branch.workspace / "hypothesis",
            {
                "parent": branch.parent["id"],
                "analysis": analysis,
                "case_priorities": branch.priorities,
                "official_evidence": branch.evidence,
                "search_brief": self.settings.search_brief,
                "simulator_evidence": branch.simulator,
                "device_profile_evidence": branch.device_profile,
                "tested_hypotheses": branch.history,
                "architecture": architecture
                if self.settings.foundation_enabled
                else None,
                "instruction": (
                    "Select the complete affected-case set using "
                    "measured timing and diagnostic evidence. Quantify "
                    "its aggregate score opportunity against the "
                    "target gap; label any need to improve other "
                    "cases or beat modeled hardware anchors. Label "
                    "speculation."
                ),
            },
        )
        hypothesis = _single_hypothesis(hypothesis)
        if self.settings.foundation_enabled and architecture["kind"] == "local":
            hypothesis["source_decision"] = "architecture"
        if hypothesis.get("decision") == "no_go":
            self.data["hypothesis_decision"] = hypothesis
            self.data["status"] = "no_go: " + str(
                hypothesis.get("proposed_change")
                or hypothesis.get("reason")
                or "no testable hypothesis"
            )
            self.save_state()
            return None
        return hypothesis

    def _validate_hypothesis(self, branch, hypothesis):
        required = (
            "parent_candidate",
            "proposed_change",
            "expected_affected_cases",
            "supporting_evidence",
            "falsification_condition",
        )
        if (
            any(not hypothesis.get(k) for k in required)
            or hypothesis["parent_candidate"] != branch.parent["id"]
        ):
            raise ValueError("invalid hypothesis handoff")
        affected = _affected_case_ids(hypothesis["expected_affected_cases"])
        if (
            not affected
            or any(not isinstance(case, str) for case in affected)
            or len(affected) != len(set(affected))
        ):
            raise ValueError("hypothesis needs unique exact open case IDs")
        hypothesis["score_opportunity"] = affected_opportunity(
            branch.evidence, affected
        )

    def _generate_local_candidate(self, branch, hypothesis):
        branch_source = branch.workspace / "source"
        shutil.copytree(branch.source, branch_source)
        candidate_handoff = self.run_role(
            "candidate",
            branch_source,
            {
                "parent": branch.parent["id"],
                "parent_source": str(branch.source),
                "hypothesis": hypothesis,
                "simulator_evidence": branch.simulator,
                "search_brief": self.settings.search_brief,
                "scope": "edit source only; no install or evaluation",
            },
        )
        (branch_source / "handoff.json").unlink(missing_ok=True)
        _require_own_kernel(branch_source, self.campaign.config.operator)
        return branch_source, candidate_handoff

    def _is_new_local_source(
        self, branch, branch_source, candidate_handoff, hypothesis
    ):
        if not _operator_source_changed(branch.source, branch_source):
            no_go_reason = (
                candidate_handoff.get("reason")
                if candidate_handoff.get("decision") == "no_go"
                else None
            )
            self.data["status"] = (
                "no_go: " + no_go_reason
                if isinstance(no_go_reason, str) and no_go_reason.strip()
                else "no_go: candidate left operator source unchanged"
            )
            self.data["candidate_no_change"] = {
                "parent": branch.parent["id"],
                "hypothesis": hypothesis,
                "candidate_handoff": candidate_handoff,
            }
            self.save_state()
            return False

        source_hash = _digest(branch_source)
        prior_match = next(
            (_matching_prior_trials(self, source_hash, branch.parent)),
            None,
        )
        if prior_match:
            self.data["status"] = "no_go: candidate duplicates pinned prior source"
            self.data["candidate_duplicate_source"] = {
                "parent": branch.parent["id"],
                "hypothesis": hypothesis,
                "prior_trial": prior_match,
            }
            self.save_state()
            return False
        return True

    def _evaluate_local_branch(self, branch_context, branch_source, hypothesis):
        cid = self.campaign.submit(branch_source)
        branch = {
            "candidate": cid,
            "parent": branch_context.parent["id"],
            "kind": "local",
            "hypothesis": hypothesis,
            "source": str(
                Path(
                    next(c for c in self.campaign.candidates() if c["id"] == cid)[
                        "snapshot"
                    ]
                )
            ),
            "sha256": _digest(branch_source),
            "workspace": str(branch_context.workspace),
        }
        self.data["branches"].append(branch)
        self.save_state()
        row = self.evaluate_candidate(cid)
        if (
            row["state"] == "succeeded"
            and branch_context.parent["state"] == "succeeded"
        ):
            self.confirm_near_tie(branch_context.parent, row)
        if row["state"] == "failed" and self.budget_stop_reason() is None:
            if self.role_budget("diagnosis") is None:
                self.run_role(
                    "diagnosis",
                    branch_context.workspace / "diagnosis",
                    {
                        "candidate": cid,
                        "error": row["error"],
                        "report": row["report"],
                        "source": branch["source"],
                    },
                )
        self.retain_candidates()

    def _run_local_branch(self, branch, architecture, analysis):
        hypothesis = self._branch_hypothesis(branch, architecture, analysis)
        if hypothesis is None:
            return False
        reason = self.role_budget("candidate")
        if reason:
            self.data["status"] = reason
            return False
        self._validate_hypothesis(branch, hypothesis)
        branch_source, handoff = self._generate_local_candidate(branch, hypothesis)
        if not self._is_new_local_source(branch, branch_source, handoff, hypothesis):
            return False
        self._evaluate_local_branch(branch, branch_source, hypothesis)
        return True

    def _run_search_branch(self):
        branch = self._next_branch()
        if branch is None:
            return False
        analysis = self._branch_analysis(branch)
        if analysis is None:
            return False
        architecture = None
        if self.settings.foundation_enabled:
            architecture = self._branch_architecture(branch, analysis)
            if architecture is None:
                return False
            if architecture["kind"] == "foundation":
                return self._run_foundation_branch(branch, architecture)
        return self._run_local_branch(branch, architecture, analysis)

    def _validate_campaign_budget(self, settings, campaign):
        if (
            settings.search_mode == "exploratory_foundation"
            and campaign.config.max_candidates != 2
        ):
            raise ValueError(
                "exploratory foundation requires exactly one candidate slot after baseline"
            )
        if settings.foundation_trials and (
            campaign.config.max_candidates
            < 1 + settings.foundation_trials + max(1, settings.target_ideas)
            or campaign.config.max_cycles
            < 1
            + settings.foundation_trials * self._cycles_per_trial()
            + max(1, settings.target_ideas)
        ):
            raise ValueError(
                "campaign budgets cannot reserve the foundation trials and local idea goal"
            )

    def _read_saved_settings(self):
        self.data = json.loads(self.manifest.read_text())
        saved_settings = {
            **{
                "foundation_enabled": False,
                "foundation_evidence": "",
                "search_mode": "general",
                "profile_review": "",
                "profile_sha256": "",
                "search_brief": "",
                "research_evidence": "",
                "research_sha256": "",
                "simulator_cases": [],
                "simulator_required": False,
                "simulator_max_kernel_s": 6.0,
                "simulator_timeout_s": 1200,
                "simulator_max_proxy_elements": 0,
                "device_profile_cases": [],
                "device_profile_timeout_s": 900,
                "prior_search_states": [],
                "evaluation_timeout_s": 7200,
                "parent_policy": "baseline",
                "proposals_per_round": 1,
                "target_ideas": 0,
                "proposal_axes": [],
                "foundation_trials": 0,
                "preflight_max_elements": 4096,
                "preflight_max_cases": 6,
            },
            **self.data["settings"],
        }
        return saved_settings

    def _amend_token_budget(self, saved_settings, settings, amend_token_budget_reason):
        previous = dict(saved_settings)
        requested = dict(vars(settings))
        old_cap = previous.pop("max_codex_tokens", None)
        new_cap = requested.pop("max_codex_tokens")
        has_reason = (
            isinstance(amend_token_budget_reason, str)
            and amend_token_budget_reason.strip()
        )
        extends_budget = (
            isinstance(old_cap, int)
            and old_cap > 0
            and (new_cap == 0 or new_cap > old_cap)
        )
        if previous != requested or not has_reason or not extends_budget:
            raise ValueError(
                (
                    "search settings differ from persistent state; "
                    "token cap increase or removal requires an explicit "
                    "reason"
                )
            )
        self.data.setdefault("budget_amendments", []).append(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "old_max_codex_tokens": old_cap,
                "new_max_codex_tokens": settings.max_codex_tokens,
                "reason": amend_token_budget_reason.strip(),
            }
        )
        self.data["settings"] = settings.__dict__
        if settings.max_codex_tokens == 0:
            self.data["token_limit_kind"] = (
                "audit only; search bounded by candidate and evaluation cycles"
            )
        self.save_state()

    def _start_search_state(self, settings):
        self.data = {
            "settings": settings.__dict__,
            "started": time.time(),
            "tokens": 0,
            "cached_input_tokens": 0,
            "uncached_input_tokens": 0,
            "output_tokens": 0,
            "token_limit_kind": (
                "audit only; search bounded by candidate and evaluation cycles"
                if settings.max_codex_tokens == 0
                else "soft; Codex reports after call"
            ),
            "branches": [],
            "roles": [],
            "role_calls_started": 0,
            "status": "new",
        }
        self.save_state()

    def _read_prior_baseline(self, item):
        path = Path(item["path"]).resolve(strict=True)
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise ValueError(f"prior search state changed: {path}")
        old = json.loads(raw)
        baseline = old.get("baseline") or {}
        metadata = baseline.get("metadata") or {}
        hardware = baseline.get("hardware") or {}
        if not _matches_baseline_environment(self, baseline, metadata, hardware):
            raise ValueError(
                f"prior search state has incompatible campaign identity: {path}"
            )
        return path, old, baseline

    def _collect_prior_branches(
        self, branches, baseline, path, parents, protocol, trials
    ):
        for branch in branches:
            if not branch.get("candidate") or not branch.get("sha256"):
                continue
            parent_hash = (
                baseline["sha256"]
                if branch.get("parent") == baseline.get("candidate")
                else None
            )
            trial = {
                "source_state": str(path),
                "parent_source_sha256": parent_hash,
                "candidate_source_sha256": branch["sha256"],
                "hypothesis": branch.get("hypothesis"),
                "decision": branch.get("decision"),
                "official_score": (branch.get("build_and_evaluation") or {}).get(
                    "score"
                ),
            }
            if self.settings.proposal_axes:
                trial.update(
                    {
                        "parent_source_sha256": parents.get(branch.get("parent")),
                        "hypothesis": branch.get("hypothesis")
                        or branch.get("architecture"),
                        "proposal_id": branch.get("proposal_id") or branch["candidate"],
                        "measurement_protocol": protocol,
                        "normalized_source_sha256": branch.get(
                            "normalized_source_sha256"
                        ),
                    }
                )
            trials.append(trial)

    def _record_role_usage(self, output, name, payload, workspace, planned, logdir):
        usage = output.pop("usage", {})
        input_tokens = int(usage.get("input_tokens", 0))
        cached = int(usage.get("cached_input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        if min(input_tokens, cached, output_tokens) < 0 or cached > input_tokens:
            raise ValueError("invalid Codex usage")
        tokens = input_tokens + output_tokens
        self.data["tokens"] += tokens
        self.data["cached_input_tokens"] = (
            self.data.get("cached_input_tokens", 0) + cached
        )
        self.data["uncached_input_tokens"] = (
            self.data.get("uncached_input_tokens", 0) + input_tokens - cached
        )
        self.data["output_tokens"] = self.data.get("output_tokens", 0) + output_tokens
        self.data["possible_overshoot_tokens"] = (
            max(0, self.data["tokens"] - self.settings.max_codex_tokens)
            if self.settings.max_codex_tokens
            else 0
        )
        self.data["roles"].append(
            {
                "role": name,
                "prompt": payload,
                "output": output,
                "input_hash": self._input_hash(name, workspace, payload),
                "usage": {**usage, "uncached_input_tokens": input_tokens - cached},
                "planned_tokens": planned,
                "logdir": str(logdir),
                "skills": self._skills(name),
            }
        )
        self.save_state()

    def _normalize_foundation_scope(self, decision, changes, source):
        description = str(decision.get("architectural_change", "")).lower()
        if "inspect exact-parent generated device code" in description:
            decision["kind"] = "local"
            changes.append(
                "parent device-code inspection requires the local source path"
            )
        files = decision.get("affected_computational_files")
        if isinstance(files, list) and files:
            allowed = set(computational_files(source, self.campaign.config.operator))
            extra = set(files) - allowed
            no_kernel_change = (
                str(decision.get("kernel_changes", ""))
                .strip()
                .lower()
                .startswith("none")
            )
            no_tiling_change = (
                str(decision.get("host_tiling_changes", ""))
                .strip()
                .lower()
                .startswith("none")
            )
            if _is_api_only_change(extra, source, no_kernel_change, no_tiling_change):
                decision["kind"] = "local"
                changes.append("fixed ACLNN API files require the local source path")

    def _run_single_branch_search(self):
        reason = self.budget_stop_reason()
        if (
            reason
            and not self.campaign.is_complete()
            and not (
                reason in ("Codex usage budget exhausted", "role call budget exhausted")
                and self._can_finish_committed_foundation()
            )
        ):
            self.data["status"] = reason
            self.save_state()
            return self.data
        if self.campaign.is_complete():
            self.data["status"] = "complete"
            self.save_state()
            return self.data
        while not self.campaign.is_complete():
            reason = self.budget_stop_reason()
            if reason and not (
                reason in ("Codex usage budget exhausted", "role call budget exhausted")
                and self._can_finish_committed_foundation()
            ):
                self.data["status"] = reason
                break
            if not self._run_search_branch():
                break
        if self.campaign.is_complete():
            self.data["status"] = "complete"
        self.save_state()
        return self.data
