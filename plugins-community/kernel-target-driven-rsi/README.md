# kernel-target-driven-rsi

The CannBot harness sees a single `kernel-target-driven-rsi` node. The node first verifies a buildable baseline using CANN Bench or a standalone project evaluator. The bundled configuration rotates math, dataflow and tiling across cycles, evaluating each stage separately. `stage_mode: "combined"` explores all three within each cycle, conditioning each stage on the preceding winner. CostModel compares every open case using predicted CANN Bench official score, checks DMA alignment and UB capacity, and records mean latency and overlap sensitivity as diagnostics. A tied, incomplete or non-improving pool retains its reference under the configured selection policy.

The controller sends the final `crc-selected-idea-contract-v1` to the implementation role in the selected coding agent. CRC validates its source-bound `implementation.json`, snapshots the generated source, builds and installs it, and evaluates the complete campaign case set. A candidate replaces the parent only when its observed score range clears the parent's range by the configured margin, after repeat evaluation. Each cycle can scale per-case predictions by measured reference time divided by modeled reference time. This anchors reference timings; it does not calibrate a changed overlap mechanism, cache behavior or cross-core contention. Primitive timings and uncertainty labels retain their original meaning.

## Plugin layout

- `cost_model/` contains the graph model, execution-plan simulator, profile tooling, and contract evaluator.
- `evo_optimization/` contains CRC's role interfaces, campaign state, CANN Bench integration, and the staged controller.
- `config/` contains optimization budgets, legacy CRC search defaults, and role settings.
- `ideas/` holds the shared idea catalog. Both the staged explorer and the legacy runtime can consult it.
- `tests/` contains the two upstream test suites and the staged integration tests.
- `skills/` and `workflows/` expose the plugin to CannBot.

## Install and run

For a complete CannBot run on Ascend310P3, start with the
[RMSNorm walkthrough](examples/ascend310p3/rms_norm/e2e/README.md).
One command installs the plugin in a fresh project, measures the baseline,
submits a prompt to OpenCode and verifies the published kernel and report.

For an operator with its own build and test harness, use a standalone campaign.
Supply a project evaluator and your cases to the same optimization runner.
See the [standalone operator guide](docs/standalone.md).
For Ascend310P3, the guide covers donor profiling, warm projected ranking,
and code-first exploration. See the [example campaigns](examples/README.md)
for complete sample inputs and launch commands.

CANN Bench campaigns can use an ACLNN source tree or a direct-launch wheel
from an existing baseline.

Install into a project from the CannBot checkout. Set `provider` to `codex`, `claude`, or `opencode`.

```bash
provider=opencode
node script/bin/cannbot.js install kernel-target-driven-rsi --source "$PWD" --tool "$provider" --target /path/to/project
```

For CANN Bench campaigns, run on a Linux Ascend host with Python 3.10+, the selected CLI authenticated to a model, the pinned CANN Bench and skills checkouts, and the CANN Toolkit, PyTorch, and torch_npu required by that benchmark. The install bundles the plugin skill. The campaign uses its pinned skills checkout for role references.

Claude Code can also load the source plugin with `claude --plugin-dir /path/to/cannbot/plugins-community/kernel-target-driven-rsi`. Run the workflow from the CannBot project installation to use its project agent configuration.

