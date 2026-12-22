# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run the staged CostModel/CRC campaign behind a single CannBot node."""

from dataclasses import asdict, dataclass, replace
import csv
import hashlib
import json
from math import isfinite
from pathlib import Path
import shutil

from cost_model.contracts import read_campaign, write_selected_contract
from cost_model.initialize import SIMULATED_SYNC, MskppBackend, can_simulate, initialize
from cost_model.plan import CasePlan
from cost_model.profile import Primitive, Profile, digest, file_digest
from cost_model.scoring import official_score

from .agent_runner import read_role_usage
from .cost_models import DEFAULT_COST_MODEL, get_cost_model_factory
from .device_profile import DeviceProfilePlan, collect as collect_device_profile
from .execution import CodexAdapter, CannBenchSteps, _validate_generated_source
from .process import DirtyEnvironment
from .profiled_alternative import ProfiledAlternative
from .report import ReportError, validate_success_report
from .config import StandaloneConfig, full_support
from .standalone_steps import StandaloneSteps
from .staged_plans import (
    ARCHITECTURE,
    ARCHITECTURE_GUIDANCE,
    STAGE_FIELDS,
    STAGE_GUIDANCE,
    code_first_select,
    plan_from_contract,
    plan_fingerprint,
    rank_stage,
    read_reference,
    reference_scales,
    reference_timings,
    timing_scales,
)
from .state import _digest, fcntl
from .realization import (
    request as realization_request,
    source_hashes,
    validate as validate_realization,
)


PLUGIN_ROOT = Path(__file__).resolve().parents[3]
IDEAS = PLUGIN_ROOT / "ideas"


def _invalid_profiled_alternative(config):
    if config.profiled_alternative is None:
        return False
    if (
        not isinstance(config.profiled_alternative, str)
        or not config.profiled_alternative
    ):
        return True
    if (
        config.max_cycles != 1
        if config.stage_mode == "combined"
        else config.max_cycles > len(STAGE_FIELDS)
    ) or config.restrict_stage_changes:
        return True
    return not config.require_realization


