# Two runs on Ascend310P3

Both runs used CannBot commit `99ee844` with this example, CANN 9.2.0,
Python 3.12.15, Node.js 24.23.0 and OpenCode 2.4.3 on 14 December 2026.
The four cases passed on the [published kernel](../../rms_norm.asc) in both
runs. **Neither run demonstrated a speedup.** Each restored the baseline.

| Run | CannBot | Independent CRC check | Score / target |
| --- | --- | --- | --- |
| [Open-ended prompt](unguided/prompt.md), logical device 0 | [Pass, zero retries](unguided/status.json) | [Passed](unguided/verification.json) | 67.04 / 90 |
| [Guided prompt](prompt.md), logical device 1 | [Failed after publication](status.json) | [Passed](verification.json) | 67.36 / 90 |

Each run used fresh timing anchors. Compare candidates within the same
campaign. The absolute paths in these records identify the original files.
Use [run.py](../run.py) to generate paths for a new project.

## Guided run used in the walkthrough

The [campaign](campaign.json) includes the [search hints](../guidance.md).
All three candidates compiled and passed all four cases. CRC recorded
six evaluations including repeat measurements. The [optimization state](state.json)
contains the parent, selected contract hash, score and acceptance decision
for each cycle.

| Cycle | Change | Measured scores | Decision |
| --- | --- | --- | --- |
| 1 · Math | Replace the reciprocal square root estimate and Newton step with `Sqrt` and scalar division | 66.67, 66.56 | Gain unconfirmed |
| 2 · Dataflow | Prefetch the next row and use two input and output slots | 67.16 | Below parent |
| 3 · Tiling | Give each block a balanced contiguous row range | 66.33 | Below parent |

In the first cycle the candidate beat the [initial baseline](baseline-report.json)
by 0.23 points. On repeat, the parent scored 67.36. The lowest candidate
score minus the highest parent score was −0.80, below the required margin
of 0.05. CRC kept the parent. The two later cycles used that same source.

| FP32 shape | Preparation median (µs) | [Published report](report.json) (µs) |
| --- | ---: | ---: |
| 1 × 4096 | 8.974 | 8.547 |
| 13 × 776 | 9.251 | 10.495 |
| 17 × 1024 | 9.331 | 8.870 |
| 64 × 4096 | 16.459 | 16.723 |

The timings show run-to-run variation of the same kernel. The published
source digest equals `baseline_sha256` in the optimization state.
CRC stopped at `optimization_cycle_budget` with a 22.64-point gap.

After CRC published, the OpenCode executor hit its free usage limit
(HTTP 429). CannBot recorded a crash before verifier dispatch. Running
the installed runner's `--verify` command independently reproduced the
published JSON. A fresh build of the published source passed the four
cases again and three additional shapes on logical device 1, namely
3 × 8, 7 × 72 and 11 × 4088. Those extra checks have no effect on scoring.

## Open-ended run

This earlier run used the same optimization budget without search hints.
The first candidate failed the numerical comparison. On row 0, column 0
the harness measured −1.659898 against −1.662695. The implementation call
exceeded the planned token allowance and CRC stopped at `token_budget`.
CannBot's executor and verifier completed, confirming the baseline
publication. The guided version adds specific starting points for each
stage to keep the example focused.

## Inspect without hardware

Run `python compare.py` from the [example directory](../README.md) to
validate the saved guided report and recompute the table. The original
workflow logs, command sessions, compiler outputs and database stay in
the project created on the host. This folder contains a compact record
and cannot resume the original jobs.
