# Running kernel-target-driven-rsi

`kernel-target-driven-rsi` tunes an existing Ascend C operator toward a performance target. Give it a buildable kernel, representative cases, and a way to check correctness and measure latency. It measures the starting kernel, explores changes, and publishes the source and evaluation report for the best implementation it accepted. The starting kernel can remain the winner.

For example, for an FP32 vector Add, the plugin can explore changing how many elements each core handles or how input transfers overlap computation. Its CostModel estimates which plans are worth building. A coding agent implements the selected plan, then the evaluator builds it, checks the output, and times it on the device. With the bundled settings, an apparent improvement triggers repeat measurements of both versions before the plugin accepts the change.

| What the plugin can change | Example |
| --- | --- |
| Math | Try an equivalent sequence of operations that uses fewer intermediate results while meeting the operator’s numerical requirements. |
| Data movement | Try another buffering schedule so the kernel can load the next tile while computing the current one. |
| Tiling and core allocation | Change tile size or how work is divided among cores to use local memory more effectively. |

**Already have the plugin and campaign inputs?** Go straight to [Launch from your coding agent](#4-launch-from-your-coding-agent). Choose the CannBot workflow for a separate executor and verifier, or the standalone launch to have your current agent run and verify the optimizer directly. Either launch works with a CANN Bench campaign or a standalone project evaluator.

## 1. Install into a working project

The commands below use Bash. Start in the CannBot checkout containing `plugins-community/kernel-target-driven-rsi`. Use a Linux Ascend host with the CANN environment loaded, Node.js 20+, Python 3.10+, and a configured, authenticated coding CLI. The example uses Codex. Set `provider` to `claude` or `opencode` to use either of those CLIs.

```bash
repo="$(pwd -P)"
project="$HOME/kernel-rsi-add"
provider=codex
mkdir -p "$project"
node "$repo/script/bin/cannbot.js" install kernel-target-driven-rsi \
  --source "$repo" --tool "$provider" --target "$project"
cd "$project"
plugin="$project/.cannbot/plugins/kernel-target-driven-rsi"
python3 "$plugin/scripts/run_optimization.py" --help
```

Keep the same shell for the remaining steps. Use a fresh project directory for this walkthrough. The example starts from source in CannBot’s `vendor/cannbot-skills` submodule. If that directory is empty, run `git -C "$repo" submodule update --init vendor/cannbot-skills`.

## 2. Prepare a standalone Add campaign

The bundled example adds two vectors of 32,768 FP32 elements on an Ascend 910B4. Its evaluator checks the result against CPU addition and times a warmed invocation using NPU events. This example needs CMake, the Ascend C compiler, Python development headers, PyTorch, and the matching `torch_npu`. To generate the device profile in step 3, the environment also needs MindStudio Kernel Performance Predictor (`mindstudio-kpp`).

```bash
inputs="$project/inputs"
source_dir="$inputs/add_custom"
campaign="$inputs/campaign.json"
plan="$inputs/plan.json"
reference="$inputs/reference.json"
config="$inputs/optimization.json"
mkdir -p "$inputs"
cp -R "$repo/vendor/cannbot-skills/ops/ascendc-direct-invoke-template/references/add_custom" "$source_dir"
cp "$plugin/examples/evaluate_add.py" "$inputs/"
cp "$plugin/examples/standalone_add_plan.json" "$plan"
cp "$plugin/config/campaign.standalone.example.json" "$campaign"
cp "$plugin/config/optimization.json" "$config"
python3 - "$campaign" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
settings = json.loads(path.read_text())
adapter = path.parent / settings["adapter"]
settings["adapter_sha256"] = hashlib.sha256(adapter.read_bytes()).hexdigest()
path.write_text(json.dumps(settings, indent=2) + "\n")
PY
```

Before launching, review these values in your copies.

| File | What to set |
| --- | --- |
| `campaign.json` | Set `soc`, `cann_version`, and `device` for the host. For each case, set `baseline_us` to a representative baseline latency and `target_us` to the faster latency you want, using the evaluator’s timing scope. The template’s 100 µs and 10 µs are illustrative. `target_score` is the overall score goal. |
| `optimization.json` | Set `max_cycles` for the search and `max_codex_tokens` for the agent budget across providers. The bundled values are 10 search cycles and 10 million tokens. Three cycles allow one turn each for math, dataflow, and tiling in the default rotation. |
| `plan.json` | The supplied plan describes this Add case with eight cores and 4,096 elements per core. If you change the input shapes or baseline implementation, update the plan to describe what the kernel actually executes. |

The campaign has a separate `max_candidates` limit for source submissions and a `max_cycles` limit for evaluations. Leave room for the baseline, trial builds, repeat comparisons, and target confirmation.

## 3. Seal the reference and prepare the profile

The reference binds the plan to the baseline source and campaign cases. The profile supplies timing estimates for operations on the target SoC. Keep the profile in the directory the initializer creates, alongside its measurements.

```bash
python3 "$plugin/scripts/prepare_reference.py" --campaign "$campaign" \
  --baseline-source "$source_dir" --plan "$plan" --output "$reference"
soc="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["soc"])' "$campaign")"
(
  cd "$plugin" &&
  python3 -m cost_model.initialize --soc "$soc" --cache "$inputs/profile-cache" \
    --plan "$plan" --mskpp-sync
) > "$inputs/profile-info.json"
python3 -m json.tool "$inputs/profile-info.json"
profile="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["profile"])' "$inputs/profile-info.json")"
```

The initializer checks the installed msKPP API and validates each scenario's CSV and trace output. It accepts compatible releases and keeps separate caches for each version and build. Check `covered`, `total`, and `coverage_gaps` in the printed summary. Resolve missing timings for the baseline before starting the search. If you already have a compatible profile covering the plan, you can skip initialization and set `profile` to the absolute path of its existing `profile.json`.

## 4. Launch from your coding agent

After preparing the inputs, open the coding agent **in the project where you installed the plugin**. From the setup shell, run the following. The first command prints the checkout path you’ll need for the CannBot prompt. The last command opens the CLI you selected in step 1 (`codex`, `claude`, or `opencode`).

```bash
printf 'CannBot checkout: %s\n' "$repo"
cd "$project"
"$provider"
```

If your agent is already open in that project, paste one of the prompts below. Both use the Add example’s project-relative paths and read the actual device profile path from `inputs/profile-info.json`. For another campaign, substitute your own paths. If you brought an existing profile, give the agent its absolute `profile.json` path directly.

### A. Ask the agent to launch the CannBot workflow

Choose this route for a recorded workflow verdict. Your agent starts the scheduler. CannBot dispatches `crc-evolution-executor` to run the optimization and `crc-evolution-verifier` to check the published source and evaluation report. Replace `<absolute CannBot checkout>` with the path printed above, then paste this into the agent:

```text
Launch the kernel-target-driven-rsi CannBot workflow for the Add campaign in this project.
The CannBot checkout is <absolute CannBot checkout>. Use the provider of this CLI session.

Use inputs/campaign.json, baseline source inputs/add_custom, inputs/reference.json,
and inputs/optimization.json. Read the device profile path from the "profile" field
in inputs/profile-info.json. Resolve these paths and the installed plugin directory
to absolute paths before handing them to the executor.

Link this project's agent configuration into workflows/add-01 with the checkout's
harness/workflow-orchestrator/scripts/link_agent_config.py. Then launch the installed
plugin's scripts/run_workflow.py with that checkout's orchestrator.py, the installed
workflows/kernel-target-driven-rsi.yaml, and workflows/add-01 as the work directory.
Include the resolved plugin and input paths in the workflow prompt.

Wait for the verifier's verdict. Report the verdict and, on success, the measured score,
target status, winning source path, and evaluation report path. If it fails, give me
the failed phase and its log path.
```

The corresponding shell commands are shown below for reference. The workflow writes its result to `workflows/add-01/crc-campaign/optimization-result.json` under the project and its node verdict under `workflows/add-01/.workflow/verdicts/`.

```bash
harness="$repo/harness/workflow-orchestrator/scripts"
work="$project/workflows/add-01"
python3 "$harness/link_agent_config.py" --start-dir "$project" --work-dir "$work"
python3 "$plugin/scripts/run_workflow.py" --orchestrator "$harness/orchestrator.py" \
  --yaml "$plugin/workflows/kernel-target-driven-rsi.yaml" \
  --work-dir "$work" --provider "$provider" \
  --prompt "Optimize the standalone Add kernel. Use plugin '$plugin', campaign '$campaign', baseline source '$source_dir', reference '$reference', device profile '$profile', and optimization config '$config'."
run="$work/crc-campaign"
```

### B. Ask the agent to run the optimizer standalone

Choose this route when you want to work in a single agent session. The installed optimizer uses the selected coding CLI for its internal roles. Your current agent runs the optimizer, waits for it, then invokes its verification command. Paste this into the agent:

```text
Run kernel-target-driven-rsi directly for the Add campaign in this project.
Read the installed plugin guide in .cannbot/plugins/kernel-target-driven-rsi.
Use inputs/campaign.json, baseline source inputs/add_custom, inputs/reference.json,
and inputs/optimization.json. Read the device profile path from the "profile" field
in inputs/profile-info.json.

Execute the plugin's scripts/run_optimization.py with those inputs, --agent-provider
set to the provider of this CLI session, and --root set to runs/add-01. Wait for it
to finish. On success, run the same script with --verify, the same campaign, and the
same root. Read runs/add-01/optimization-result.json and report the verification
outcome, measured score, target status, winning source path, and evaluation report
path. If either command fails, give me the error and the relevant log path.
```

These are the two commands the agent runs for this route. They can also be run from the setup shell.

```bash
run="$project/runs/add-01"
python3 "$plugin/scripts/run_optimization.py" \
  --agent-provider "$provider" --campaign "$campaign" --config "$config" \
  --baseline-source "$source_dir" --reference "$reference" \
  --profile "$profile" --root "$run" &&
python3 "$plugin/scripts/run_optimization.py" --verify \
  --campaign "$campaign" --root "$run"
```

**Resuming an interrupted launch.** Tell the agent which route you used and give it the original work directory (A) or run root (B). Keep the pinned inputs, configuration, provider, and explicit model the same. Use a fresh directory after changing any of them. If the baseline or its plan changes, seal a new reference at a fresh output path.

## 5. Read the result

If the agent ran the commands, use the result path it reports. To inspect the JSON from your setup shell, set `run="$project/workflows/add-01/crc-campaign"` for route A or `run="$project/runs/add-01"` for route B.

```bash
python3 -m json.tool "$run/optimization-result.json"
```

| Question | Where to look |
| --- | --- |
| Which code should I use? | `source` points to the accepted source snapshot. `report` points to its evaluation report. The verification command checks the publication against its recorded evidence. |
| Did it improve my kernel? | Compare `official_score` with `official_score` in `$run/optimization/baseline-calibration.json`, produced with the default calibration setting. Higher is better. Compare the reports’ per-case timings to see which inputs gained or lost time. |
| Did it reach my goal? | Read `target_achieved`, `target_score`, and `target_gap`. A run can publish a verified improvement and still fall short of the target. `stop_reason` explains why the search ended. |

## Use your own operator

**If your project already builds and tests the kernel**, use a standalone campaign with either launch route. Replace the Add source with a clean copy of your buildable project and replace the example evaluator with a Python adapter. The runner calls the adapter in a writable copy of each candidate. Implement `build --campaign FILE`, `install --campaign FILE`, and `evaluate --campaign FILE --report OUTPUT`. The last command must write one row per configured case with its `case_id`, correctness flag `passed`, and measured `elapsed_us`. Keep the evaluator and golden checks outside the candidate tree, record the adapter’s SHA256 in the campaign, and prepare a plan and profile covering your cases. [Standalone adapter and report example](standalone.md)

**If your operator is a CANN Bench task**, start from `config/campaign.example.json`. Pin the benchmark and skills checkout paths and commits, fill in the task file hashes and every open case ID, and supply a buildable ACLNN or direct-launch baseline. Prepare its reference and device profile, then use the same launch and verification commands with those inputs. In this mode CANN Bench supplies the correctness checks and score. In standalone mode the plugin scores your evaluator’s measurements against your campaign’s timing anchors. [CANN Bench setup](../README.md)
