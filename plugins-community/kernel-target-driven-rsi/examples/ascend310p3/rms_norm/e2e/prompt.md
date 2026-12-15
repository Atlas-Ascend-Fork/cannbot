Optimize the standalone FP32 RMSNorm kernel on Ascend310P3 with the installed
kernel-target-driven-rsi plugin. Use the complete, sealed inputs below. Keep
launch_rms_norm, the shared gamma vector, epsilon, FP32 output and all four
cases unchanged. The campaign description includes suggested changes for
each stage. Do not edit the evaluator, harness, scoring or baseline.

Executor: run the following command once from the workflow directory and wait
for it to finish. Allow at least 60 minutes for the command timeout. Let CRC
manage the three code-first cycles, candidate builds and device measurements.

```bash
{execute}
```

Verifier: check the published source and full report with this command.

```bash
{verify}
```

Use the workflow's verdict callback. Pass only if verification succeeds.
Report the score, stop reason, target_achieved, target_gap, source and report.
A verified publication can finish below the target of 90. Keep all evidence.
