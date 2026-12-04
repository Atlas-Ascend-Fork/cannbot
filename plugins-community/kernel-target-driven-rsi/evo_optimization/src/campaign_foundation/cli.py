# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Campaign entry point."""

import argparse
import sys
from pathlib import Path

from campaign_foundation.agent_runner import add_agent_arguments, agent_backend
from campaign_foundation.cli_output import write_json_line
from campaign_foundation.config import (
    CampaignConfig,
    StandaloneConfig,
    load_optimization_campaign,
)
from campaign_foundation.execution import (
    BaselineGenerator,
    CannBenchSteps,
    CodexAdapter,
)
from campaign_foundation.research import ResearchConfig
from campaign_foundation.research import collect as collect_research
from campaign_foundation.runtime_config import RuntimeConfig
from campaign_foundation.search import CodexSearchAgent, EvolutionSearch, SearchConfig
from campaign_foundation.simulator import SimulatorPlan
from campaign_foundation.simulator import collect as collect_simulator
from campaign_foundation.state import Campaign


def _can_retry_baseline_build(candidates, campaign):
    if not (len(candidates) == 1 and candidates[0]["state"] == "failed"):
        return False
    if not (candidates[0]["error"] and candidates[0]["error"].startswith("build ")):
        return False
    if not (
        campaign.config.max_candidates > 1
        and campaign.config.max_cycles > candidates[0]["cycles"]
    ):
        return False
    return bool((campaign.root / "generation" / "baseline").is_dir())


class CampaignCommands:
    def __init__(self, parser, args, campaign, backend, runtime):
        self.parser = parser
        self.args = args
        self.campaign = campaign
        self.backend = backend
        self.runtime = runtime

    def emit(self, value, *, indent=None):
        self.campaign.write_status()
        write_json_line(value, sys.stdout, indent=indent)

    def plan_initial_operator(self):
        from campaign_foundation.initial_plan import plan_initial_operator

        workspace = self.args.root / "generation" / "baseline"
        workspace.mkdir(parents=True, exist_ok=True)
        plan, plan_sha256 = plan_initial_operator(self.campaign, workspace)
        self.emit(
            {
                "plan_path": str(workspace / "initial_operator_plan.json"),
                "plan_sha256": plan_sha256,
                "chosen_plan": plan["chosen_plan"],
                "predictions_count": len(plan["predictions"]),
                "rejected_count": len(plan["rejected_plans"]),
            },
            indent=2,
        )
        return 0

    def prepare_settings(self):
        if self.runtime is None:
            self.parser.error("prepare-settings requires --runtime-config")
        settings = self.campaign.ensure_agent_settings(self.backend.executable)
        self.emit(
            {
                "agent_settings": str(settings.source),
                "ideas_directory": settings.data["ideas_directory"],
            }
        )
        return 0

    def recover_process(self):
        self.emit(
            {
                "recovered": self.campaign.recover_process(
                    confirm_external_children_stopped=self.args.confirm_stopped
                )
            }
        )
        return 0

    def status(self):
        self.emit(
            {
                "complete": self.campaign.is_complete(),
                "active_process": self.campaign.active_process(),
                "candidates": self.campaign.candidates(),
            },
            indent=2,
        )
        return 0

    def retry(self):
        if not self.args.candidate_id:
            self.parser.error("retry requires --candidate-id")
        self.campaign.retry(self.args.candidate_id)
        self.emit({"queued": self.args.candidate_id})
        return 0

    def research(self):
        if not self.args.research_config or not self.args.candidate_id:
            self.parser.error("research requires --research-config and --candidate-id")
        path = collect_research(
            self.campaign,
            self.args.candidate_id,
            ResearchConfig.load(self.args.research_config),
        )
        self.emit({"research_report": str(path)})
        return 0

    def simulator(self):
        if not self.args.candidate_id or not self.args.simulator_cases:
            self.parser.error("simulator requires --candidate-id and --simulator-cases")
        plan = SimulatorPlan(
            tuple(item.strip() for item in self.args.simulator_cases.split(",")),
            self.args.simulator_max_kernel_s,
            self.args.simulator_timeout_s,
            self.args.simulator_max_proxy_elements,
        )
        path = collect_simulator(self.campaign, self.args.candidate_id, plan)
        self.emit({"simulator_manifest": str(path)})
        return 0

    def restore_install(self):
        if not self.args.candidate_id:
            self.parser.error("restore-install requires --candidate-id")
        from campaign_foundation.standalone_steps import StandaloneSteps

        steps = (
            StandaloneSteps
            if isinstance(self.campaign.config, StandaloneConfig)
            else CannBenchSteps
        )
        restored = self.campaign.restore_install(
            self.args.candidate_id, steps(self.campaign, self.args.candidate_id)
        )
        self.emit({"restored": restored, "candidate": self.args.candidate_id})
        return 0

    def repair_handoff_artifact(self):
        if not self.args.search_config:
            self.parser.error("repair-handoff-artifact requires --search-config")
        search = EvolutionSearch(
            self.campaign,
            SearchConfig.load(self.args.search_config),
            CodexSearchAgent(self.campaign, self.backend.executable),
        )
        self.emit({"repaired_source_sha256": search.repair_handoff_artifact()})
        return 0

    def paired_compare(self):
        if (
            not self.args.search_config
            or not self.args.candidate_id
            or not self.args.reason
        ):
            self.parser.error(
                "paired-compare requires --search-config, --candidate-id and --reason"
            )
        search = EvolutionSearch(
            self.campaign,
            SearchConfig.load(self.args.search_config),
            CodexSearchAgent(self.campaign, self.backend.executable),
        )
        self.emit(
            {
                "comparisons": search.paired_compare(
                    self.args.candidate_id, self.args.reason
                )
            },
            indent=2,
        )
        return 0

    def search(self):
        if not self.args.search_config:
            self.parser.error("search requires --search-config")
        self.campaign.ensure_agent_settings(self.backend.executable)
        search_settings = SearchConfig.load(self.args.search_config)
        if self.runtime:
            search_settings = self.runtime.apply_search(search_settings)
        result = EvolutionSearch(
            self.campaign,
            search_settings,
            CodexSearchAgent(self.campaign, self.backend.executable),
            amend_token_budget_reason=self.args.amend_token_budget_reason,
        ).run()
        self.emit(
            {
                "status": result["status"],
                "complete": self.campaign.is_complete(),
                "candidates": self.campaign.candidates(),
            },
            indent=2,
        )
        if (
            search_settings.target_ideas
            and result.get("ideas_generated", 0) < search_settings.target_ideas
        ):
            return 1
        return 0

    def baseline(self):
        self.campaign.ensure_agent_settings(self.backend.executable)
        self.campaign.config.verify_sources()
        generator = BaselineGenerator(
            self.campaign, CodexAdapter(self.campaign, self.backend.executable)
        )
        if not self.campaign.candidates():
            generator.generate()
        queued = next(
            (c for c in self.campaign.candidates() if c["state"] == "queued"), None
        )
        if queued:
            self.campaign.run_next(
                CannBenchSteps(
                    self.campaign,
                    queued["id"],
                    codex_executable=self.backend.executable,
                )
            )
        candidates = self.campaign.candidates()
        if _can_retry_baseline_build(candidates, self.campaign):
            repaired = generator.repair_build_failure(candidates[0])
            self.campaign.run_next(
                CannBenchSteps(
                    self.campaign, repaired, codex_executable=self.backend.executable
                )
            )
        self._confirm_pending_baseline()
        self.emit(
            {
                "complete": self.campaign.is_complete(),
                "candidates": self.campaign.candidates(),
            },
            indent=2,
        )
        if (
            not any(c["state"] == "succeeded" for c in self.campaign.candidates())
            and not self.campaign.is_complete()
        ):
            return 1
        return 0

    def _confirm_pending_baseline(self):
        pending = next(
            (
                c
                for c in self.campaign.candidates()
                if c["state"] == "pending_confirmation"
            ),
            None,
        )
        if pending:
            self.campaign.run_next(
                CannBenchSteps(
                    self.campaign,
                    pending["id"],
                    codex_executable=self.backend.executable,
                ),
                confirmation_for=pending["id"],
            )


