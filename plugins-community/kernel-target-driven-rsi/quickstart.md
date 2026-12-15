# kernel-target-driven-rsi

On the Linux Ascend host, open the installation project and follow the [plugin guide](README.md) to prepare the campaign, baseline source, reference plan and CostModel profile. Project installations place the guide, runner, and workflow in `.cannbot/plugins/kernel-target-driven-rsi/`.

For a standalone operator, copy `config/campaign.standalone.example.json`,
configure your cases and evaluator, and run the preparation and verification
commands in the [standalone operator guide](docs/standalone.md).
On Ascend310P3, choose a profile based on the campaign's execution plan and
whether it uses CostModel projection or code-first exploration.
For a code-first run with Claude, adapt the [sample prompt](quick_prompt.md).

For an existing operator, describe the implementation in a device execution plan
and seal it with `scripts/prepare_reference.py`. The runner measures the baseline
and records calibration before searching. Both ACLNN and direct-launch wheel
projects use this entry point.

Install for `codex`, `claude`, or `opencode` from the CannBot checkout using
`node script/bin/cannbot.js install kernel-target-driven-rsi --source "$PWD" --tool <provider> --target <project>`.
Use `scripts/run_workflow.py` with the same `--provider` and the path to the CannBot orchestrator. For a direct run,
pass `--agent-provider <provider>` to `scripts/run_optimization.py`.
The CRC launcher also starts Claude workflows on Ascend hosts running as root. OpenCode
loads CRC from the installed project's agent and skill directories.
