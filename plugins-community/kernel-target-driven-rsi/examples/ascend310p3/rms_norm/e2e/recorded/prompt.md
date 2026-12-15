Optimize the standalone FP32 RMSNorm kernel on Ascend310P3 with the installed
kernel-target-driven-rsi plugin. Use the complete, sealed inputs below. Keep
launch_rms_norm, the shared gamma vector, epsilon, FP32 output and all four
cases unchanged. The campaign description includes suggested changes for
each stage. Do not edit the evaluator, harness, scoring or baseline.

Executor: run the following command once from the workflow directory and wait
for it to finish. Allow at least 60 minutes for the command timeout. Let CRC
manage the three code-first cycles, candidate builds and device measurements.

```bash
/usr/local/python3.12.15/bin/python /tmp/rsi-e2e.25gSsStR/guided/.cannbot/plugins/kernel-target-driven-rsi/scripts/run_optimization.py --campaign /tmp/rsi-e2e.25gSsStR/guided/inputs/campaign.json --root /tmp/rsi-e2e.25gSsStR/guided/crc-campaign --agent-settings /tmp/rsi-e2e.25gSsStR/guided/.cannbot/plugins/kernel-target-driven-rsi/config/standalone.agent_settings.json --baseline-source /tmp/rsi-e2e.25gSsStR/guided/inputs/baseline --reference /tmp/rsi-e2e.25gSsStR/guided/inputs/reference.json --profile /tmp/rsi-e2e.25gSsStR/guided/inputs/profiles/9d017ee99c1558a30dfc4e254c238d80d0c4031443db4f36599848452675acb1/profile.json --config /tmp/rsi-e2e.25gSsStR/guided/.cannbot/plugins/kernel-target-driven-rsi/examples/ascend310p3/rms_norm/e2e/optimization.json --agent-provider opencode
```

Verifier: check the published source and full report with this command.

```bash
/usr/local/python3.12.15/bin/python /tmp/rsi-e2e.25gSsStR/guided/.cannbot/plugins/kernel-target-driven-rsi/scripts/run_optimization.py --campaign /tmp/rsi-e2e.25gSsStR/guided/inputs/campaign.json --root /tmp/rsi-e2e.25gSsStR/guided/crc-campaign --agent-settings /tmp/rsi-e2e.25gSsStR/guided/.cannbot/plugins/kernel-target-driven-rsi/config/standalone.agent_settings.json --verify
```

Use the workflow's verdict callback. Pass only if verification succeeds.
Report the score, stop reason, target_achieved, target_gap, source and report.
A verified publication can finish below the target of 90. Keep all evidence.