Use the CRC workflow launcher for Claude Code, including on root-run Ascend hosts and from a Claude Code session. The launcher uses `acceptEdits` and allows Python invocations of the installed CRC runner and harness verdict scripts. Configure any additional shell commands and file paths in your Claude Code settings. OpenCode discovers CRC's project-local agents and skills. CRC's OpenCode roles use `--auto`, which honors explicit denials, and exit after six minutes without CLI output or when their role time budget expires. The runner retries a startup timeout only when the CLI has emitted no session. [Claude Code permissions](https://code.claude.com/docs/en/permissions) · [OpenCode CLI](https://opencode.ai/docs/cli/commands/)

Prepare these inputs:

1. A pinned CRC campaign JSON based on [campaign.example.json](config/campaign.example.json). Fill every open case ID, checkout commit, and task SHA256. Increase the campaign's `max_candidates` and `max_cycles` to allow for baseline evaluation, candidate evaluation, and target confirmation.
2. The baseline source tree. Supply a buildable operator with its own kernel and plugin. An ACLNN tree includes host and API sources and produces a `.run` plus a wheel. A direct-launch tree uses the CANN Bench wheel layout. Keep the campaign run root outside the source tree.
3. A `crc-idea-contracts-v1` reference bundle covering the entire campaign. Describe the baseline with `GraphPlan` cases or explicit `CasePlan` phases with Vector and Cube groups, memory allocations, and ordered operations. To seal an authored `device-execution-plan-v1` file against the task and baseline, run `python scripts/prepare_reference.py --campaign campaign.json --baseline-source /path/to/source --plan baseline-plan.json --output reference.json`. Explicit plans require source hashes. See the [contract guide](docs/cost_model/README.md).
4. A compatible CostModel `profile.json` in its original fingerprint directory with its referenced artifacts. The profile must cover every reference case, and needs coverage for any proposed operation, dtype, or tile size the model will price. Use the [profile tooling](docs/cost_model/README.md) to build it.

CRC prices the baseline plan, evaluates the existing build with CANN Bench, and writes `optimization/baseline-calibration.json` before exploring candidates when `calibrate_from_reports` is enabled. The file records modeled and measured per-case times, scale factors, and scores. Candidate ranking anchors predictions to the currently accepted parent. Official evaluation still decides which candidate is accepted.

Explicit plans follow the normal stage budget. For restricted explicit tiling, edit only group core counts or tiles per core. For restricted explicit dataflow, edit only group slots. Structural edits belong in unrestricted exploration. Explicit realization records include the phase index, group index, and memory space for each buffer.

### Measured tuning for a CANN Bench operator

1. Run `scripts/profile_operator.py --campaign CAMPAIGN --source SNAPSHOT --runtime BUILD --output CAPTURE/manifest.json` under `msprof` with `--output=CAPTURE --task-time=on`. Point `BUILD` at the source build with its wheel unpacked in place and load the matching toolkit and operator package. The profiler uses the campaign's complete ordered case list, pinned callable, CANN Bench data generator, and optional golden input preprocessing. The marker brackets isolate each invocation from input preparation and warmups. Pass `--fresh-inputs` for operators that mutate their inputs.
2. Supply a topology JSON with a `case_runs` array. Each entry contains a `case_id` and the expected ordered `target_kernel_sequence`. Use the exact symbols reported by msprof. For audited per-core Vector memory accounting, add `ub_buffers` with one map of buffer names to reserved bytes per launch. Include every reserved queue slot in those byte counts. A topology can provide `core_types` mapping additional profiler task types to `Vector` or `Cube`. For special input setup or a kernel that uses the marker itself, supply `--adapter adapter.py`. Its optional `prepare(case, operation, device)` returns a zero-argument invocation. Its optional `prepare_marker(torch, device)` returns the marker symbol, marker auxiliary symbols, and a zero-argument marker call.
3. Generate alternatives with `scripts/propose_operator_variants.py --campaign CAMPAIGN --winner RESULT --recipes RECIPES --output DIRECTORY`. For a freshly generated source, use `--baseline-source SOURCE --baseline-sha256 DIGEST` in place of `--winner`. A recipe document has a `variants` array. Each entry has an `id`, `expected_mechanism`, `topology` path, and `edits` array. Each edit has a source-relative `path`, exact `from` and `to` text, and an optional occurrence `count` (default one). Include `source_checks` with executable-line evidence for graph, tiling, allocation, and synchronization. Set a recipe's optional `stage` to `math`, `dataflow`, or `tiling` to offer it in that stage.
4. Run `scripts/operator_plan.py` with the campaign, device profile, and baseline source, capture, and topology. Add an `--extra-alternative NAME SOURCE CAPTURE TOPOLOGY` for each freshly measured alternative. Use `--proposal-metadata DIRECTORY/proposals.json --stage dataflow` (or `math` or `tiling`) to write `profiled-alternative.json` and set the default stage for recipes without one. Point `profiled_alternative` in the optimization config to the manifest. A measured sweep supports one combined cycle or up to three isolated cycles. It ranks measured snapshots using whole Vector and Cube launch durations, including the work performed inside high-level APIs. Keep source and UB audits as separate evidence when a workflow requires instruction-level resource accounting. CRC calibrates against an official baseline run and requires official score confirmation before promotion.
5. Use `scripts/check_operator_variants.py --campaign CAMPAIGN --proposals DIRECTORY/proposals.json --root CHECK_ROOT --variant NAME` for a complete official report on any proposal. Repeat `--variant` to check multiple builds.

### GroupedMatmul examples and existing captures

`scripts/profile_grouped_matmul.py` and `scripts/grouped_matmul_plan.py` support the original GroupedMatmul capture format. Pricing a changed implementation requires a capture from its own build.

To compare an existing profiled alternative, set `profiled_alternative` in the optimization config to a JSON manifest. Supply the path and SHA256 of the measured `proposal`, the clean `source` tree and its CRC source digest in `source_sha256`, and the executable-line `source_checks` required by the realization validator. The runner proposes this alternative in the dataflow stage of one combined cycle. CRC calibrates against its own baseline evaluation, applies normal candidate ranking, rebuilds the selected source, and applies official score confirmation before promotion.

To retune a verified GroupedMatmul winner, run `scripts/propose_grouped_matmul_tiles.py` on its publication to generate bounded Cube tile alternatives. Profile each build, then repeat `--extra-alternative NAME SOURCE CAPTURE TOPOLOGY` when preparing the measured plans. Supply the pinned entries as an `alternatives` array and set `stage` to `tiling` in the profiled alternative manifest. CRC ranks the supplied set and evaluates a selected source under its regular acceptance policy. Use `scripts/check_grouped_matmul_variants.py` to collect full official reports for variants that fall outside the ranking cutoff.

For a 64×128 winner, run `scripts/propose_grouped_matmul_dataflow.py --winner RESULT --cases CASES_CSV --baseline-topology TOPOLOGY --output DIRECTORY` to generate conditional operand packing and aligned bias-free Cube output fusion variants. Use each variant's topology from `proposals.json` when importing its fresh msprof capture, include its executable source check in the profiled alternative manifest, and set `stage` to `dataflow`.

From the installation project, start the workflow with the CRC launcher and the standalone scheduler in the CannBot checkout.

```bash
plugin="$PWD/.cannbot/plugins/kernel-target-driven-rsi"
harness=/path/to/cannbot/harness/workflow-orchestrator/scripts
work=/path/to/workflow-run
provider=opencode
python "$harness/link_agent_config.py" --start-dir "$PWD" --work-dir "$work"
python "$plugin/scripts/run_workflow.py" --orchestrator "$harness/orchestrator.py" \
  --yaml "$plugin/workflows/kernel-target-driven-rsi.yaml" \
  --work-dir "$work" --provider "$provider" \
  --prompt "Run CRC using plugin $plugin, campaign /path/to/campaign.json, baseline /path/to/source, reference /path/to/reference.json, and profile /path/to/fingerprint/profile.json."
```

The launcher passes `--provider` to the scheduler and makes the same provider available to the CRC runner through the process environment. The node uses `crc-campaign/` beneath the workflow working directory. Include model or provider overrides in the task prompt if needed. The DSH project installer also exposes the plugin files and its skill. DSH's native workflow tool requires a published workflow package in its catalog. For a direct run from the installation project, pass the selected provider explicitly.

```bash
plugin="$PWD/.cannbot/plugins/kernel-target-driven-rsi"
python "$plugin/scripts/run_optimization.py" \
  --agent-provider opencode \
  --campaign "$PWD/campaign.local.json" \
  --baseline-source /path/to/source --reference /path/to/reference.json \
  --profile /path/to/fingerprint/profile.json --root /path/to/run
```

Direct runs default to Codex. `--agent-model` sets a model for any provider, such as `sonnet` for Claude Code or a `provider/model` ID for OpenCode. Codex uses the campaign's optional `codex_model` field as its fallback. Each CLI can also use its configured default model. Use `--agent-executable` for a custom executable path. Existing `--codex PATH` commands still select Codex.

Copy [optimization.json](config/optimization.json) outside the installed plugin directory and pass it with `--config` to tune the number of ideas per stage, optimization cycles, consecutive cycles without official improvement, and token allowances. Use a fresh run root after changing pinned inputs, including the provider or explicit model. The existing `max_codex_tokens` key caps agent tokens for every provider. Set it to zero to keep accounting without a cap. A positive cap reserves configured allowances before each call and requires usage from completed calls. Actual usage arrives after the call, so the final call can overshoot. Set `convergence_cycles` to zero to disable convergence stopping. An official target requires confirmation within the campaign evaluation budget.

### Select a cost model

Set `"cost_model": "crc"` in the optimization JSON passed to `--config`. The bundled model is named `crc` and is also the default for older configs. CRC automatically applies compatible pointwise and dense matmul calibrations based on the device profile and the execution plan. Start a fresh run root when switching models. Each stage records the selected name in `ranking.json` under `contracts.source.cost_model`.

To register your own evaluator, follow the [custom cost model integration guide](docs/cost_model/custom_backend/README.md). It includes an adapter, factory registration, an offline test and a campaign command.

### Optimization settings

Set `selection_policy` to `measurement` to spend the campaign budget on fully priced candidates in the measurement queue. This policy alternates predicted performance and uncertainty among contenders and skips plans already measured under another name. Read the calibration and measurement section of the [CostModel guide](docs/cost_model/README.md).

If every feasible plan has complete timings but a predicted official score has a nonpositive denominator, the controller compares the whole stage by weighted mean latency. It records the affected plans under `latency_fallback` in `ranking.json`. This changes which plan goes to measurement. Official report validation and the score required for promotion stay the same. Missing timings still trigger coverage recovery.

The default `model_only` policy admits a unique, fully compared modeled winner for CANN Bench evaluation even when the model reports uncertain ranking. Set `selection_policy` to `calibrated` to require CostModel's ranked status. Per-stage `ranking.json` records missing primitive `measurement_requests`. The bundled config allows one CPU msKPP recovery per run, limited to `measurement_scenarios: 4` and a simulator timeout budget of `measurement_timeout_s: 15`. The controller checkpoints the supplemental profile and reranks the same ideas when it obtains usable timings. Uncovered proposals have status `incomplete_coverage` and coverage-blocked cycles do not advance convergence. Set `measurement_scenarios: 0` to use only the supplied profile. For a larger grid use `cost_model.initialize --campaign ... --contracts ... --cache <cache-root> --mskpp-sync` with the stage's contracts bundle. Imported exact-device measurements can use `--calibration`. msKPP family estimates remain labeled uncertain.

Profile initialization defaults to four isolated simulator processes, a 30-second limit per process, and a 300-second overall simulation/lock budget. Adjust these with `--workers`, `--scenario-timeout`, and `--timeout`. Progress goes to stderr; the final JSON stays on stdout. Successful primitives are checkpointed immediately and reused across grids with the same device, simulator and schema identity. Interrupted or incomplete grids retry missing measurements automatically. `--refresh` forces remeasurement. Timeouts produce explicit coverage gaps, never invented timing values.

The bundled config sets `device_profile_cases: 1` and `device_profile_timeout_s: 30`. CRC selects a case by its potential official score gain at the hardware anchor. It captures pipe counters while a confirmed baseline or promoted candidate is still installed under the evaluation locks. This adds one bounded diagnostic capture per selected case and no build, install or official evaluation. It skips unavailable captures and passes the diagnostic status or measured counters to later exploration. Set `device_profile_cases: 0` to disable capture.

With `architecture_on_plateau: true`, tiling exploration keeps the reference math and dataflow fixed. At convergence, the next available cycle can try one structural change to math or dataflow with any required tiling changes. It uses the ordinary exploration role, CostModel ranking, and official acceptance within the existing cycle and candidate budgets. A failed round or missing data does not establish convergence. Use `restrict_stage_changes: true` to constrain all ordinary stages to their own fields. The benchmark tensor interface, numerical tolerances and special-value behavior apply to every stage.

The bundled optimization and search budgets are 10,000,000 agent tokens. Planned reservations are 100,000 tokens for analysis/exploration roles and 200,000 for implementation/architecture roles. The selected CLI and model provider control per-response generation limits. `agent_settings.json` sets `tool_output_token_limit: 32768` for Codex. CRC records raw CLI output under `commands/` and normalizes Claude Code and OpenCode token counts to input and output totals. The legacy campaign commands also accept `--agent-provider`, `--agent-model`, and `--agent-executable`.

`ub_capacity_fraction` is applied once to the profile capacity and aligned down. Prompts and contracts identify the resulting usable limit explicitly. Do not apply that fraction again in generated host code. Exp references with fixed input/output queues and FP32 scratch must use `buffer_policy: "exp_fixed"` and the concrete `fp32_scratch_buffers` count (two for half/BF16). Fixed storage is reserved for the full configured tile, including on short tensors. `graph_liveness` is appropriate only when the source implements that allocation reuse.

For plan-based runs, `require_realization` defaults to true. The implementation role writes `implementation.json` with schema `crc-implementation-realization-v1`, the selected contract SHA256, the complete realized `plan`, a `files_sha256` map and one `cases` entry per case.

Include every new or changed computational source file, including edits inherited from earlier cycles. You can omit a file only if its current hash matches a verified hash in the original reference. Without reference hashes, supply the full inventory. The controller checks the combined manifest against the files on disk.

Each case lists all reserved buffers (`name`, `dtype`, `elements`, `slots`). Explicit plans also require `space` and zero-based `phase` and `group` indices. The aliases `phase_index` and `group_index` are accepted if they agree with any corresponding short names. Exp fixed buffers are named `input`, `output`, `scratch0` and, when present, `scratch1`.

Provide executable-line `source_checks` (`kind`, `path`, `contains`) for graph, tiling, allocation and synchronization. Each `contains` value must be a substring of one executable line. Split multiline blocks into separate checks. The controller rejects plan or resource mismatches, stale hashes and comment-only evidence before submission. Device profiling is still required to establish realized overlap.

On validation failure the controller requests at most `max_implementation_repairs` repairs (default one). Each repair receives the error, keeps the selected plan, uses the ordinary implementation token budget and must pass full validation. Set the limit to zero to reject immediately. Older adapters can opt out with `require_realization: false`.

The bundled configuration uses `improvement_repeats: 1` and `min_score_improvement: 0.05`. For each apparent improvement, both parent and candidate are re-evaluated; the lowest candidate score must exceed the highest parent score by more than 0.05 points. Insufficient confirmation budget retains the parent. This conservative finite-repeat rule is not a statistical significance test. Allow at least `1 + cycles * (1 + 2 * improvement_repeats)` evaluations, plus target confirmation/recovery headroom, and `1 + cycles` candidate slots. The two budgets are separate. `stage_mode: "isolated"` rotates one stage per cycle for attributable experiments; combined mode remains available. Use at least three cycles to explore all stages in isolated mode.

`prediction-feedback.json` records predicted and measured per-case timings, deltas, residuals and the measurement report hash. All prior cycles' feedback is supplied to later explorers, including after an accepted parent change. Aggregate latency, per-case timings and deltas use the same calibrated time basis; raw predictions and scaling factors are exported separately. Cached primitive costs and pipe breakdowns remain raw model diagnostics.

Before publishing, the controller rebuilds and restores the accepted winner through CRC's locked installation path, so a rejected final trial is not left installed. A failed or busy restoration prevents publication; resume with the same pinned inputs after resolving it. This restoration does not consume an official evaluation.

The result is `optimization-result.json` at the campaign root. It records the best accepted source and report, hashes, the selected contract and implementation realization, stop reason, resource budget, `target_score`, `target_gap` and `target_achieved`. A successful publication with `target_achieved: false` completed within its budget without reaching the target. `status.json` then reports `complete: true` and an `optimization` summary containing the stop reason and target status. With all cases correct, score 100 requires hardware-anchor performance on average; improving a newly generated baseline is a different milestone. Benchmark anchors and scoring are never changed by the optimizer. Use the same campaign and run root with `--verify` to independently check the publication. Historical publications remain verifiable. After updating the optimizer or reference layout, use a new run root; do not resume old optimization state with changed inputs. CRC's [legacy commands and process recovery](evo_optimization/README.md) remain available.

Run the shared tests from the plugin root with `python -m pytest -q`. The legacy process tests require Linux. Set `CRC_TEST_BENCH_CHECKOUT` to a checkout containing the 53-task catalog to run the legacy catalog tests.

## Future work

### Performance bounds and cycle-based cost model

We plan to add a CostModel backend that estimates the theoretical performance ceiling for a family of Ascend C kernels and predicts the execution cost of individual candidate plans in AI Core cycles. CRC will use both estimates before generating and compiling candidate kernels.

- **Performance bound.** Fix the operator graph, tensor shapes and types, precision requirements, input and output memory locations, target SoC, and allowed implementation choices. Derive a latency lower bound from compulsory memory traffic, required Vector and Cube work, and the longest unavoidable dependency chain. Use verified hardware rate limits for the corresponding resources and take the largest of the applicable bounds to allow for overlap. Report the throughput ceiling, its limiting resource or dependency, and the assumptions behind it. Recompute the bound when the algorithm or fusion scope changes.
- **Plan cost in cycles.** Profile primitives on the target SoC with separate completion latency (`latency_cycles`) and initiation interval (`ii_cycles`). The initiation interval is the minimum spacing between the starts of independent operations on the same pipeline. Schedule each candidate's tiles with data and buffer dependencies, pipeline availability, and overlap between DMA, Vector, and Cube. Report predicted cycles, the difference from the reference plan, the critical path, and gaps in profile coverage for each case.
- **Search headroom.** Compare the latency lower bound with the best correct kernel measured on the same case and timing scope. The gap bounds the remaining latency savings. Use the candidate schedules to prioritize changes to tiling, buffering, or core allocation. Once the bound is validated, CRC can stop exploring a family when its remaining headroom falls below the campaign's improvement threshold.

The first pilot will cover dense pointwise graphs on one SoC and use compulsory input and output traffic for the initial bound. We will run the new evaluator alongside the current one and use held-out CANN Bench cases to check the bound, compare candidate rankings, and measure whether CRC can reach the same kernel quality with fewer NPU evaluations.
