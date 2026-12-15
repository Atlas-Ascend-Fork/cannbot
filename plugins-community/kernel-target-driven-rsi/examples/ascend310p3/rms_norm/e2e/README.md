# RMSNorm from a CannBot prompt to a verified kernel

Run one standalone Ascend C optimization campaign on Ascend310P3. The example
uses the [plugin workflow](../../../../workflows/kernel-target-driven-rsi.yaml)
with OpenCode as the executor, verifier and CRC coding agent. You can inspect
the [exact submitted prompt](recorded/prompt.md) and [measured results](recorded/README.md)
before using an NPU.

From the CannBot checkout, inspect the saved example with Python 3.10+.
This checks the campaign, optimization state and report digests and recomputes
the score without model calls, CANN or a device. The [recorded run](recorded/README.md)
shows how a valid CRC publication can survive a provider quota error.

```bash
python plugins-community/kernel-target-driven-rsi/examples/ascend310p3/rms_norm/e2e/compare.py
```

## Run from the CannBot checkout

Use Linux with a free Ascend310P3, the CANN Toolkit including BiSheng and
AscendCL, Python 3.10+ with PyYAML, Node.js 20+ and a configured OpenCode CLI
with model access. The workflow launches real model calls and compiles and
executes generated kernels. Use an isolated development environment.

```bash
# Start in the directory containing script/, harness/ and plugins-community/.
source /usr/local/Ascend/cann/set_env.sh
npu-smi info
python -c 'import yaml'
node --version
opencode --version

plugin="$PWD/plugins-community/kernel-target-driven-rsi"
example="$plugin/examples/ascend310p3/rms_norm/e2e"
work="$(mktemp -d)/rmsnorm"
echo "$work"
python "$example/run.py" --work-dir "$work" --device 0
```

Use the **AscendCL logical index** for `--device`. Choose a new project
directory outside the checkout for each run. Keep the printed path for the
commands below. The installer places the agents, skill and plugin in that
project. Running the scheduler in the same directory makes them discoverable.

## What runs

1. [run.py](run.py) installs the plugin with `node script/bin/cannbot.js install`.
   [prepare_310p3_rms_norm.py](../../../../scripts/prepare_310p3_rms_norm.py)
   copies the baseline, builds it and measures three complete reports. It
   writes the campaign, a reference bound to the baseline SHA256 and a device
   profile. See `$work/preparation.json` for all input paths.
   For this guided run, `--guidance` appends [three suggested changes](guidance.md)
   to the campaign description before sealing the inputs. These hints go to
   the CRC roles. They guide exploration but do not decide acceptance.
2. The launcher fills [prompt.md](prompt.md) with two shell commands using
   those paths. It saves the text in `$work/prompt.md` and passes it via
   `--prompt` to [run_workflow.py](../../../../scripts/run_workflow.py).
   To change the task wording, edit the template **before** installation.
   Preserve `{execute}` and `{verify}`. The recorded prompt contains paths
   specific to that run.
3. The executor launches CRC. The [example budget](optimization.json) allows
   three cycles, one idea each for math, dataflow and tiling, in that order.
   The 310P3 device-only profile supplies hardware limits. CRC uses code-first
   exploration because this example has no reduction timing model. It builds
   candidates and scores real device measurements. A candidate can fail or
   be rejected. The baseline stays eligible throughout.
4. After an apparent gain, CRC measures the candidate and parent again.
   The lowest candidate score must exceed the highest parent score by more
   than 0.05 points. The budget allows four sources including the baseline
   and up to twelve evaluations. CRC can stop early when it confirms the
   target of 90. The controller accounts for up to 1,000,000 planned role
   tokens. The final call can exceed that limit.
5. The verifier runs `--verify` and returns a verdict to CannBot. Whenever
   CRC publishes, the launcher also runs `--verify` independently, saving
   `$work/verification.json`. This checks the recorded source, report and
   score without launching another timing run. The launcher still exits
   with an error if CannBot fails, even if the independent check succeeds.

## What is measured

For each contiguous FP32 row the [kernel](../rms_norm.asc) computes
`x * gamma / sqrt(mean(x²) + epsilon)`. The shared FP32 gamma vector has
one value per column. Widths must be multiples of eight up to 4096.

