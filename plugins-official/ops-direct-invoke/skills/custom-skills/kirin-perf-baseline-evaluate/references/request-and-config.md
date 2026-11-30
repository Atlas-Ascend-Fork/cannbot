# Kirin 请求与配置

> 本文件是 `ops-direct-invoke` 节点 8 使用 baseline 阶段时的本地输入约定。

## 1. `kirin-request.json`

```json
{
  "schema_version": 1,
  "operator": "<name>",
  "backend": "ascendc",
  "soc": "Kirin9030",
  "code_dir": "/abs/path/to/operator",
  "performance_cases": "/abs/path/to/scripts/cases.yaml",
  "functional": {
    "mode": "existing",
    "cases": "/abs/path/to/scripts/cases.yaml",
    "golden": "/abs/path/to/golden.py"
  },
  "optimization_objective": {
    "mode": "target",
    "target": {"metric": "span_reduction_pct", "value": 10}
  },
  "performance_policy": {"id": "camodel_span_v1", "version": 1},
  "aggregate_metric": "sum_span",
  "tolerance_pct": 1,
  "writeback": {"mode": "none"},
  "environments": {
    "python": {"executable": "/abs/path/to/python", "version": "Python 3.x"},
    "cann": {
      "root": "/abs/path/to/mobile-station-cann",
      "setup_command": "source /abs/path/set_env.sh"
    },
    "run_sh": "/abs/path/to/operator/run.sh"
  },
  "confirmation": {"status": "confirmed", "confirmed_by": "user"}
}
```

## 2. 约束

- `soc` 只能是 `Kirin9030` 或 `KirinX90`，每次运行只允许一个 SoC；
- `backend` 只允许 `ascendc`；
- `functional.mode` 只允许 `existing` 或 `reuse_performance`；
- `optimization_objective` 只使用 `target`，目标指标必须是 camodel `span_cycles` 或其派生值；
- `performance_policy` 固定为 `camodel_span_v1`；
- `writeback.mode` 固定为 `none`：本 Skill 不写回原工程；
- 缺少已确认 request 时不得猜环境、SoC 或目标；
- 需要修改用例、golden、阈值或目标时，新建 request 或运行记录，不在本次运行内静默调整。
