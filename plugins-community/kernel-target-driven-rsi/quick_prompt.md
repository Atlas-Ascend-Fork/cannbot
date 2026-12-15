```text
Run an end-to-end optimization of <OPS_NAME> on <DEVICE_NAME> using the CannBot
kernel-target-driven-rsi workflow and <HARNESS_NAME>. Execute the commands yourself,
create all missing project files, fix recoverable errors, and stay with the run
through verification. Return the measured results and the report.

1. Prepare the environment

Use the current Linux environment if it has access to <DEVICE_NAME>.
Otherwise use the Ascend host <SSH_ALIAS> or container already configured for this project.
If needed, start a fresh container with device available. If no target is configured, ask me only for the SSH alias
or container name needed to continue.

Create a unique, persistent workspace with mktemp -d "$HOME/<OPS_NAME>.XXXXXXXX".
Resolve all paths yourself under that workspace. Load CANN, check the device,
and verify Git, Python, Node.js, the build tools, and <HARNESS_NAME>.
Install missing tools locally where possible. Use existing authentication and
request sign-in only if required. Keep credentials out of logs and reports.

2. Install the plugin and prepare the operator

Clone https://gitcode.com/cann/cannbot.git from the master branch.
Create a fresh installation project and set
PROJECT to its absolute path. From the CannBot checkout run
node script/bin/cannbot.js install kernel-target-driven-rsi --source "$PWD" --tool claude --target "$PROJECT"

Read README.md and docs/standalone.md under the installed plugin directory
$PROJECT/.cannbot/plugins/kernel-target-driven-rsi. From that directory run
python -m cost_model.initialize --device-only --npu <NUMBER> --chip <NUMBER> --cache "$PROJECT/profile-cache"
Read the exact SoC and profile path from the JSON fields soc and profile.
If automatic detection fails, obtain the exact SoC from the device and retry
with --soc and the installed CANN platform configuration.

Clone https://gitcode.com/cann/ops-transformer.git. Prepare a clean, buildable baseline
for <OPS_NAME> with all its build dependencies. Keep build outputs,
Git metadata, the evaluator, and the workflow run outside the baseline tree.
Build in a working copy from the repository root using
bash build.sh --pkg --soc="<SOC>" --ops="<OPS_NAME>"

3. Measure the baseline and configure the campaign

Create and test a standalone Python adapter implementing build, install, and
evaluate as specified in docs/standalone.md. Ensure each evaluation loads the
newly built <OPS_NAME> implementation. For the FP32 Add example below, check
elementwise addition of two FP32 inputs against a CPU FP32 reference.
For other operators, adapt the inputs, cases and reference to their contract.

Run exactly five cases with N = 1024, 4096, 16384, 65536, 1048576.
Both inputs must have shape [N, 1, 1, 1] and dtype float32. Warm up the NPU,
synchronize measurements, and record the median latency in microseconds for
each case. Use the same timing method for the baseline and every candidate.

Generate campaign.json from config/campaign.standalone.example.json using the
actual adapter path and SHA256, detected SoC, installed CANN version, device ID,
evaluation_backend "standalone", and dsl "ascend-c". Give each case a unique
ID and set baseline_us to its measured latency. Set target_us to 85% of the
scoring baseline, so target_us = 0.85 * (0.7 * baseline_us).
Use target_score = 85, max_candidates = 11, and max_cycles = 10.

4. Run and verify the workflow

Use code_first mode. Generate reference.json with scripts/prepare_reference.py
without --plan. Follow the installed README to link the project agent config
with harness/workflow-orchestrator/scripts/link_agent_config.py and launch
scripts/run_workflow.py with --provider claude, CannBot's orchestrator.py,
workflows/kernel-target-driven-rsi.yaml, and a fresh workflow working directory.
Generate the workflow's --prompt yourself using the resolved absolute paths to
the plugin, campaign, baseline source, reference, device profile, and
config/optimization.json. Set the runner root to crc-campaign inside the
workflow working directory.

Wait for completion. Check optimization-result.json and run
scripts/run_optimization.py --verify with the same campaign and runner root.
Distinguish successful verification from reaching the performance target.

5. Deliver the results

Save skill-verification-report.md in the workspace with three sections:
- Environment, versions, commits, installation and build commands.
- Operator contract, correctness checks, measurement method, budget and targets.
- Candidates and scores by round, official_score, stop_reason, winning source
  snapshot path, verification status, and whether the score target was met.
  Include a table of N, baseline_us, target_us, final_us and latency reduction
  in percent for all five cases.

Return a short summary and the absolute paths to the report, winning source,
and optimization-result.json. If blocked, preserve the workspace, report the
failed step and actual measurements, and explain what is needed to resume.
```