COMMANDS = {
    "prepare-settings": CampaignCommands.prepare_settings,
    "baseline": CampaignCommands.baseline,
    "search": CampaignCommands.search,
    "status": CampaignCommands.status,
    "retry": CampaignCommands.retry,
    "recover-process": CampaignCommands.recover_process,
    "restore-install": CampaignCommands.restore_install,
    "repair-handoff-artifact": CampaignCommands.repair_handoff_artifact,
    "paired-compare": CampaignCommands.paired_compare,
    "research": CampaignCommands.research,
    "simulator": CampaignCommands.simulator,
    "plan-initial-operator": CampaignCommands.plan_initial_operator,
}


def _argument_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=tuple(COMMANDS),
    )
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument(
        "--agent-settings",
        type=Path,
        help="agent target, skill and reference JSON; pinned to --root on first use",
    )
    parser.add_argument(
        "--runtime-config",
        type=Path,
        help="distinct idea count, target score and absolute skill/reference directories",
    )
    add_agent_arguments(parser)
    parser.add_argument("--search-config", type=Path)
    parser.add_argument("--research-config", type=Path)
    parser.add_argument(
        "--simulator-cases",
        help="comma-separated complete CANN Bench case IDs from the active campaign",
    )
    parser.add_argument("--simulator-max-kernel-s", type=float, default=6.0)
    parser.add_argument("--simulator-timeout-s", type=int, default=1200)
    parser.add_argument(
        "--simulator-max-proxy-elements",
        type=int,
        default=0,
        help="cap diagnostic tensor elements; 0 uses the full case shape",
    )
    parser.add_argument(
        "--amend-token-budget-reason",
        help="audit a monotonic search token-cap increase; all other search settings stay pinned",
    )
    parser.add_argument("--candidate-id")
    parser.add_argument("--reason", help="audit reason for a forced paired comparison")
    parser.add_argument(
        "--confirm-stopped",
        action="store_true",
        help="I inspected the host and confirmed no escaped installer/evaluator children remain",
    )
    return parser


def run():
    parser = _argument_parser()
    args = parser.parse_args()
    pinned_runtime = args.root / "runtime_config.json"
    runtime_path = args.runtime_config or (
        pinned_runtime if pinned_runtime.is_file() else None
    )
    runtime = RuntimeConfig.load(runtime_path) if runtime_path else None
    shared_actions = {"recover-process", "status", "retry", "restore-install"}
    cfg = (
        load_optimization_campaign(args.config)
        if args.action in shared_actions
        else CampaignConfig.load(args.config)
    )
    if isinstance(cfg, StandaloneConfig) and runtime:
        parser.error("standalone campaigns use the staged runner configuration")
    backend = agent_backend(parser, args)
    campaign = Campaign(
        args.root,
        runtime.apply(cfg) if runtime else cfg,
        args.agent_settings,
        runtime_config=runtime,
        agent_backend=backend,
    )
    commands = CampaignCommands(parser, args, campaign, backend, runtime)
    return COMMANDS[args.action](commands)


def main():
    status = run()
    if status:
        raise SystemExit(status)


if __name__ == "__main__":
    main()