| Rows × width | Epsilon | Coverage |
| --- | --- | --- |
| 1 × 4096 | 1e-5 | One full-width row |
| 13 × 776 | 1e-6 | Aligned width with a partial vector repeat |
| 17 × 1024 | 1e-5 | Uneven row distribution across seven blocks |
| 64 × 4096 | 1e-5 | Repeated full-width rows and gamma reuse |

The [evaluator](../../evaluate_310p3.py) builds the kernel with the external
[AscendCL harness](../harness.cpp). Each case must have finite outputs within
`2e-6 + 2e-5 * abs(expected)` of the double-precision CPU reference for every
element. Multirow cases include zero and near-zero rows. After ten warmups
the harness measures five batches of 100 launches with AscendCL events and
returns the median per-launch time in microseconds.

The median of the three preparation runs becomes `baseline_us` for each case.
The scoring baseline is `0.7 * baseline_us` and the timing target is half of
that, or `0.35 * baseline_us`. See the [standalone scoring formula](../../../../docs/standalone.md).
The campaign field `official_score` is a standalone score, independent of
CANN Bench.

## Follow the run and inspect the output

In another shell set `work` to the printed project path. The monitor exits
when the controller publishes a result. The workflow verifier runs afterward.

```bash
installed="$work/.cannbot/plugins/kernel-target-driven-rsi"
python "$installed/scripts/monitor_run.py" "$work/crc-campaign" --watch --interval 30
cat "$work/.workflow/status.json"
```

After the launcher exits, return to the original shell to print the published paths and compare the selected
kernel with the original preparation medians.

```bash
python "$example/compare.py" --work-dir "$work"
```

**A workflow pass means the publication verified.** Check
`target_achieved` separately. A value of `false` can accompany a correct,
verified result. If no change qualifies, the published source is the baseline.
Use the paired scores in `crc-campaign/optimization/state.json` to understand acceptance.
The ratios printed above compare against the earlier preparation medians.

| Under `$work/` | What to inspect |
| --- | --- |
| `inputs/campaign.json`, `inputs/reference.json`, `inputs/profiles/` | Cases, timing anchors, source hashes and device profile |
| `.workflow/user_prompt.md`, `.workflow/log.jsonl`, `.workflow/sessions/` | Submitted task, transitions and executor/verifier logs |
| `crc-campaign/status.json` | Active command, candidate state and errors |
| `crc-campaign/commands/<id>/prompt.txt` | Individual exploration and implementation prompts |
| `crc-campaign/optimization/cycle-*/<stage>/handoff.json` | Proposed change and rationale |
| `crc-campaign/optimization/cycle-*/crc-selected-contract.json` | Idea handed to the implementation role |
| `crc-campaign/optimization/state.json` | Candidate decisions, paired measurements and token use |
| `crc-campaign/optimization-result.json` | Published source, report, hashes and target status |

## Repeat verification or investigate a failure

```bash
installed="$work/.cannbot/plugins/kernel-target-driven-rsi"
python "$installed/scripts/run_optimization.py" --verify \
  --campaign "$work/inputs/campaign.json" --root "$work/crc-campaign" \
  --agent-settings "$installed/config/standalone.agent_settings.json"
```

Keep the original project at its recorded absolute path. Verification needs
the campaign database, snapshots and reports. The small recorded example in
this repository is for inspection only. A model quota error after publication
can leave a valid `verification.json` alongside a failed workflow. The command
above needs no model access. It does not change CannBot's verdict.

If preparation fails, check `ASCEND_HOME_PATH`, BiSheng, device visibility
and the selected logical index. If the workflow fails, check the last
`.workflow/log.jsonl` entry and the matching session, then the active
command's `stderr.log`. For an interrupted run, check for a still-running
controller first. Follow the [recovery guide](../../../../evo_optimization/README.md)
before resuming. Use fresh inputs after changing the kernel, device or
budget. To change the optimization ideas, edit [guidance.md](guidance.md)
before starting a new project. For open-ended exploration, use the
[direct commands](../../../README.md#ascend310p3-rmsnorm-campaign) without
`--guidance`. To adapt this example to another operator, start with the
[standalone adapter contract](../../../../docs/standalone.md).
