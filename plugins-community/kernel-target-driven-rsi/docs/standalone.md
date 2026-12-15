# Optimize a standalone Ascend operator

Start with a buildable project and an evaluator that can check correctness and measure latency for each workload. The project can use its existing directory layout and build system. Run the staged controller on Linux with the toolchain and device required by the project.

Copy the [standalone campaign example](../config/campaign.standalone.example.json). Set the operator contract, device, and complete list of cases. Each case has a unique string ID, a shape and dtype per input, optional attributes, and two timings in microseconds. Record the measured baseline time in `baseline_us` and choose a positive `target_us` below 70% of that time. Use the same timing scope as the evaluator. The example numbers are illustrative.

## Connect the evaluator

Set `adapter` to a trusted Python script, relative to the campaign JSON or absolute. Record its digest from `sha256sum /path/to/adapter.py` in `adapter_sha256`. Keep golden data and the correctness check outside the candidate tree. CRC calls the script with the same Python interpreter as the runner. Each stage runs in a writable copy of the candidate project, with build outputs available to subsequent stages.

| Invocation | Responsibility |
| --- | --- |
| `adapter.py build --campaign FILE` | Compile the project for the specified SoC and CANN version. |
| `adapter.py install --campaign FILE` | Make the compiled candidate available for invocation. Return success for a build-local executable. |
| `adapter.py evaluate --campaign FILE --report OUTPUT` | Execute each case on the configured device, compare with the golden result, synchronize and measure elapsed time, and write the JSON report. |

`FILE` contains the resolved campaign settings, including the operator, device and ordered cases. Exit nonzero on stage failure. The evaluation report contains one row per configured ID. For example, a successful single-case run could produce the following report.

```json
{
  "operator": "CustomAdd",
  "cases": [{"case_id": "fp32-32768", "passed": true, "elapsed_us": 15.4}]
}
```

CRC requires every case to pass with a finite, positive duration. It computes the campaign score from the pinned anchors using the same formula for modeled and measured times. For each case, set B to `0.7 * baseline_us` and T to `target_us`. With elapsed time E, the contribution is `(B - T) / (E + B - 2*T)`. The denominator must be positive. The published `official_score` field contains 50 plus 50 times the mean contribution. A time of T on every case gives 100. Standalone publications carry `evaluation_backend: "standalone"`.

When choosing a target, a value at or below half of B gives a positive denominator for every positive elapsed time. The bundled Ascend310P3 preparation scripts set their target ratios relative to B and record the original measured latency in `baseline_us`.

The [Add evaluator](../examples/evaluate_add.py) is a working adapter for the `ops/ascendc-direct-invoke-template/references/add_custom` project in CannBot's skills checkout. It builds the CMake target `add_custom_ops`, loads the resulting library, checks the output against CPU addition and times a warmed invocation with NPU events. To use it, copy `examples/evaluate_add.py` next to the campaign and record its SHA256. The example uses PyTorch and torch_npu. For a different project, adapt the build command, invocation, golden comparison and timing scope to that operator.

## Prepare an Ascend310P3 campaign

For a single-core FP32 Ascend C campaign on Ascend310P3, set
`"projection_310p3_platform": "platform"` in the standalone campaign.
The directory is relative to the campaign and must contain the CANN
`Ascend910B1.ini` and `Ascend310P3.ini` files. Supply a sealed explicit
baseline plan and the original 910B1 msKPP donor profile to the runner.
CRC projects the donor using warm L2 and the bundled 16 KiB DMA service
calibration. The reference and proposals use explicit single-core Vector phases
on an AI Core, contiguous 4,096-element FP32 GM/UB transfers, and covered
vector primitives and flag pairs. Match the baseline and candidate timing scope
and keep the same device, compiler and CANN version throughout the campaign.
The runner records the projection provenance in its rankings and publication.
Standalone 310P3 campaigns without this setting use code-first exploration.

From the plugin root, initialize the donor from the project's execution plan.
Use a plan bundle that also covers any anticipated proposal primitives and
flag pairs. For an existing contracts bundle, replace `--plan` with
`--campaign /path/to/campaign.json --contracts /path/to/contracts.json`.
Pass the emitted `profile` path to the runner. Prepare the donor before
starting the run. The controller's in-run msKPP recovery applies to native
profiles.

```bash
python -m cost_model.initialize --soc Ascend910B1 --cache /path/to/profile-cache \
  --platform-config /path/to/platform --plan /path/to/baseline-plan.json --mskpp-sync
```

## Prepare, run and verify a campaign

Use a clean source tree without build outputs, Git metadata or symlinks. Keep the run root outside that tree. For a model-driven campaign, author a reference device execution plan with the case IDs in the campaign. For native CostModel support, set `soc` to the campaign's SoC, run the following command from the plugin root, and use the emitted profile path.

```bash
python -m cost_model.initialize --soc "$soc" --cache /path/to/profile-cache \
  --plan /path/to/baseline-plan.json --mskpp-sync
```

Use `python -m cost_model.contracts --campaign campaign.json --contracts ideas.json --profile /path/to/profile.json --model-only` for offline ranking with the same case anchors. It automatically uses the campaign's warm 310P3 projection when configured. Live comparisons can also apply measured parent timing scales, which are recorded in `ranking.json`. CRC checks realization evidence against the project's C/C++ and Ascend C files using project-relative paths.

```bash
plugin=/path/to/kernel-target-driven-rsi
python "$plugin/scripts/prepare_reference.py" --campaign campaign.json \
  --baseline-source ./source --plan plan.json --output reference.json
python "$plugin/scripts/run_optimization.py" --campaign campaign.json \
  --baseline-source ./source --reference reference.json \
  --profile /path/to/fingerprint/profile.json --root ./run
python "$plugin/scripts/run_optimization.py" --verify --campaign campaign.json --root ./run
```

For a code-first Ascend 310P campaign or a standalone DSL such as `"dsl": "triton"` or `"dsl": "pytorch"`, initialize the profile with `--device-only` and omit `--plan` when preparing the reference. For these Python DSLs the reference also binds the project's `.py` sources. Each code-first cycle explores up to the stage's idea budget. The agent recommends one idea using the current stage, measured bottlenecks, feasibility and numerical risk. If the handoff lacks a usable recommendation, the runner picks the idea whose named cases have the most remaining score headroom. Proposal order breaks ties. The selected contract records the reason, and the runner measures that implementation against the current winner. Subsequent cycles rotate through the exploration stages.

The same campaign works with the bundled workflow launcher and its provider options. Device evaluation uses the project adapter for the baseline, candidate and repeat runs. CRC rebuilds and runs the install stage for the accepted winner before publication. The optional CANN Bench callable profiler and CANN Bench capture helpers apply only to CANN Bench campaigns. Project-specific profiling can run in the adapter.