@dataclass(frozen=True)
class OptimizationConfig:
    max_cycles: int
    max_codex_tokens: int
    planned_role_tokens: dict[str, int]
    ideas_per_stage: dict[str, int]
    convergence_cycles: int
    selection_policy: str
    calibrate_from_reports: bool
    ub_capacity_fraction: float
    min_score_improvement: float = 0.05
    improvement_repeats: int = 1
    require_realization: bool = True
    stage_mode: str = "combined"
    restrict_stage_changes: bool = False
    max_implementation_repairs: int = 1
    device_profile_cases: int = 0
    device_profile_timeout_s: int = 30
    measurement_scenarios: int = 0
    measurement_timeout_s: int = 15
    architecture_on_plateau: bool = False
    profiled_alternative: str | None = None
    residual_model: str | None = None
    pointwise_model: str | None = None
    matmul_model: str | None = None
    cost_model: str = DEFAULT_COST_MODEL
    code_first: bool = False

    def __post_init__(self):
        get_cost_model_factory(self.cost_model)
        self._validate_budgets()
        self._validate_selection()
        if type(self.improvement_repeats) is not int or self.improvement_repeats < 0:
            raise ValueError("improvement_repeats must be a nonnegative integer")
        if (
            type(self.min_score_improvement) not in (int, float)
            or not isfinite(self.min_score_improvement)
            or self.min_score_improvement < 0
        ):
            raise ValueError("min_score_improvement must be finite and nonnegative")
        if not isinstance(self.stage_mode, str) or self.stage_mode not in {
            "combined",
            "isolated",
        }:
            raise ValueError("stage_mode must be combined or isolated")
        fraction = self.ub_capacity_fraction
        if (
            type(fraction) not in (int, float)
            or not isfinite(fraction)
            or not 0 < fraction <= 1
        ):
            raise ValueError("ub_capacity_fraction must be in (0, 1]")

    @classmethod
    def load(cls, path):
        config = cls(**_read_json(path))
        for field in ("residual_model", "pointwise_model", "matmul_model"):
            value = getattr(config, field)
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ValueError(f"{field} must name a calibration file")
                calibration = (Path(path).resolve().parent / value).resolve(strict=True)
                config = replace(config, **{field: str(calibration)})
        if config.profiled_alternative:
            source = (
                Path(path).resolve().parent / config.profiled_alternative
            ).resolve(strict=True)
            config = replace(config, profiled_alternative=str(source))
        return config

    def _validate_budgets(self):
        for name, minimum in (
            ("max_cycles", 1),
            ("max_codex_tokens", 0),
            ("convergence_cycles", 0),
            ("max_implementation_repairs", 0),
            ("device_profile_cases", 0),
            ("device_profile_timeout_s", 1),
            ("measurement_scenarios", 0),
            ("measurement_timeout_s", 1),
        ):
            value = getattr(self, name)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")
        for name, roles in (
            ("planned_role_tokens", {"contract", "explore", "implement"}),
            ("ideas_per_stage", set(STAGE_FIELDS)),
        ):
            values = getattr(self, name)
            if (
                not isinstance(values, dict)
                or values.keys() != roles
                or any(
                    type(value) is not int or value <= 0 for value in values.values()
                )
            ):
                raise ValueError(
                    f"{name} needs positive integers for {', '.join(sorted(roles))}"
                )

    def _validate_selection(self):
        if self.selection_policy not in (
            "model_only",
            "calibrated",
            "measurement",
        ):
            raise ValueError(
                "selection_policy must be model_only, calibrated or measurement"
            )
        for name in (
            "calibrate_from_reports",
            "require_realization",
            "restrict_stage_changes",
            "architecture_on_plateau",
            "code_first",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be a boolean")
        if _invalid_profiled_alternative(self):
            raise ValueError(
                "profiled alternatives require one combined cycle or one pass of isolated stages, "
                "with realization checks"
            )


def _read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _engine_digest():
    checksum = hashlib.sha256()
    for directory in (
        PLUGIN_ROOT / "cost_model",
        PLUGIN_ROOT / "evo_optimization" / "src",
    ):
        for path in sorted(directory.rglob("*.py")):
            relative = path.relative_to(PLUGIN_ROOT).as_posix().encode()
            checksum.update(len(relative).to_bytes(8, "big") + relative)
            checksum.update(path.read_bytes())
    return checksum.hexdigest()


class TokenBudgetReached(RuntimeError):
    pass


def _target_confirmed(campaign, candidate):
    if candidate["score"] < campaign.config.target_score or candidate["cycles"] < 2:
        return False
    prior = (
        campaign.root / "reports" / f"{candidate['id']}-{candidate['cycles'] - 1}.json"
    )
    try:
        return (
            validate_success_report(prior, campaign.config)
            >= campaign.config.target_score
        )
    except ReportError:
        return False


def prepare_stage_model(profile, config):
    """Construct the calibrated ranker and apply the usable UB fraction once."""
    device = profile.device
    alignment = device.ub_alignment_bytes
    safe_capacity = (
        int(device.ub_bytes * config.ub_capacity_fraction) // alignment * alignment
    )
    usable_profile = Profile(
        replace(device, ub_bytes=safe_capacity),
        profile.records.values(),
        profile.fingerprint,
        profile.modeled_soc,
        resource_rates=profile.resource_rates.values(),
    )
    backend = get_cost_model_factory(config.cost_model)(usable_profile, config)
    budget = {
        "profile_ub_bytes": device.ub_bytes,
        "usable_ub_bytes": safe_capacity,
        "fraction_applied": config.ub_capacity_fraction,
        "instruction": "usable_ub_bytes is final; do not apply the fraction again",
    }
    return backend.build(usable_profile), budget, backend


def _trial_summary(trial):
    entries = {}
    for key in (
        "parent",
        "candidate_state",
        "official_score",
        "contract",
        "improved",
        "prediction_feedback",
        "acceptance",
        "implementation_error",
        "stage_status",
    ):
        if key not in trial:
            continue
        entries[key] = trial[key]
    return entries


def _profile_budget_exhausted(optimization, candidate_id, profiles):
    if (
        candidate_id in profiles
        or len(optimization.state["cycles"]) >= optimization.config.max_cycles
    ):
        return True
    return (
        optimization.remaining_evaluations() <= 0
        or len(optimization.campaign.candidates())
        >= optimization.campaign.config.max_candidates
    )


def _cannot_confirm_candidate(candidate, trial, parent):
    if not candidate:
        return True
    return candidate["state"] != "succeeded" or (
        "confirmation" not in trial and candidate["score"] <= parent["score"]
    )


def _should_retry_architecture(optimization, trial):
    if not optimization.architecture_on_plateau:
        return False
    if trial.get("implementation_error") or trial.get("candidate_state") not in (
        None,
        "succeeded",
    ):
        return True
    return (
        "invalid_ideas" in trial.get("stage_status", {}).values()
        or trial.get("acceptance", {}).get("status")
        == "insufficient_confirmation_budget"
    )


def _supported_stage_config(config, soc, dsl, projection_310p3_platform=None):
    if not full_support(soc, dsl, projection_310p3_platform):
        # One measured candidate per cycle, rotating through exploration stages.
        config = replace(
            config,
            code_first=True,
            calibrate_from_reports=False,
            stage_mode="isolated",
        )
    elif config.code_first:
        raise ValueError("code_first requires a target without full CostModel support")
    return config


def _stage_guidance(stage, architecture, limit, restrict_scope):
    return {
        "stage": stage,
        "guidance": (ARCHITECTURE_GUIDANCE if architecture else STAGE_GUIDANCE[stage]),
        "max_ideas": limit,
        "allowed_changed_fields": sorted(
            STAGE_FIELDS[stage]
            if restrict_scope
            else set().union(*STAGE_FIELDS.values())
        ),
        "math_changes_allowed": not restrict_scope or stage == "math",
        "scope_instruction": (
            "Change only the assigned stage's fields."
            if restrict_scope
            else "The stage is an exploration focus. Mathematical reformulation, alternative algorithms, "
            "precision changes and accompanying dataflow/tiling edits are permitted by default. "
            "Preserve the benchmark tensor interface and satisfy its numerical tolerances and special values."
        ),
    }


class StagedOptimization:
    def __init__(
        self,
        campaign,
        campaign_file,
        config,
        reference_file,
        profile_file,
        baseline_source,
        codex="codex",
        *,
        adapter=None,
        steps_factory=None,
    ):
        self.campaign = campaign
        self.dsl = getattr(campaign.config, "dsl", "ascend-c")
        self.platform_310p3 = getattr(campaign.config, "projection_310p3_platform", None)
        config = _supported_stage_config(config, campaign.config.soc, self.dsl, self.platform_310p3)
        self.config = config
        self.standalone = isinstance(campaign.config, StandaloneConfig)
        self.source_operator = None if self.standalone else campaign.config.operator
        self.profiled_alternative = (
            ProfiledAlternative(
                config.profiled_alternative,
                campaign.config.operator,
                case_ids=campaign.config.case_ids,
                baseline_source=baseline_source,
                standalone=self.standalone,
            )
            if config.profiled_alternative
            else None
        )
        self.architecture_on_plateau = (
            config.architecture_on_plateau and self.profiled_alternative is None
        )
        self.codex = codex
        self.adapter = adapter or CodexAdapter(campaign, codex)
        self.steps_factory = steps_factory or self._evaluation_steps
        self._load_stage_model(campaign_file, reference_file, profile_file, config)
        self.explicit_plan = any(
            isinstance(case, CasePlan) for case in self.reference.cases
        )
        self.reference_hashes = self._verify_baseline_source(
            baseline_source, reference_file
        )
        self.root = campaign.root / "optimization"
        self.state_path = self.root / "state.json"
        self.state = None
        self.result_path = campaign.root / "optimization-result.json"
        self._pin_inputs(campaign, reference_file, profile_file)

    @staticmethod
    def _coverage_blocked(trial):
        return (
            not trial.get("candidate")
            and not trial.get("implementation_error")
            and "incomplete_coverage" in trial.get("stage_status", {}).values()
        )

    def run(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / "lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self._run_locked()

    def remaining_evaluations(self):
        return self.campaign.config.max_cycles - sum(
            row["cycles"] for row in self.campaign.candidates()
        )

    def merge_measurements(self, supplement):
        base = self.base_profile
        if supplement.device != base.device or (
            base.modeled_soc is not None and base.modeled_soc != supplement.modeled_soc
        ):
            raise ValueError(
                "supplementary profile uses a different device or simulator SoC"
            )
        added = {
            key: record
            for key, record in supplement.records.items()
            if record.ns is not None and base.lookup(key).ns is None
        }
        if not added:
            return False
        self.model = self.backend.build(
            Profile(
                self.model.profile.device,
                {**base.records, **added}.values(),
                digest([base.fingerprint, supplement.fingerprint]),
                supplement.modeled_soc,
                resource_rates=base.resource_rates.values(),
            )
        )
        return True

    def publish_result(self, winner, reason):
        self._timings(winner)
        if _digest(Path(winner["snapshot"])) != winner["sha256"]:
            raise ValueError("winning source snapshot changed")
        document = self._winner_document(winner, reason)
        if self.standalone:
            document["evaluation_backend"] = "standalone"
        if self.platform_310p3:
            document["projection_310p3"] = self.projection_310p3
        # The final measurement can belong to a rejected source. Leave the
        # host running the accepted snapshot before announcing success.
        if not self.campaign.restore_install(
            winner["id"], self.steps_factory(winner["id"])
        ):
            raise RuntimeError("campaign worker is busy during winner restoration")
        document["winner_restored"] = True
        if self.state["baseline"].get("calibration"):
            document["baseline_calibration"] = self.state["baseline"]["calibration"]
        write_selected_contract(self.result_path, document)
        self.campaign.write_status()
        return document

    def _pin_inputs(self, campaign, reference_file, profile_file):
        self.inputs = {
            "campaign_sha256": self.identity.config_sha256,
            "reference_sha256": file_digest(reference_file),
            "profile_sha256": file_digest(profile_file),
            "ideas_sha256": _digest(IDEAS),
            "baseline_sha256": _digest(self.baseline_source),
            "engine_sha256": _engine_digest(),
            "config": asdict(self.config),
        }
        for name, path in self.backend.calibration_files.items():
            self.inputs[f"{name}_sha256"] = file_digest(path)
        if self.platform_310p3:
            self.inputs["projection_310p3"] = self.projection_310p3
        if self.profiled_alternative:
            self.inputs["profiled_alternative"] = self.profiled_alternative.pins
        elif campaign.agent_backend:
            self.inputs["agent_backend"] = asdict(campaign.agent_backend)

    def _save(self):
        write_selected_contract(self.state_path, self.state)

    def _evaluation_steps(self, candidate_id):
        if self.standalone:
            return StandaloneSteps(self.campaign, candidate_id)
        steps = CannBenchSteps(self.campaign, candidate_id, codex_executable=self.codex)
        steps.auto_diagnose = False  # Every agent role in this node goes through _role.
        return steps

    def _role(self, name, workspace, extra, *, journal_workspace=None):
        if self.profiled_alternative:
            self.profiled_alternative.role(name, workspace, extra)
            self.state["roles"].append(
                {
                    "name": name,
                    "workspace": str(journal_workspace or workspace),
                    "provider": "profiled-alternative",
                    "completed": True,
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                }
            )
            self._save()
            return
        cap = self.config.max_codex_tokens
        planned = self.config.planned_role_tokens[name]
        if cap and self.state["tokens"] + planned > cap:
            raise TokenBudgetReached(f"insufficient reserved tokens for {name}")
        call = {
            "name": name,
            "workspace": str(journal_workspace or workspace),
            "planned_tokens": planned,
        }
        self.state["roles"].append(call)
        self._save()
        logdir = self.adapter.role(name, workspace, extra=extra)
        call["logdir"] = str(logdir)
        self._save()
        self._record_usage(call)

    def _record_usage(self, call):
        usage = read_role_usage(Path(call["logdir"]))
        if not isinstance(usage, dict) or any(
            type(usage.get(key)) is not int or usage[key] < 0
            for key in ("input_tokens", "output_tokens")
        ):
            call.pop("usage", None)
            if self.config.max_codex_tokens:
                raise RuntimeError(
                    f"{call['name']} completed without valid agent usage"
                )
        else:
            call["usage"] = usage
            self.state["tokens"] += usage["input_tokens"] + usage["output_tokens"]
        call["completed"] = True
        self._save()

    def _candidate(self, trial, source, *, after_success=None):
        row = self._find_submission(trial, source)
        candidate_id = row["id"]
        if row["state"] in ("queued", "pending_confirmation"):
            if self.remaining_evaluations() <= 0:
                raise RuntimeError(
                    "no evaluation capacity remains for the submitted candidate"
                )
            pending = candidate_id if row["state"] == "pending_confirmation" else None
            if (
                self.campaign.run_next(
                    self.steps_factory(candidate_id),
                    confirmation_for=pending,
                    require_confirmation=self.remaining_evaluations() > 1,
                    continue_after_target=True,
                    after_success=after_success,
                )
                != candidate_id
            ):
                raise RuntimeError(
                    "campaign worker is busy or the submitted candidate could not be evaluated"
                )
            return self._candidate(trial, source, after_success=after_success)
        if row["state"] == "running":
            # The worker checks the host marker and recovers abandoned running rows under its locks.
            self.campaign.run_next(
                self.steps_factory(candidate_id), remeasure_for=candidate_id
            )
            current = next(
                item
                for item in self.campaign.candidates()
                if item["id"] == candidate_id
            )
            if current["state"] == "running":
                raise RuntimeError("campaign worker is still busy")
            return self._candidate(trial, source, after_success=after_success)
        if self.campaign.active_process():
            raise RuntimeError(
                "an interrupted evaluation requires CRC process recovery"
            )
        if row["state"] == "interrupted" and self.remaining_evaluations() > 0:
            self.campaign.retry(candidate_id)
            return self._candidate(trial, source, after_success=after_success)
        return row

    def _timings(self, row):
        report = Path(row["report"])
        if validate_success_report(report, self.campaign.config) != row["score"]:
            raise ValueError("official report score differs from campaign state")
        data = _read_json(report)
        cases = data["cases"] if self.standalone else data["operators"][0]["cases"]
        return {case["case_id"]: case["elapsed_us"] * 1000 for case in cases}

    def _anchors(self, row):
        if self.identity.score_anchors_ns is not None:
            return self.identity.score_anchors_ns
        return {
            case["case_id"]: (case["baseline_perf_us"] * 1000, case["t_hw_us"] * 1000)
            for case in _read_json(row["report"])["operators"][0]["cases"]
        }

    def _calibrate_baseline(self, row):
        if not self.config.calibrate_from_reports:
            return
        path = self.root / "baseline-calibration.json"
        calibration = self.state["baseline"].get("calibration")
        if calibration:
            if file_digest(path) != calibration["sha256"]:
                raise ValueError("baseline calibration changed after measurement")
            return
        modeled = reference_timings(
            self.reference, self.model, self.identity.identity["soc"]
        )
        measured = self._timings(row)
        scales = timing_scales(modeled, measured)
        anchors = self._anchors(row)
        write_selected_contract(
            path,
            {
                "candidate": row["id"],
                "source_sha256": row["sha256"],
                "reference_sha256": self.inputs["reference_sha256"],
                "profile_sha256": self.inputs["profile_sha256"],
                "report": row["report"],
                "report_sha256": file_digest(Path(row["report"])),
                "modeled_ns": modeled,
                "measured_ns": measured,
                "case_time_scales": scales,
                "modeled_score": official_score(modeled, anchors),
                "calibrated_score": official_score(measured, anchors),
                "official_score": row["score"],
            },
        )
        self.state["baseline"]["calibration"] = {
            "path": str(path),
            "sha256": file_digest(path),
        }
        self._save()

    def _profile_installed(self, candidate_id):
        if self.standalone:  # The bundled profiler invokes the CANN Bench callable.
            return
        profiles = self.state.setdefault("device_profiles", {})
        if _profile_budget_exhausted(self, candidate_id, profiles):
            return
        row = self._row(candidate_id)
        if _target_confirmed(self.campaign, row):
            return
        cases = _read_json(row["report"])["operators"][0]["cases"]
        priorities = []
        for case in cases:
            name = case["case_id"]
            baseline, hardware = case["baseline_perf_us"], case["t_hw_us"]
            # The score formula uses ns, including the fallback baseline floor.
            anchors = {name: (baseline * 1000, hardware * 1000)}
            measured = official_score({name: case["elapsed_us"] * 1000}, anchors)
            at_anchor = official_score({name: hardware * 1000}, anchors)
            gain = (
                at_anchor - measured
                if measured is not None and at_anchor is not None
                else 0
            )
            priorities.append((-max(0, gain), name))
        case_ids = tuple(
            name for _, name in sorted(priorities)[: self.config.device_profile_cases]
        )
        if not case_ids:
            return
        record = {"status": "interrupted", "case_ids": list(case_ids)}
        profiles[candidate_id] = record
        self._save()
        try:
            manifest = collect_device_profile(
                self.campaign,
                candidate_id,
                DeviceProfilePlan(case_ids, self.config.device_profile_timeout_s),
                already_installed=True,
            )
            record.update(
                status="captured",
                manifest=str(manifest),
                sha256=file_digest(manifest),
            )
        except DirtyEnvironment:
            raise
        except (OSError, RuntimeError, ValueError, KeyError, csv.Error) as exc:
            record.update(status="unavailable", reason=str(exc))
        self._save()

    def _device_profile_evidence(self, parent):
        record = self.state.get("device_profiles", {}).get(parent["id"])
        if not record or record["status"] != "captured":
            return record
        manifest = Path(record["manifest"])
        if file_digest(manifest) != record["sha256"]:
            raise ValueError("device profile manifest changed after capture")
        saved = _read_json(manifest)
        if saved["source_sha256"] != parent["sha256"]:
            raise ValueError("device profile belongs to another source")
        summaries = []
        for item in saved["cases"]:
            path = Path(item["summary_path"])
            if file_digest(path) != item["summary_sha256"]:
                raise ValueError("device profile summary changed after capture")
            summaries.append(_read_json(path))
        return {**record, "cases": summaries, "interpretation": saved["evidence_kind"]}

    def _measure_missing(self, folder, requests):
        limit = self.config.measurement_scenarios
        if self.platform_310p3 or not limit or "measurement_recovery" in self.state:
            return False
        eligible = []
        for request in requests:
            key = Primitive(**request)
            if can_simulate(key) or (key.op == "Sync" and key.path in SIMULATED_SYNC):
                eligible.append(key)
        keys = eligible[:limit]
        if not keys:
            return False
        recovery = {
            "workspace": str(folder),
            "status": "interrupted",
            "requested": requests,
            "attempted": [asdict(key) for key in keys],
        }
        self.state["measurement_recovery"] = recovery
        self._save()
        timeout = self.config.measurement_timeout_s
        cann = Path(f"/usr/local/Ascend/cann-{self.campaign.config.cann_version}")
        try:
            manifest = self._measure_profile_supplement(cann, timeout, keys, limit)
            supplement = Profile.load(manifest)
            usable = self.merge_measurements(supplement)
            recovery.update(
                status="measured" if usable else "unavailable",
                manifest=str(manifest),
                sha256=file_digest(manifest),
                missing=[
                    {"primitive": asdict(key), "reason": record.reason}
                    for key, record in supplement.records.items()
                    if record.ns is None
                ],
            )
        except (OSError, ValueError, KeyError) as exc:
            recovery.update(status="unavailable", reason=str(exc))
            usable = False
        self._save()
        return usable

    def _proposal(
        self, parent, current, folder, stage, anchors, reference, measured_ns
    ):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "ranking.json"
        if path.exists():
            return _read_json(path)
        architecture = stage == ARCHITECTURE
        limit = 1 if architecture else self.config.ideas_per_stage[stage]
        local_tiling = stage == "tiling" and self.architecture_on_plateau
        restrict_scope = not architecture and (
            self.config.restrict_stage_changes or local_tiling
        )
        handoff = folder / "handoff.json"
        previous = next(
            (
                role
                for role in reversed(self.state["roles"])
                if role["workspace"] == str(folder) and role.get("completed")
            ),
            None,
        )
        if not previous:
            handoff.unlink(missing_ok=True)
            stage_input = self._stage_prompt(
                stage, architecture, limit, restrict_scope, parent, anchors, current
            )
            self._explore_stage(stage_input, reference, measured_ns, folder)
        proposal = _read_json(handoff)
        measured_plans = self._pending_measurement_plans()

        def compare():
            if self.config.code_first:
                return code_first_select(proposal, self.identity, measured_ns, anchors)
            scales = (
                reference_scales(
                    reference, self.model, self.identity.identity["soc"], measured_ns
                )
                if self.config.calibrate_from_reports
                else None
            )
            return rank_stage(
                stage,
                proposal["ideas"],
                limit,
                current,
                self.identity,
                self.model,
                **self._stage_ranking_options(
                    scales, anchors, restrict_scope, measured_plans
                ),
            )

        evidence, selected = compare()
        if evidence["status"] == "incomplete_coverage" and self._measure_missing(
            folder, evidence["measurement_requests"]
        ):
            evidence, selected = compare()
        recovery = self.state.get("measurement_recovery")
        if recovery and recovery["workspace"] == str(folder):
            evidence["measurement_recovery"] = recovery
        write_selected_contract(path, {**evidence, "selected_contract": selected})
        return _read_json(path)

    def _profile_coverage(self):
        series = {}
        for primitive, record in self.model.profile.records.items():
            if record.ns is None:
                continue
            series.setdefault(primitive.series, []).append(primitive)
        rows = []
        for _, points in sorted(series.items()):
            signature = points[0].document()
            del signature["elements"]
            sizes = sorted(point.elements for point in points)
            rows.append(
                {
                    **signature,
                    "min_elements": sizes[0],
                    "max_elements": sizes[-1],
                    "sampled_elements": sizes,
                }
            )
        return rows

    def _trial(self, parent, reference, trial, folder):
        folder.mkdir(parents=True, exist_ok=True)
        measured_ns = self._timings(parent)
        anchors = self._anchors(parent)
        parent_source = Path(parent["snapshot"])
        if _digest(parent_source) != parent["sha256"]:
            raise ValueError("parent snapshot changed")
        winner = self._select_trial_contract(
            reference, trial, parent, folder, anchors, measured_ns
        )
        if winner is None:
            return None
        contract_path = folder / "crc-selected-contract.json"
        write_selected_contract(contract_path, winner)
        source = folder / "source"
        if "submission" not in trial and not self._prepare_submission(
            source, parent_source, trial, winner, contract_path, folder
        ):
            return None
        after_success = None
        if self.config.device_profile_cases and not self.config.improvement_repeats:

            def after_success(candidate_id):
                if (
                    self._row(candidate_id)["score"]
                    > parent["score"] + self.config.min_score_improvement
                ):
                    self._profile_installed(candidate_id)

        row = self._candidate(trial, source, after_success=after_success)
        trial["candidate"] = row["id"]
        trial["contract"] = str(contract_path)
        trial["contract_sha256"] = file_digest(contract_path)
        trial["candidate_state"] = row["state"]
        trial["official_score"] = row["score"]
        if row["state"] == "succeeded" and not self.config.code_first:
            self._measure_prediction_error(winner, row, trial, measured_ns, folder)
        return row

    def _row(self, candidate_id):
        return next(
            row for row in self.campaign.candidates() if row["id"] == candidate_id
        )

    def _confirmation_scores(self, row, start):
        # An interrupted attempt consumes a worker cycle but may produce no
        # report. Count successful full reports, not attempts, for confirmation.
        scores = []
        for index in range(start, row["cycles"] + 1):
            path = self.campaign.root / "reports" / f"{row['id']}-{index}.json"
            if path.exists():
                scores.append(validate_success_report(path, self.campaign.config))
        return scores

    def _accept(self, parent, candidate, trial):
        """Repeat both sources and require separated observed score ranges.

        This is a conservative finite-repeat rule, not a significance test.
        Persist the report requirement before evaluation so resume is idempotent.
        """
        if _cannot_confirm_candidate(candidate, trial, parent):
            trial["acceptance"] = {"status": "not_improved"}
            return False
        confirmation = trial.setdefault(
            "confirmation",
            {
                "parent_start": parent["cycles"],
                "candidate_start": 1,
                "required_reports": 1 + self.config.improvement_repeats,
            },
        )
        self._save()
        needed = self._stage_confirmation(confirmation, parent, candidate)
        if needed > self.remaining_evaluations():
            trial["acceptance"] = {
                "status": "insufficient_confirmation_budget",
                "evaluations_needed": needed,
            }
            return False

        def profile_confirmed_candidate(candidate_id):
            current = self._row(candidate_id)
            candidate_scores = self._confirmation_scores(
                current, confirmation["candidate_start"]
            )
            if len(candidate_scores) < confirmation["required_reports"]:
                return
            parent_scores = self._confirmation_scores(
                self._row(parent["id"]), confirmation["parent_start"]
            )
            if (
                min(candidate_scores) - max(parent_scores)
                > self.config.min_score_improvement
            ):
                self._profile_installed(candidate_id)

        if not self._confirm_pair(
            parent, candidate, confirmation, profile_confirmed_candidate, trial
        ):
            return False
        return self._record_confirmed_gain(parent, confirmation, candidate, trial)

    def _run_locked(self):
        self._journal_initial_state()
        if self.result_path.exists():
            return verify_result(self.campaign, self.result_path)
        self._restore_measurements()
        self._resume_role_budget()
        parent, profile_baseline = self._evaluate_baseline()
        parent, reference, stale, coverage_blocked, architecture_used = (
            self._replay_cycles(parent)
        )

        parent = self._recover_accepted_parent(profile_baseline, parent)

        reason = "optimization_cycle_budget"
        completed = sum("improved" in trial for trial in self.state["cycles"])
        number = completed
        while True:
            stop_reason, architecture = self._cycle_stop(
                number, parent, stale, coverage_blocked, architecture_used
            )
            if stop_reason:
                reason = stop_reason
                break
            if number == len(self.state["cycles"]):
                stop_reason = self._start_cycle(parent, architecture)
                if stop_reason:
                    reason = stop_reason
                    break
            trial = self.state["cycles"][number]
            if trial["parent"] != parent["id"]:
                raise ValueError("cycle parent differs from the best official result")
            try:
                candidate = self._trial(
                    parent, reference, trial, self.root / f"cycle-{number + 1}"
                )
            except TokenBudgetReached:
                reason = "token_budget"
                break
            parent, reference = self._capture_official_cycle(
                parent, candidate, trial, reference
            )
            stale = self._stale_cycles(stale, trial)
            coverage_blocked = (
                coverage_blocked + 1 if self._coverage_blocked(trial) else 0
            )
            architecture_used |= bool(trial.get("architecture"))
            self._save()
            number += 1
        return self.publish_result(parent, reason)

    def _cycle_stop(self, number, parent, stale, coverage_blocked, architecture_used):
        if _target_confirmed(self.campaign, parent):
            return "target_score", False
        if number:
            previous = self.state["cycles"][number - 1]
            if previous.get("architecture") and not previous["improved"]:
                return (
                    "incomplete_model_coverage"
                    if self._coverage_blocked(previous)
                    else "convergence"
                ), False
        if (
            self.config.convergence_cycles
            and coverage_blocked >= self.config.convergence_cycles
        ):
            return "incomplete_model_coverage", False
        plateau = (
            self.config.convergence_cycles and stale >= self.config.convergence_cycles
        )
        architecture = (
            plateau and self.architecture_on_plateau and not architecture_used
        )
        if plateau and not architecture:
            return "convergence", False
        if number == self.config.max_cycles:
            if self.state["cycles"] and self._coverage_blocked(
                self.state["cycles"][-1]
            ):
                return "incomplete_model_coverage", False
            return "optimization_cycle_budget", False
        return None, architecture

    def _stale_cycles(self, stale, trial):
        if trial["improved"] or self._coverage_blocked(trial):
            return 0
        if _should_retry_architecture(self, trial):
            return 0
        return stale + 1

    def _trial_plan(self, trial):
        path = Path(trial["contract"])
        if file_digest(path) != trial["contract_sha256"]:
            raise ValueError("reference contract changed after candidate verification")
        if self.config.code_first:
            # The accepted source and report identify the parent. It has no modeled plan.
            return replace(self.reference, cases=())
        return plan_from_contract(_read_json(path), self.identity)

    def _load_stage_model(self, campaign_file, reference_file, profile_file, config):
        self.identity = read_campaign(campaign_file)
        self.reference = read_reference(_read_json(reference_file), self.identity)
        self.base_profile = Profile.load(profile_file)
        if self.platform_310p3:
            from cost_model.projection import project_310p3_campaign

            self.base_profile, self.projection_310p3 = project_310p3_campaign(
                self.base_profile, Path(self.platform_310p3), (self.reference,),
            )
        self.model, self.ub_budget, self.backend = prepare_stage_model(
            self.base_profile, config
        )
        if not config.code_first:
            reference_timings(self.reference, self.model, self.identity.identity["soc"])

    def _verify_baseline_source(self, baseline_source, reference_file):
        self.baseline_source = baseline_source.resolve(strict=True)
        if not self.baseline_source.is_dir():
            raise ValueError("baseline source must be a directory")
        # Prepared references bind the modeled implementation to its build inputs.
        # Fail before compiling or launching agents if a stale source is supplied.
        bound = _read_json(reference_file).get("source", {}).get("files_sha256", {})
        require_pins = self.explicit_plan or self.standalone
        if not require_pins and not bound:
            return {}
        inventory = source_hashes(
            self.baseline_source, self.source_operator, dsl=self.dsl
        )
        if require_pins and not inventory.keys() <= bound.keys():
            raise ValueError("the baseline plan must bind all operator source hashes")
        for relative, expected in bound.items():
            path = (self.baseline_source / relative).resolve(strict=True)
            if not path.is_relative_to(self.baseline_source):
                raise ValueError(f"reference baseline source mismatch: {relative}")
            actual = inventory[relative] if relative in inventory else file_digest(path)
            if actual != expected:
                raise ValueError(f"reference baseline source mismatch: {relative}")
        # Only inherit verified computational inputs, never unrelated build pins.
        return {name: bound[name] for name in inventory if name in bound}

    def _winner_document(self, winner, reason):
        trial = next(
            (
                trial
                for trial in self.state["cycles"]
                if trial.get("candidate") == winner["id"]
            ),
            {},
        )
        document = {
            "status": "succeeded",
            "stop_reason": reason,
            "candidate": winner["id"],
            "source": winner["snapshot"],
            "source_sha256": winner["sha256"],
            "report": winner["report"],
            "report_sha256": file_digest(Path(winner["report"])),
            "official_score": winner["score"],
            "selected_contract": trial.get("contract"),
            "selected_contract_sha256": trial.get("contract_sha256"),
            "optimization_cycles": sum(
                "improved" in trial for trial in self.state["cycles"]
            ),
            "evaluation_cycles": sum(
                row["cycles"] for row in self.campaign.candidates()
            ),
            "codex_tokens": self.state["tokens"],
            "target_score": self.campaign.config.target_score,
            "target_achieved": _target_confirmed(self.campaign, winner),
            "target_gap": max(0, self.campaign.config.target_score - winner["score"]),
            "resource_budget": self.ub_budget,
            "selection_objective": "official_score",
            "realization": (
                {
                    **trial["realization"],
                    "path": str(Path(winner["snapshot"]) / "implementation.json"),
                }
                if trial.get("realization")
                else None
            ),
            "accepted_candidates": [self.state["baseline"]["submission"]["seq"]]
            + [
                t["submission"]["seq"]
                for t in self.state["cycles"]
                if t.get("improved")
            ],
            "optimization_state_sha256": file_digest(self.state_path),
        }
        return document

    def _measure_prediction_error(self, winner, row, trial, measured_ns, folder):
        predictions = winner["selection"]["predictions"]
        actual_ns = self._timings(row)
        trial["prediction_feedback"] = {
            "measurement_report": row["report"],
            "measurement_report_sha256": file_digest(Path(row["report"])),
            "predicted_official_score": winner["selection"]["predicted_official_score"],
            "measured_official_score": row["score"],
            "ranking_status": winner["selection"]["ranking_status"],
            "cases": [
                dict(
                    case_id=c["name"],
                    predicted_ns=c["device_time_ns"],
                    raw_predicted_ns=c["raw_device_time_ns"],
                    analytic_time_ns=c.get("analytic_time_ns"),
                    residual_features=c.get("residual_features"),
                    actual_ns=actual_ns[c["name"]],
                    residual_ns=actual_ns[c["name"]] - c["device_time_ns"],
                    predicted_delta_ns=c["device_time_ns"] - measured_ns[c["name"]],
                    actual_delta_ns=actual_ns[c["name"]] - measured_ns[c["name"]],
                )
                for c in predictions
            ],
            "note": (
                "Reference scaling is not mechanism or workload "
                "calibration. These are prediction errors, not "
                "confidence bounds."
            ),
        }
        write_selected_contract(
            folder / "prediction-feedback.json", trial["prediction_feedback"]
        )

    def _record_confirmed_gain(self, parent, confirmation, candidate, trial):
        parent_scores = self._confirmation_scores(
            self._row(parent["id"]), confirmation["parent_start"]
        )
        candidate_scores = self._confirmation_scores(
            self._row(candidate["id"]), confirmation["candidate_start"]
        )
        scores = {"parent": parent_scores, "candidate": candidate_scores}
        margin = min(candidate_scores) - max(parent_scores)
        accepted = margin > self.config.min_score_improvement
        trial["acceptance"] = {
            "status": "accepted" if accepted else "unconfirmed_improvement",
            "scores": scores,
            "conservative_gain": margin,
            "minimum_gain": self.config.min_score_improvement,
        }
        return accepted

    def _pending_measurement_plans(self):
        measured_plans = None
        if not self.config.code_first and self.config.selection_policy == "measurement":
            measured_plans = {
                plan_fingerprint(self._trial_plan(trial))
                for trial in self.state["cycles"]
                if trial.get("candidate_state") == "succeeded"
            }
            measured_plans.add(plan_fingerprint(self.reference))
        return measured_plans

    def _journal_initial_state(self):
        self.state = (
            _read_json(self.state_path)
            if self.state_path.exists()
            else {
                "inputs": self.inputs,
                "baseline": {},
                "cycles": [],
                "roles": [],
                "tokens": 0,
            }
        )
        if self.state["inputs"] != self.inputs:
            raise ValueError(
                "optimization inputs differ from pinned state; use a new run root"
            )
        if not self.state_path.exists() and self.campaign.candidates():
            raise ValueError("optimization requires its own campaign root")

    def _resume_role_budget(self):
        for call in self.state["roles"]:
            if "logdir" in call and not call.get("completed"):
                self._record_usage(call)
        if self.config.max_codex_tokens and any(
            "usage" not in call for call in self.state["roles"]
        ):
            raise RuntimeError(
                "previous agent call has unknown usage; inspect the command logs"
            )
        self.campaign.config.verify_sources()
        self.campaign.ensure_agent_settings(self.codex)
        self._save()

    def _select_trial_contract(
        self, reference, trial, parent, folder, anchors, measured_ns
    ):
        current = reference
        winner = None
        stages = list(STAGE_FIELDS)
        if trial.get("architecture"):
            stages = [ARCHITECTURE]
        elif self.config.stage_mode == "isolated":
            earlier = self.state["cycles"][: self.state["cycles"].index(trial)]
            stages = [
                stages[sum(not t.get("architecture") for t in earlier) % len(stages)]
            ]
        trial["stages"] = stages
        trial["stage_status"] = {}
        for stage in stages:
            evidence = self._proposal(
                parent,
                current,
                folder / stage,
                stage,
                anchors,
                reference,
                measured_ns,
            )
            trial["stage_status"][stage] = evidence["status"]
            selected = evidence["selected_contract"]
            if selected:
                if not self.config.code_first:
                    current = plan_from_contract(selected, self.identity)
                winner = selected
        return winner

    def _prepare_trial_source(self, source, parent_source):
        completed_roles = {
            role["name"]
            for role in self.state["roles"]
            if role["workspace"] == str(source) and role.get("completed")
        }
        if not completed_roles:
            if source.exists():
                shutil.rmtree(source)
            shutil.copytree(parent_source, source)
        if not self.config.code_first and not (source / "CONTRACT.md").is_file():
            self._role("contract", source, "")
            if not (source / "CONTRACT.md").is_file():
                raise ValueError("contract role did not produce CONTRACT.md")
        return completed_roles

    def _implement_contract(self, source, contract_path, winner):
        if self.config.code_first:
            self._role(
                "implement",
                source,
                "\n\nCode-first optimization idea. Implement it directly by "
                "editing the computational source; do not author an execution "
                "plan. Keep the project buildable and the benchmark interface "
                "unchanged.\n" + contract_path.read_text(encoding="utf-8"),
            )
        else:
            self._role(
                "implement",
                source,
                "\n\nSelected CostModel contract. "
                "Realize the complete plan for every case.\n"
                + contract_path.read_text(encoding="utf-8")
                + (
                    "\n\nImplementation handoff:\n"
                    + json.dumps(
                        realization_request(
                            winner,
                            file_digest(contract_path),
                            self.ub_budget,
                            standalone=self.standalone,
                        )
                    )
                    if self.config.require_realization
                    else ""
                ),
            )

    def _verify_trial_implementation(
        self, source, parent_source, trial, winner, contract_path
    ):
        _validate_generated_source(
            source,
            parent_source,
            self.source_operator,
            preserve_layout=True,
            dsl=self.dsl,
        )
        if self.config.require_realization and not self.config.code_first:
            trial["realization"] = validate_realization(
                source,
                self.source_operator,
                winner,
                file_digest(contract_path),
                self.model,
                self.identity,
                reference_hashes=self.reference_hashes,
            )

    def _repair_trial_implementation(self, folder, repairs, source, contract_path, exc):
        # A dedicated workspace identifies this repair durably. The
        # role still edits source in place and uses the normal token
        # reservation and usage accounting.
        repair_workspace = folder / f"repair-{len(repairs) + 1}"
        repair_workspace.mkdir(exist_ok=True)
        repaired = any(
            role["workspace"] == str(repair_workspace) and role.get("completed")
            for role in self.state["roles"]
        )
        if not repaired:
            instructions = (
                "Implement the selected idea and preserve the benchmark interface."
                if self.config.code_first
                else "Preserve the selected plan and benchmark interface. Read CONTRACT.md. "
                "Rewrite implementation.json after editing source. "
                "Each source_checks.contains must be a single executable-line substring."
            )
            self._role(
                "implement",
                source,
                f"Repair the implementation in {source}. {instructions} "
                f"Read the selected contract at {contract_path}. Validation failed: {exc}",
                journal_workspace=repair_workspace,
            )
        repairs.append({"workspace": str(repair_workspace), "error": str(exc)})
        self._save()

    def _restore_measurements(self):
        recovery = self.state.get("measurement_recovery")
        if recovery and recovery["status"] == "measured":
            manifest = Path(recovery["manifest"])
            if file_digest(manifest) != recovery["sha256"]:
                raise ValueError("supplementary profile changed after calibration")
            self.merge_measurements(Profile.load(manifest))

    def _evaluate_baseline(self):
        profile_baseline = (
            self._profile_installed if self.config.device_profile_cases else None
        )
        parent = self._candidate(
            self.state["baseline"],
            self.baseline_source,
            after_success=profile_baseline,
        )
        if parent["state"] != "succeeded":
            raise RuntimeError(
                f"baseline failed official verification: {parent['error']}"
            )
        self._calibrate_baseline(parent)
        return parent, profile_baseline

    def _replay_cycles(self, parent):
        reference = self.reference
        stale = 0
        coverage_blocked = 0
        architecture_used = False
        for trial in self.state["cycles"]:
            if "improved" not in trial:
                break
            stale = self._stale_cycles(stale, trial)
            coverage_blocked = (
                coverage_blocked + 1 if self._coverage_blocked(trial) else 0
            )
            architecture_used |= bool(trial.get("architecture"))
            if trial["improved"]:
                parent = next(
                    row
                    for row in self.campaign.candidates()
                    if row["id"] == trial["candidate"]
                )
                reference = self._trial_plan(trial)
        return parent, reference, stale, coverage_blocked, architecture_used

    def _recover_accepted_parent(self, profile_baseline, parent):
        # A confirmation may have been interrupted while remeasuring the
        # accepted parent, rather than the new submission. Recover that source
        # through the same durable worker before consuming its timings.
        if parent["state"] in (
            "running",
            "interrupted",
            "queued",
            "pending_confirmation",
        ):
            parent_trial = next(
                (t for t in self.state["cycles"] if t.get("candidate") == parent["id"]),
                self.state["baseline"],
            )
            parent = self._candidate(
                parent_trial,
                Path(parent["snapshot"]),
                after_success=profile_baseline
                if parent_trial is self.state["baseline"]
                else None,
            )
        if parent["state"] != "succeeded":
            raise RuntimeError("accepted parent is not a passing candidate")
        return parent

    def _find_submission(self, trial, source):
        if "submission" not in trial:
            trial["submission"] = {
                "seq": len(self.campaign.candidates()) + 1,
                "sha256": _digest(source),
            }
            self._save()
        submission = trial["submission"]
        row = next(
            (
                row
                for row in self.campaign.candidates()
                if row["seq"] == submission["seq"]
            ),
            None,
        )
        if row is None:
            if _digest(source) != submission["sha256"]:
                raise ValueError("candidate source changed before submission")
            candidate_id = self.campaign.submit(source)
            row = next(
                row for row in self.campaign.candidates() if row["id"] == candidate_id
            )
        if (
            row["sha256"] != submission["sha256"]
            or _digest(Path(row["snapshot"])) != row["sha256"]
        ):
            raise ValueError("candidate differs from the optimization submission")
        return row

    def _measure_profile_supplement(self, cann, timeout, keys, limit):
        backend = MskppBackend(
            cann / "python/site-packages",
            cann / "aarch64-linux/data/platform_config",
            scenario_timeout_s=timeout,
        )
        sync = {key.path for key in keys if key.op == "Sync"}
        manifest, _ = initialize(
            self.root / "measurement-cache",
            self.base_profile.device,
            [key for key in keys if key.op != "Sync"],
            backend,
            mskpp_sync=bool(sync),
            requested_sync=sync,
            max_scenarios=limit,
            workers=min(len(keys), 4),
            timeout_s=timeout,
        )
        return manifest

    def _stage_prompt(
        self, stage, architecture, limit, restrict_scope, parent, anchors, current
    ):
        stage_input = {
            **_stage_guidance(stage, architecture, limit, restrict_scope),
            "parent_snapshot": parent["snapshot"],
            "official_report": parent["report"],
            "device_profile_evidence": self._device_profile_evidence(parent),
            "evidence_instruction": (
                "Distinguish measured pipe activity, model estimates and inferences. "
                "For each idea name the supporting observation, expected effect and "
                "falsification condition in expected_mechanism. If counters are absent, "
                "explain what the official timings and source support."
            ),
            "idea_catalog": str(IDEAS / "README.md"),
            "device": asdict(self.model.profile.device),
            "resource_budget": self.ub_budget,
            "objective": "maximize the campaign score using the supplied case timing anchors",
            "score_anchors_ns": anchors,
            "target_score": self.campaign.config.target_score,
            "current_official_score": parent["score"],
            "acceptance_rule": {
                "minimum_gain_points": self.config.min_score_improvement,
                "repeats_per_source": self.config.improvement_repeats,
            },
            "profile_coverage": self._profile_coverage(),
            "resource_rates": [
                asdict(rate) for rate in self.model.profile.resource_rates.values()
            ],
            "previous_cycles": [
                _trial_summary(trial)
                for trial in self.state["cycles"]
                if "improved" in trial
            ],
            "reference": [asdict(case) for case in current.cases],
        }
        if self.platform_310p3:
            elements = self.projection_310p3["dma_service"]["transfer_bytes"] // 4
            stage_input["projection_scope"] = (
                f"Use explicit single-core Vector phases and contiguous FP32 GM/UB transfers of {elements} elements. "
                "Use the vector primitives and flag pairs in profile_coverage. Keep the kernel and compiler "
                "target on Ascend310P3. Independent input/output queues can use one or two slots. "
                "Return an empty ideas list if this stage has no feasible change inside the projection scope."
            )
        return stage_input

    def _stage_confirmation(self, confirmation, parent, candidate):
        needed = sum(
            max(
                0,
                confirmation["required_reports"]
                - len(
                    self._confirmation_scores(
                        self._row(row["id"]), confirmation[f"{name}_start"]
                    )
                ),
            )
            for name, row in (("parent", parent), ("candidate", candidate))
        )
        return needed

    def _run_confirmation(self, row, profile_confirmed_candidate, name):
        if (
            self.campaign.run_next(
                self.steps_factory(row["id"]),
                remeasure_for=row["id"],
                require_confirmation=False,
                continue_after_target=True,
                after_success=(
                    profile_confirmed_candidate
                    if name == "candidate" and self.config.device_profile_cases
                    else None
                ),
            )
            != row["id"]
        ):
            raise RuntimeError(
                "campaign worker is busy during improvement confirmation"
            )

    def _capture_official_cycle(self, parent, candidate, trial, reference):
        improved = self._accept(parent, candidate, trial)
        parent = self._row(parent["id"])
        if candidate:
            candidate = self._row(candidate["id"])
            trial["official_score"] = candidate["score"]
        trial["improved"] = improved
        if improved:
            parent = candidate
            reference = self._trial_plan(trial)
        return parent, reference

    def _prepare_submission(
        self, source, parent_source, trial, winner, contract_path, folder
    ):
        completed_roles = self._prepare_trial_source(source, parent_source)
        if "implement" not in completed_roles:
            self._implement_contract(source, contract_path, winner)
        while True:
            try:
                self._verify_trial_implementation(
                    source, parent_source, trial, winner, contract_path
                )
                self._compile_check(source, folder)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                trial["implementation_error"] = str(exc)
                repairs = trial.setdefault("implementation_repairs", [])
                self._save()
                if len(repairs) >= self.config.max_implementation_repairs:
                    return False
                self._repair_trial_implementation(
                    folder, repairs, source, contract_path, exc
                )
                continue
            trial.pop("implementation_error", None)
            break
        return True

    def _compile_check(self, source, folder):
        """Compile the candidate source before submission (pre-submit precheck).

        A broken build is fed back to the implement role for repair instead of
        consuming a candidate ID and surfacing only at the candidate build stage.
        """
        check_id = f"{folder.name}-precheck"
        steps = self.steps_factory(check_id)
        try:
            steps.build(source)
        except Exception as exc:
            logdir = getattr(exc, "logdir", None)
            tail = ""
            if logdir:
                stderr = Path(logdir) / "stderr.log"
                if stderr.is_file():
                    tail = "\n".join(
                        stderr.read_text(errors="replace").splitlines()[-40:]
                    )
            raise ValueError(
                f"candidate build failed: {exc}\n--- build stderr tail ---\n{tail}"
            ) from exc

    def _confirm_pair(
        self, parent, candidate, confirmation, profile_confirmed_candidate, trial
    ):
        for name, initial in (("parent", parent), ("candidate", candidate)):
            row = self._row(initial["id"])
            while (
                len(self._confirmation_scores(row, confirmation[f"{name}_start"]))
                < confirmation["required_reports"]
            ):
                self._run_confirmation(row, profile_confirmed_candidate, name)
                row = self._row(row["id"])
                if row["state"] == "succeeded":
                    continue
                if name == "parent":
                    raise RuntimeError(
                        "accepted parent failed improvement remeasurement"
                    )
                trial["acceptance"] = {"status": "candidate_confirmation_failed"}
                return False
        return True

    def _start_cycle(self, parent, architecture):
        if self.remaining_evaluations() <= 0:
            return "evaluation_cycle_budget"
        if len(self.campaign.candidates()) >= self.campaign.config.max_candidates:
            return "candidate_budget"
        self.state["cycles"].append(
            {
                "parent": parent["id"],
                "architecture": bool(architecture),
            }
        )
        self._save()
        return None

    def _explore_stage(self, stage_input, reference, measured_ns, folder):
        if self.explicit_plan:
            stage_input["allowed_changed_fields"].append("phases")
            phase_types = "Vector" if self.platform_310p3 else "Vector or Cube"
            stage_input["guidance"] += (
                f" For explicit plans, describe each {phase_types} phase and its groups, "
                "allocations and ordered steps. Preserve case weights and benchmark semantics. "
                "Restricted explicit tiling changes only group cores or tiles_per_core. "
                "Restricted explicit dataflow changes only group slots."
            )
        if self.config.calibrate_from_reports:
            stage_input["case_time_scales"] = reference_scales(
                reference,
                self.model,
                self.identity.identity["soc"],
                measured_ns,
            )
        self._role(
            "explore", folder, "\n\n" + json.dumps(stage_input, ensure_ascii=False)
        )

    def _stage_ranking_options(self, scales, anchors, restrict_scope, measured_plans):
        return {
            "cost_model_name": self.config.cost_model,
            "model_only": self.config.selection_policy == "model_only",
            "scales": scales,
            "ub_capacity_fraction": self.config.ub_capacity_fraction,
            "score_anchors": anchors,
            "profile_ub_bytes": self.ub_budget["profile_ub_bytes"],
            "restrict_stage_changes": restrict_scope,
            "measured_plans": measured_plans,
            "projection": getattr(self, "projection_310p3", None),
        }


def _matches_published_candidate(result, row):
    if result["status"] != "succeeded" or row is None:
        return False
    return not (
        result["source"] != row["snapshot"]
        or result["source_sha256"] != row["sha256"]
        or result["report"] != row["report"]
    )


def _eligible_candidates(passing, result, campaign, row):
    eligible = passing
    if "accepted_candidates" in result:
        state_path = campaign.root / "optimization" / "state.json"
        if file_digest(state_path) != result.get("optimization_state_sha256"):
            raise ValueError("published optimization state hash differs")
        state = _read_json(state_path)
        if "projection_310p3" in result and result["projection_310p3"] != state["inputs"].get("projection_310p3"):
            raise ValueError("published 310P3 projection differs from optimization state")
        calibration = state["baseline"].get("calibration")
        if result.get("baseline_calibration") != calibration or (
            calibration
            and file_digest(Path(calibration["path"])) != calibration["sha256"]
        ):
            raise ValueError("published baseline calibration differs")
        if calibration:
            receipt = _read_json(calibration["path"])
            if file_digest(Path(receipt["report"])) != receipt["report_sha256"]:
                raise ValueError("baseline calibration report changed")
        accepted = [state["baseline"]["submission"]["seq"]] + [
            trial["submission"]["seq"]
            for trial in state["cycles"]
            if trial.get("improved")
        ]
        if result["accepted_candidates"] != accepted or row["seq"] not in accepted:
            raise ValueError("published result differs from accepted candidate lineage")
        eligible = [candidate for candidate in passing if candidate["seq"] in accepted]
    return eligible


def _check_result_artifacts(result, campaign, row):
    if _digest(Path(result["source"])) != result["source_sha256"]:
        raise ValueError("published candidate source hash differs")
    report = Path(result["report"])
    score = validate_success_report(report, campaign.config)
    if (
        file_digest(report) != result["report_sha256"]
        or score != result["official_score"]
        or score != row["score"]
    ):
        raise ValueError("published result differs from the official report")
    if (
        result["selected_contract"]
        and file_digest(Path(result["selected_contract"]))
        != result["selected_contract_sha256"]
    ):
        raise ValueError("published contract hash differs")
    if result.get("realization"):
        realization = result["realization"]
        expected = Path(row["snapshot"]) / "implementation.json"
        if (
            Path(realization["path"]) != expected
            or file_digest(expected) != realization["sha256"]
        ):
            raise ValueError("published implementation realization differs")
    return score


def verify_result(campaign, path):
    result = _read_json(path)
    expected_backend = (
        "standalone" if isinstance(campaign.config, StandaloneConfig) else "cannbench"
    )
    if result.get("evaluation_backend", "cannbench") != expected_backend:
        raise ValueError("published evaluation backend differs from campaign")
    passing = [row for row in campaign.candidates() if row["state"] == "succeeded"]
    row = next((row for row in passing if row["id"] == result["candidate"]), None)
    if not _matches_published_candidate(result, row):
        raise ValueError(
            "published result does not identify a passing campaign candidate"
        )
    eligible = _eligible_candidates(passing, result, campaign, row)
    if row["score"] < max(candidate["score"] for candidate in eligible):
        raise ValueError("published result is not the best passing candidate")
    score = _check_result_artifacts(result, campaign, row)
    if "target_achieved" in result and result["target_achieved"] != _target_confirmed(
        campaign, row
    ):
        raise ValueError(
            "published target status differs from confirmed official reports"
        )
    if "target_score" in result and (
        result["target_score"] != campaign.config.target_score
        or result.get("target_gap") != max(0, campaign.config.target_score - score)
    ):
        raise ValueError(
            "published target or gap differs from campaign and official score"
        )
    if result["stop_reason"] == "target_score" and not _target_confirmed(campaign, row):
        raise ValueError("published target did not have an official confirmation")
    return result
