#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Run a baseline and one bounded search from a single, auditable command."""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


def _provisional_candidates(search_state):
    values = set()
    for branch in search_state.get("branches", []):
        if not (
            branch.get("candidate")
            and branch.get("decision", "").startswith("provisional")
        ):
            continue
        values.add(branch["candidate"])
    return values


def _console_logger(stream):
    logger = logging.Logger(__name__, level=logging.INFO)
    logger.addHandler(logging.StreamHandler(stream))
    return logger


@dataclass(frozen=True)
class SearchBudget:
    cycles: int
    candidates: int
    target: float
    foundation_trials: int
    ideas_per_round: int
    minimum_cycles: int


def _validate_profile_cases(template, campaign_config, parser):
    simulator_cases = template.get("simulator_cases", [])
    if template.get("simulator_required", True) and not simulator_cases:
        parser.error("search requires pinned simulator_cases before design roles")
    if not isinstance(simulator_cases, list) or any(
        case not in campaign_config["case_ids"] for case in simulator_cases
    ):
        parser.error("simulator_cases must be open campaign case IDs")
    profile_cases = template.get("device_profile_cases", [])
    if not isinstance(profile_cases, list) or any(
        case not in campaign_config["case_ids"] for case in profile_cases
    ):
        parser.error("device_profile_cases must be open campaign case IDs")


def _effective_search_limits(campaign_config, runtime, foundation_trials):
    effective_cycles = (
        max(
            campaign_config["max_cycles"],
            2 + 6 * (runtime.max_full_cycles + foundation_trials),
        )
        if runtime
        else campaign_config["max_cycles"]
    )
    effective_candidates = (
        max(
            campaign_config.get("max_candidates", 1),
            1 + runtime.max_full_cycles + foundation_trials,
        )
        if runtime
        else campaign_config.get("max_candidates", 1)
    )
    effective_target = (
        runtime.target_score if runtime else campaign_config["target_score"]
    )
    return effective_cycles, effective_candidates, effective_target


def _search_budget(template, defaults, campaign_config, runtime, parser):
    foundation_trials = template.get("foundation_trials", defaults["foundation_trials"])
    if type(foundation_trials) is not int or foundation_trials < 0:
        parser.error("foundation_trials must be a nonnegative integer")
    if foundation_trials and (
        not template.get("foundation_enabled") or not template.get("proposal_axes")
    ):
        parser.error("foundation_trials requires foundation_enabled and proposal_axes")
    effective_cycles, effective_candidates, effective_target = _effective_search_limits(
        campaign_config, runtime, foundation_trials
    )
    _validate_profile_cases(template, campaign_config, parser)
    repeats = template.get(
        "max_near_tie_repeats_per_candidate",
        defaults["max_near_tie_repeats_per_candidate"],
    )
    if repeats != 2:
        parser.error("one-command search requires two paired repeats for near ties")
    ideas_per_round = template.get(
        "proposals_per_round", defaults["proposals_per_round"]
    )
    if type(ideas_per_round) is not int or not 1 <= ideas_per_round <= 3:
        parser.error("proposals_per_round must be an integer from one to three")
    if ideas_per_round > 1 and template.get("parent_policy", "baseline") != "best":
        parser.error("multiple ideas require parent_policy=best")
    minimum_cycles = (
        1 + ideas_per_round * (1 + 2 * repeats) + foundation_trials * (2 + 2 * repeats)
    )
    if effective_cycles < minimum_cycles:
        parser.error(
            f"{ideas_per_round} ideas with paired repeats need at least "
            f"{minimum_cycles} cycles; configured {effective_cycles}"
        )
    minimum_candidates = 1 + ideas_per_round + foundation_trials
    if (
        "max_candidates" in campaign_config
        and effective_candidates < minimum_candidates
    ):
        parser.error(
            f"search needs {minimum_candidates} candidate slots including baseline and foundation"
        )
    return SearchBudget(
        effective_cycles,
        effective_candidates,
        effective_target,
        foundation_trials,
        ideas_per_round,
        minimum_cycles,
    )


