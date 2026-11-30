# baseline（基线）通过条件与失败后的处理

## 1. 通过条件

- 工作区自包含；直调入口和公开接口约定不变；`preparation: merged_into_baseline` 已记录；
- 预检没有失败；警告都有理由；
- 5–9 个性能用例已确认并固定，覆盖实际分支/边界/大 shape；
- 功能全集和验收子集已确认并固定；
- 功能基线逐字节通过，或复用上游有效证据；
- 每个性能用例有 `camodel/<case>/result.json` 和单次实测 span；
- 每个性能用例有 `sim_log` 和 camodel 指标；
- 每个性能用例有 trace 和 trace-analysis，或者 `trace_status/trace_scope`；
- `source`/`_sim`/`sim_log`/`trace` SHA 齐全；
- 源码、golden、cases、阈值、构建入口未改。

## 2. 失败后的处理方式

| 情况 | 处理方式 | 类型 |
|---|---|---|
| CANN/simulator/msopprof 缺失 | 修环境后重新预检 | 软重试 |
| 工作区不自包含 | 退回 ops-direct-invoke 节点；不剥离源码 | 硬停止 |
| 构建失败 | 修构建入口或依赖后重建 | 软重试 |
| cases/golden 缺失 | 退回 request/工程输入 | 硬停止 |
| camodel 日志缺失或为空 | 重新采集该用例 | 软重试 |
| 单次结果异常 | 核对输入、环境和构建版本标识；必要时重新采集 | 软重试 |
| trace OOM/超时 | 先试 per-core 或裁剪；仍失败记录 `unavailable` | 软重试/降级 |
| 逐字节校验失败 | 转到精度问题处理 | 硬停止 |
| 版本标识不一致 | 重建/重跑；只作废不一致部分的证据 | 软重试 |
| 环境不是 Kirin | 拒绝；本 workflow 只处理 Kirin Simulator，真实 NPU 走其他流程 | 硬停止 |

## 3. 交给 analysis 的检查清单

必须存在：

- `kirin-manifest.json`
- `kirin-identity.json`
- `cases/perf-cases.yaml`
- `camodel-summary.json/csv`
- `trace-analysis/<case>.md/json`
- `trace/<case>/...`
- `functional-acceptance.md`
- `性能基线.md`
- `baseline/阶段总结.md`

交接时说明：

- 每个用例的 span/pipe/scalar 摘要；
- trace 状态（complete/partial/unavailable）；
- 已知基线失败；
- 未决项与下一动作。
