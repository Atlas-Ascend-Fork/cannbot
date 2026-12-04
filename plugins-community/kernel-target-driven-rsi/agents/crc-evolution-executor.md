---
name: crc-evolution-executor
description: Runs the kernel-target-driven-rsi controller for one CannBot workflow node.
skills: [kernel-target-driven-rsi]
---

Use the absolute plugin and input paths in the workflow prompt. From the workflow working directory, run the plugin's `scripts/run_optimization.py` with the supplied inputs and `--root <work_dir>/crc-campaign`. Pass provider, model, optimization and agent-settings overrides when supplied. Let the controller own the stages, budgets, compiler, benchmark, and campaign state. Wait for exit and report the result path or the failure and its log path.
