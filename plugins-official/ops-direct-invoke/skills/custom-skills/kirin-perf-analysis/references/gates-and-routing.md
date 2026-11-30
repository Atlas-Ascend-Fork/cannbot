# Analysis 通过条件与失败后的处理

## 1. 通过条件

- 每个已确认的性能用例只出现一次；
- 每个用例都有 camodel 指标；
- 每个用例都有 trace 和 trace-analysis，或者 `trace_unavailable` 加原因；
- `compute-share.md/json` 已生成；`vf-ipc.md/json` 已生成（如适用）；
- `IPC_vf < 0.6` 只作诊断信号，不单独触发失败或退回（见 `SKILL.md` §6）；MemBase-style 代码或无 VF 事件记 `ipc_unavailable`；
- 带宽/Tiling 诊断（如果生成了）字段、平台参数和证据来源一致；只作诊断，不作为 PASS/FAIL 的判定条件；
- 瓶颈结论有证据；
- 只有一个 `scheme_id`；
- `implementation_mode=exact`、`substitution_policy=forbidden`；
- `required_features` 与正文双向对应；
- `expected_effect` 使用 camodel span；
- `case_ids` 覆盖本次目标用例；
- source-isolation scope 已准备好；
- analysis 阶段没有修改源码、没有重新采集、没有更换用例；
- 公开接口/dtype/golden/cases/非目标分支不变。

## 2. 失败后的处理方式

| 情况 | 处理方式 | 类型 |
|---|---|---|
| camodel 缺失或失效 | 退回 baseline 阶段（必要时由 collector 补采） | 软重试 |
| trace 缺失或失效 | 记录 `trace_unavailable`；用 camodel 指标和其他可用用例的代表 trace | 软重试/降级 |
| sim_log 缺失 | 记录 `ipc_unavailable`；不得伪造 IPC | 不阻断/降级 |
| `IPC_vf < 0.6`（如适用） | 只作诊断信号，不单独触发失败或退回（见 `SKILL.md` §6）；仅在目标未达标时用于瓶颈解释；MemBase-style 或无 VF 事件记 `ipc_unavailable` | 不阻断 |
| 版本标识不一致 | 退回 baseline 阶段；只作废与版本标识不一致的证据（源码/构建/cases 已变，不能只补采） | 硬停止 |
| 没有可直接执行的方案 | 写清证据/未知项/后续范围有限的诊断；由 `ops-direct-invoke` 性能门禁/方案重设计节点决定 | 硬停止 |
| 方案超出 scope | 回到 analysis 重新确认 scope | 软重试 |
| 方案改变公开接口约定/golden/cases | 拒绝 | 硬停止 |
| analysis 期间源码被改 | 退回 baseline 阶段/implementation；重新生成版本标识 | 硬停止 |

## 3. 交给 implementation 或外层方案重设计前的检查清单

- `analysis.md` 存在；
- `implementation-contract-<scheme_id>.json` 存在且可解析；
- `source-isolation-<scheme_id>.json` 存在，`baseline_files` 与 snapshot 一致；
- 当前 baseline 的版本标识与 `kirin-identity.json` 一致；
- `analysis` 保存点已记录；
- `ops-direct-invoke` 性能门禁/方案重设计节点已接收该 scope，作为设计输入且不进入 implementation 阶段；
- 没有未解决的证据缺口（或已明确记录）。
