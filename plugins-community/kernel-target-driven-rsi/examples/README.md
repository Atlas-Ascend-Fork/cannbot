# Example campaigns

Use the [standalone operator guide](../docs/standalone.md) to prepare your own project.

## Ascend310P3 AddMul smoke campaign

The AddMul example compiles a standalone Ascend C kernel using BiSheng and
checks both cases with AscendCL. It uses a one-slot baseline with 8 and 64
whole tiles and an external harness that times warmed device events. The
preparation script measures three baseline reports and pins their medians,
sets the targets at 75% of the scoring baseline (52.5% of the measured
median), and writes the campaign, donor
profile, source-bound reference and a one-cycle optimization config.

```bash
plugin=/path/to/kernel-target-driven-rsi
work=/path/to/new-smoke-inputs
receipt=$(mktemp)
source /usr/local/Ascend/cann/set_env.sh
python "$plugin/scripts/prepare_310p3_smoke.py" --output "$work" --device 0 > "$receipt"
profile=$(python -c 'import json,sys; print(json.load(sys.stdin)["profile"])' < "$receipt")
python "$plugin/scripts/run_optimization.py" --campaign "$work/campaign.json" \
  --baseline-source "$work/baseline" --reference "$work/reference.json" \
  --profile "$profile" --config "$work/optimization.json" --root "$work/run"
python "$plugin/scripts/run_optimization.py" --verify \
  --campaign "$work/campaign.json" --root "$work/run"
```

Use the AscendCL logical device index for `--device`. CANN 9.2.0 with msKPP
26.2.0 can build the donor profile on the 310P3 host. Pass `--profile` to
the preparation command to reuse a compatible donor bundle. The same inputs
work with `workflows/kernel-target-driven-rsi.yaml`. Pass their absolute paths
in the workflow prompt using the launcher command in the [plugin guide](../README.md).
For smoke verification, check for a selected contract, a second device-evaluated
source in `status.json`, and `prediction-feedback.json` under the cycle directory.

In a CANN 9.2.0 campaign for FP32 `(x + y) * y`, CRC selected two slots
per queue and prefetching over the one-slot baseline. Both plans used one
AI Core and 4,096 elements per tile. At 8 tiles, predicted kernel time fell
from 8.35 to 6.20 µs and the two paired device evaluations showed a 10–11%
reduction. At 64 tiles, the prediction fell from 62.60 to 43.25 µs and the
measured reduction was 44–46%. Both evaluations matched the CPU reference
element by element. The runner verified the published source and report.

## Ascend310P3 RMSNorm campaign

**[Run the full CannBot workflow with OpenCode](ascend310p3/rms_norm/e2e/README.md)**
for a one-command example, the submitted prompt and measured results.
The commands below are the direct CRC alternative.

The standalone `rms_norm` example normalizes contiguous FP32 rows over their
last dimension, applies a shared FP32 gamma vector, and returns the weighted
FP32 tensor. It accepts widths divisible by eight up to 4,096 and a positive
FP32 epsilon. The bundled kernel distributes rows across up to seven blocks
and reuses gamma in each block's UB. The evaluator checks every output element
against a double-precision CPU reference before timing warmed launches with
AscendCL events.

The baseline cases are 1×4096, 13×776, 17×1024, and 64×4096. Multirow cases
include zero and near-zero rows. Preparation measures the baseline three times,
uses the median per case, and pins each timing target at half the scoring
baseline (35% of the measured median).
The campaign uses code-first exploration with a device-only profile because
the 310P3 CostModel projection lacks reduction timing coverage.

```bash
plugin=/path/to/kernel-target-driven-rsi
work=/path/to/new-rms-norm-run
mkdir -p "$work"
source /usr/local/Ascend/cann/set_env.sh
python "$plugin/scripts/prepare_310p3_rms_norm.py" --output "$work/inputs" --device 0 > "$work/preparation.json"
profile=$(python -c 'import json,sys; print(json.load(sys.stdin)["profile"])' < "$work/preparation.json")
python "$plugin/scripts/run_optimization.py" --campaign "$work/inputs/campaign.json" \
  --baseline-source "$work/inputs/baseline" --reference "$work/inputs/reference.json" \
  --profile "$profile" --agent-settings "$plugin/config/standalone.agent_settings.json" \
  --root "$work/crc-campaign"
python "$plugin/scripts/run_optimization.py" --verify --campaign "$work/inputs/campaign.json" \
  --agent-settings "$plugin/config/standalone.agent_settings.json" --root "$work/crc-campaign"
```

The direct commands use the default optimization budget. To use the shorter
walkthrough budget, pass `--config "$plugin/examples/ascend310p3/rms_norm/e2e/optimization.json"`
to both preparation and optimization. Use a fresh directory for new inputs.

## CANN Bench Exp smoke workflow

For a controlled Exp run, select `workflows/exp-smoke.yaml` as the harness
workflow. Its `optimization` node calls CRC directly.

`scripts/prepare_exp_smoke.py --campaign <campaign.json> --scaffold <ACLNN-Exp-source>
--output <new-baseline> --reference <new-reference.json>` prepares a fresh
single-slot, 4096-element Exp baseline with whole-tile core partitioning and
rollback DMA tails, together with matching GraphPlans for the pinned task.
The scaffold supplies the existing Exp API, registration and build files;
the helper replaces the kernel and host partition. The reference binds those
files by hash and the controller checks them before execution. Use fresh output
paths, a profile covering the plans, and a local optimization config to bound
the cycles and role token budget. Preserve the full official case set.

Select `workflows/exp-smoke.yaml` with the CRC workflow launcher and supply the
absolute campaign, baseline, reference, profile and local optimization-config
paths in the task prompt.
Set bounded cycle and token budgets in the local config, and retain all official
Exp cases.

Generate a new baseline/reference and use a new
run directory. The bundled config evaluates math, dataflow and tiling in
separate cycles; allow at least three cycles to cover all stages. Budget repeat
measurements of both sources when accepting improvements: the default ten-cycle
configuration needs up to 31 evaluations plus target/recovery headroom. The
example campaign allows 42 evaluations and 11 source candidates. The role must
write the source-bound `implementation.json` requested in its prompt. Inspect
`target_achieved` and `prediction-feedback.json` after the run; successful
publication alone does not establish the requested score target.