class CampaignLaunch:
    def __init__(self, args, harness, backend, resource_option, progress):
        self.args = args
        self.harness = harness
        self.backend = backend
        self.resource_option = resource_option
        self.progress = progress
        self.root = args.root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest = self.root / "launch_manifest.json"
        self.stages = []
        self.launch_inputs = {}

    def pin_inputs(self, template, campaign_config, runtime, parser):
        launch_inputs = {
            "campaign": campaign_config,
            "search_template": template,
            "runtime": runtime.__dict__ if runtime else None,
            "agent_settings": str(self.args.agent_settings.resolve())
            if self.args.agent_settings
            else None,
        }
        if self.backend.provider != "codex" or self.backend.model:
            launch_inputs["agent_backend"] = asdict(self.backend)
        saved = json.loads(self.manifest.read_text()) if self.manifest.exists() else {}
        if saved.get("launch_inputs", launch_inputs) != launch_inputs:
            parser.error(
                "launch inputs differ from the pinned campaign root; use a fresh root"
            )
        self.stages = saved.get("stages", [])
        self.launch_inputs = launch_inputs

    def run_stage(self, name, extra=(), *, stage_root=None, stage_config=None):
        stage_root = stage_root or self.root
        stage_config = stage_config or self.args.config.resolve()
        command = [
            sys.executable,
            "-m",
            "campaign_foundation.cli",
            name,
            "--config",
            str(stage_config),
            "--root",
            str(stage_root),
            *self.resource_option,
            "--agent-provider",
            self.backend.provider,
            "--agent-executable",
            self.backend.executable,
            *(["--agent-model", self.backend.model] if self.backend.model else []),
            *extra,
        ]
        log = self.root / f"{len(self.stages) + 1:02d}-{name}.log"
        stage = {
            "name": name,
            "root": str(stage_root),
            "command": command,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "log": str(log),
        }
        self.stages.append(stage)
        self._save_manifest()
        with log.open("w") as stream:
            result = subprocess.run(
                command,
                cwd=self.harness,
                env={**os.environ, "PYTHONPATH": str(self.harness / "src")},
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
        stage["exit_code"] = result.returncode
        stage["finished_at"] = datetime.now(timezone.utc).isoformat()
        self._save_manifest()
        self.progress.info(f"{name}: exit {result.returncode}; {log}")
        return result.returncode

    def submit_baseline(self, runtime):
        args = self.args
        from campaign_foundation.config import CampaignConfig
        from campaign_foundation.state import Campaign

        config = CampaignConfig.load(args.config)
        campaign = Campaign(
            self.root,
            runtime.apply(config) if runtime else config,
            args.agent_settings,
            runtime_config=runtime,
        )
        if not campaign.candidates():
            candidate = campaign.submit(args.baseline_source.resolve())
            self.stages.append(
                {
                    "name": "submit_baseline_source",
                    "candidate": candidate,
                    "source": str(args.baseline_source.resolve()),
                }
            )
            self._save_manifest()

    def _save_manifest(self):
        self.manifest.write_text(
            json.dumps(
                {"launch_inputs": self.launch_inputs, "stages": self.stages}, indent=2
            )
            + "\n"
        )


def _prepare_search(
    root, baseline, template, campaign_config, runtime, defaults, budget
):
    search = template.copy()
    search.update(
        {
            "baseline_source": baseline["snapshot"],
            "baseline_sha256": baseline["sha256"],
            "source_campaign": campaign_config["campaign_id"],
        }
    )
    if runtime:
        search.update(
            {
                "target_ideas": runtime.max_full_cycles,
                "max_codex_tokens": defaults["runtime_max_codex_tokens"],
                "max_role_calls": 0,
                "max_elapsed_s": 0,
                "parent_policy": "best",
            }
        )
    search_root = root.with_name(root.name + "-search")
    search_root.mkdir(exist_ok=True)
    baseline_settings = root / "agent_settings.json"
    search_settings = search_root / "agent_settings.json"
    if runtime and baseline_settings.is_file() and not search_settings.exists():
        shutil.copyfile(baseline_settings, search_settings)
    search_campaign = campaign_config.copy()
    search_campaign["campaign_id"] = search_root.name
    search_campaign["max_cycles"] = budget.cycles
    search_campaign["max_candidates"] = budget.candidates
    search_campaign["target_score"] = budget.target
    search_campaign_path = search_root / "campaign.json"
    search_campaign_path.write_text(json.dumps(search_campaign, indent=2) + "\n")
    search_path = search_root / "search_config.json"
    search_path.write_text(json.dumps(search, indent=2) + "\n")
    return search_root, search_campaign_path, search_path


def _scored_search_candidates(search_status, search_state):
    scored = [
        candidate
        for candidate in search_status.get("candidates", [])
        if candidate.get("score") is not None and candidate["state"] == "succeeded"
    ]
    provisional = _provisional_candidates(search_state)
    return scored, provisional


def _write_summary(root, search_root, budget, runtime, result, write_json_line):
    search_status_path = search_root / "status.json"
    search_state_path = search_root / "search" / "state.json"
    if search_status_path.exists():
        search_status = json.loads(search_status_path.read_text())
        search_state = (
            json.loads(search_state_path.read_text())
            if search_state_path.exists()
            else {}
        )
        scored, provisional = _scored_search_candidates(search_status, search_state)
        summary = {
            "target_met": search_status.get("complete", False),
            "target_score": budget.target,
            "requested_ideas_per_round": budget.ideas_per_round,
            "minimum_cycles_for_requested_ideas": budget.minimum_cycles,
            "configured_cycles": budget.cycles,
            "requested_distinct_ideas": runtime.max_full_cycles if runtime else None,
            "distinct_ideas_generated": search_state.get("ideas_generated", 0),
            "foundation_trial_budget": budget.foundation_trials,
            "foundation_trials_attempted": sum(
                round_.get("scope") == "foundation"
                for round_ in search_state.get("proposal_rounds", [])
            ),
            "foundation_candidates_submitted": sum(
                branch.get("scope") == "foundation"
                for branch in search_state.get("branches", [])
            ),
            "best_candidate": search_state.get("best_candidate"),
            "distinct_candidates_submitted": len(search_state.get("branches", [])),
            "best_score": max(
                (candidate["score"] for candidate in scored), default=None
            ),
            "best_nonprovisional_score": max(
                (
                    candidate["score"]
                    for candidate in scored
                    if candidate["id"] not in provisional
                ),
                default=None,
            ),
            "provisional_candidates": sorted(provisional),
            "search_status": search_state.get("status"),
            "search_root": str(search_root),
            "exit_code": result,
        }
        (root / "launch_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        write_json_line(summary, sys.stdout)
        sys.stdout.flush()


def _parse_launch_arguments(add_agent_arguments, agent_backend):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--search-template", type=Path, required=True)
    resources = parser.add_mutually_exclusive_group(required=True)
    resources.add_argument("--agent-settings", type=Path)
    resources.add_argument("--runtime-config", type=Path)
    parser.add_argument(
        "--baseline-source",
        type=Path,
        help="submit existing source as the baseline, then evaluate it",
    )
    add_agent_arguments(parser)
    args = parser.parse_args()
    backend = agent_backend(parser, args)
    resource_option = (
        ["--runtime-config", str(args.runtime_config.resolve())]
        if args.runtime_config
        else ["--agent-settings", str(args.agent_settings.resolve())]
    )
    return parser, args, backend, resource_option


def main() -> int:
    harness = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(harness / "src"))
    from campaign_foundation.agent_runner import add_agent_arguments, agent_backend
    from campaign_foundation.cli_output import write_json_line

    progress = _console_logger(sys.stdout)
    errors = _console_logger(sys.stderr)

    parser, args, backend, resource_option = _parse_launch_arguments(
        add_agent_arguments, agent_backend
    )
    template = json.loads(args.search_template.read_text())
    campaign_config = json.loads(args.config.read_text())
    runtime = None
    if args.runtime_config:
        from campaign_foundation.runtime_config import RuntimeConfig

        runtime = RuntimeConfig.load(args.runtime_config)
    defaults_path = (
        Path(__file__).resolve().parents[2] / "config" / "search-defaults.json"
    )
    defaults = json.loads(defaults_path.read_text(encoding="utf-8"))
    budget = _search_budget(template, defaults, campaign_config, runtime, parser)
    launch = CampaignLaunch(args, harness, backend, resource_option, progress)
    launch.pin_inputs(template, campaign_config, runtime, parser)
    root = launch.root
    if args.baseline_source:
        launch.submit_baseline(runtime)

    if launch.run_stage("baseline"):
        return 1

    status = json.loads((root / "status.json").read_text())
    candidates = status.get("candidates", [])
    successful = [
        candidate for candidate in candidates if candidate["state"] == "succeeded"
    ]
    if not successful:
        errors.error("baseline did not produce a successful candidate")
        return 1
    baseline = successful[-1]
    search_root, search_campaign_path, search_path = _prepare_search(
        root, baseline, template, campaign_config, runtime, defaults, budget
    )
    if status.get("complete") and not runtime:
        progress.info("baseline met the target; search not needed")
        return 0
    result = launch.run_stage(
        "search",
        ("--search-config", str(search_path)),
        stage_root=search_root,
        stage_config=search_campaign_path,
    )
    _write_summary(root, search_root, budget, runtime, result, write_json_line)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
