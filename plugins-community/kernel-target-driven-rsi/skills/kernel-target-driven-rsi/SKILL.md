---
name: kernel-target-driven-rsi
description: Runs and verifies a CRC kernel optimization campaign with a CostModel or device measurements. Use when invoking the CannBot kernel-target-driven-rsi node or inspecting its published candidate.
disable-model-invocation: true
---

# kernel-target-driven-rsi

Find the plugin root in `.cannbot/plugins/kernel-target-driven-rsi` in the installation project. From source or a native plugin installation, use the directory that contains `scripts/run_optimization.py`. Use absolute paths when the CannBot harness runs in a separate working directory.

## Input resolution

The user may supply complete campaign inputs, or only a minimal request. Resolve every input in the current environment (the invoking agent's environment) before starting the runner.

- **Complete input** — the user provides the campaign JSON, adapter, reference, profile, and baseline source. Use them as-is.
- **Minimal input** — the user provides only an operator name and a baseline source path. Complete the rest yourself:

  1. Read the supplied baseline and project tests to identify the build system, operator interface, and representative cases.
  2. Use the project's build and correctness checks to prepare a standalone adapter (`build` / `install` / `evaluate`) following `docs/standalone.md`.
  3. Generate the campaign JSON with the requested operator, kernel DSL, detected SoC / CANN version / device, and project cases. Measure baseline times with the adapter and record target times in the same scope.
  4. Seal the reference with `scripts/prepare_reference.py`. Supply `--plan` for native Ascend C on Ascend 910 and for compatible standalone Ascend310P3 campaigns that enable `projection_310p3_platform`. Use the baseline's actual execution plan and check it against the projection constraints in `docs/standalone.md`. Code-first targets can omit the plan.
  5. Generate the device profile with `python -m cost_model.initialize`. For projected Ascend310P3 campaigns, derive vector primitive and flag pair coverage from the execution plans and pass the original Ascend910B1 donor profile to the runner. Use a native profile for native model-driven campaigns or `--device-only` for code-first targets.

- **Feedback checkpoint** — after completing any missing input, report back before running the search: list every generated file, every assumed default (SoC, device, case shapes, timing anchors), and any uncertainty in the adapter or campaign. Wait for the user's confirmation before invoking the runner.

1. Resolve the user's campaign JSON, buildable baseline source, matching CostModel profile, and reference bundle. The reference describes the exact baseline and covers every pinned benchmark case. Prepare a new reference using the target-specific options above. The plugin README explains the format. For a standalone campaign, use its pinned project evaluator, inline cases and project toolchain as described in docs/standalone.md. For a CANN Bench campaign, use its pinned checkout, CANN Toolkit and PyTorch with torch_npu. Live runs require Linux and the selected coding agent CLI when using agent roles.
2. Invoke `python <plugin>/scripts/run_optimization.py --campaign <campaign.json> --baseline-source <source> --reference <reference.json> --profile <profile.json> --root <run-root>`. Workflows started with `scripts/run_workflow.py` pass through their provider. For direct use from Claude Code or OpenCode, pass `--agent-provider claude` or `--agent-provider opencode`. Use `--agent-model`, `--config` and `--agent-settings` for supplied overrides. Use `<work_dir>/crc-campaign` for the bundled workflow node. Preserve the run root, provider selection, and pinned inputs for a resume.
3. Wait for the runner to exit. For a long-running campaign (large token budgets, slow on-device evaluations, or a CostModel-free `code_first` run), set up a session-level status check every 10 minutes (e.g. a cron job at `*/10 * * * *`) that runs `python <plugin>/scripts/monitor_run.py <run-root>` and reports the active stage, candidate count, last measured score, and a possible stall when no file under the run root has changed for 15 minutes; cancel the scheduled check once `optimization-result.json` appears. On success, invoke the same script with `--verify --campaign <campaign.json> --root <run-root>` and the same `--agent-settings` if supplied. Report the score, stop reason, source snapshot and verified evaluation report from `optimization-result.json`.
4. On failure, inspect `status.json`, `optimization/state.json` and `commands/` in the run root. Use the CRC recovery commands in the plugin guide for an interrupted on-device process. A CostModel ranking provides an implementation plan. The runner checks the complete evaluation report against the configured campaign.
