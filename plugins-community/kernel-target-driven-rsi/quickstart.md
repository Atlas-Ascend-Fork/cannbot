# kernel-target-driven-rsi

On the Linux Ascend host, open the installation project and follow the [plugin guide](README.md) to prepare the campaign, baseline source, reference plan and CostModel profile. Project installations place the guide, runner, and workflow in `.cannbot/plugins/kernel-target-driven-rsi/`.

For a standalone operator, copy `config/campaign.standalone.example.json`,
configure your cases and evaluator, and run the preparation and verification
commands in the [standalone operator guide](docs/standalone.md).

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

## Controlled Exp workflow

Use the instructions in README.md to prepare an ACLNN Exp baseline and its
source-bound reference with `scripts/prepare_exp_smoke.py`. Select
`workflows/exp-smoke.yaml` with the CRC workflow launcher and supply the
absolute campaign, baseline, reference, profile and local optimization-config
paths in the task prompt. The `optimization` node invokes CRC directly.
Set bounded cycle and token budgets in the local config, and retain all official
Exp cases.

For the corrected controller, generate a new baseline/reference and use a new
run directory. The bundled config evaluates math, dataflow and tiling in
separate cycles; allow at least three cycles to cover all stages. Budget repeat
measurements of both sources when accepting improvements: the default ten-cycle
configuration needs up to 31 evaluations plus target/recovery headroom. The
example campaign allows 42 evaluations and 11 source candidates. The role must
write the source-bound `implementation.json` requested in its prompt. Inspect
`target_achieved` and `prediction-feedback.json` after the run; successful
publication alone does not establish the requested score target.
