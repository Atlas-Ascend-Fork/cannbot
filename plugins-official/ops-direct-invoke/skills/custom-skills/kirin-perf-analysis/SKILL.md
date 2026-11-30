---
name: ops-direct-invoke-kirin-perf-analysis
description: 当需要为 Kirin 端侧直调算子做性能诊断，基于 camodel/trace 定位瓶颈并产出唯一实施方案、implementation contract 与源码改动范围时使用。
allowed-tools: Bash, Read, Write, Grep
---

# 诊断分析（Kirin）

## 0. 使用方式与加载原则

本 Skill 只在 `ops-direct-invoke` workflow 的节点 8「性能分析」中使用，由节点 8 在 baseline 之后加载；产物交给节点 9「性能门禁」和后续方案重设计。节点提供 `$CURRENT_BASELINE`、`$OUTPUT_DIR`、baseline 输出和目标。

`SKILL.md` 只保留流程和约束；命令、指标定义、检查清单和模板放在 references 中，按当前步骤按需加载，不要一次性全部读取：

| 步骤 | 按需加载 |
|---|---|
| 3.1 | `references/inputs-and-evidence.md` |
| 3.2、3.7 | `references/analysis-report.md` |
| 3.3 | `references/bottleneck-classification.md` |
| 3.4–3.6 | `references/scheme-and-contract.md` |
| 5–6 完整清单 | `references/gates-and-routing.md`（正文仅摘要） |
| 可选带宽/Tiling | `references/bandwidth-and-tiling.md` |
| 可选静态检视 | `references/static-review.md` |

下文 `analysis/...` 均指 `$OUTPUT_DIR/analysis/...`；`baseline/...` 指上游 baseline 输出。可选输入见 §2。本 Skill 只使用自身和本地 references，不加载 `ascendc-performance-review` 等可选 Skill；已有 finding 文件可作为只读输入。执行范围以本 Skill 和节点 8 为准；不启动其他 workflow 阶段，也不进入 implementation/final 阶段或写回原工程。

## 1. 职责

每次只做：

1. 检查当前 baseline（基线）的 camodel 和 trace 证据；
2. 逐个用例分析瓶颈，按实际代码分支和主要 pipe 判断原因；
3. 给出**一个**可以直接执行的方案（`scheme_id`）；
4. 写 `analysis.md`、`implementation-contract-<scheme_id>.json`、`source-isolation-<scheme_id>.json`；
5. 记录 analysis 阶段的完成状态（保存点）。

不修改源码，不重复采集同一版本（源码、构建、用例都没有变化）的性能数据，不更换用例，也不重新导出已有 trace（除非 trace 缺失或失效，需要 collector 补采）。

## 2. 输入

- `kirin-manifest.json`；
- `kirin-identity.json`：版本标识，记录源码/构建/用例/trace 的 SHA；
- `camodel-summary.json/csv`；
- `camodel/<case>/sim_log`（veccore0 `instr_log.dump` / `instr_popped_log.dump`，用于 VF IPC）；
- `trace-analysis/<case>.md/json`；
- `trace/<case>/OPPROF_*/simulator/trace.json`（需要进一步查看原始事件时）；
- `INPUT_ARTIFACTS`：调用方提供的输入路径集合（camodel、trace-analysis 等）；后续所有路径解析以此为准，不要自行拼旧版目录名；
- 当前 baseline（基线）：本次由 baseline 阶段确认并采集的当前版本；历史对比使用历史归档中的 baseline；
- 已确认的 `perf-cases.yaml`；
- request 的目标（`target`）；
- 可选：`ascendc-performance-review` 的 finding（仅在已有 finding 文件时作为只读输入，不加载该 Skill）、API 文档；
- 可选（带宽/Tiling）：NPU 频率、DDR/SC 配置、case/tile bytes、DataCopy `blockLen/blockCount/stride`、VF 指令数、`IPC_max`、`vf_latency`。

不使用：`msprof application`、MBU/MFU/roofline、`compute_efficiency`、知识库、MC²、SIMT 专用路线、schedule/search、泛化/DSL。RegBase/VF 只有在目标 SoC 支持，且工具链、Simulator 与 camodel/trace 的统计方式都确认后才会使用。

## 3. 流程

### 3.1 检查证据

按 `references/inputs-and-evidence.md` 检查证据。至少确认：

- source/`_sim`/cases/golden/sim_log/trace SHA 与版本标识（`kirin-identity.json`）一致；
- 每个已确认的性能用例只出现一次，且有 camodel 指标、trace/trace-analysis 或 `trace_status`；
- 缺失或失效（失效 = SHA 与版本标识不一致，或文件无法解析）→ 退回 baseline 阶段（必要时由 collector 补采），不要猜测，也不要重新采集。

### 3.2 计算指标并填逐用例表

运行 `scripts/compute_share_report.py` 生成 compute-share，运行 `scripts/compute_vf_ipc.py` 生成 VF IPC，并填写逐用例表。路径以 `INPUT_ARTIFACTS` 为准（见 §2）。完整命令、表结构和指标定义见 `references/analysis-report.md`。

- `compute%` 取 `EX/span%`，不把 `vec_busy_ratio` 当计算占比（口径详见 §3.3）；
- `IPC_vf` 仅用于 RegBase/VF-style 诊断；`IPC_vf < 0.6` 不单独触发失败或退回；MemBase-style 或无 VF 事件记 `ipc_unavailable`；
- 带宽/Tiling 诊断在 `MTE2/MTE3` 高、gap 大、startup/tail 高、`IPC_vf` 低且 VF 指令数少，或设计阶段需要评估 tile 大小/double buffer/burst 对齐时加载 `references/bandwidth-and-tiling.md`，只作诊断和预测，不参与强制 PASS/FAIL。
- 平台参数（NPU 频率、DDR 带宽、总线/VF 延迟、scalar 开销、IPC 上限）必须按目标 SoC 校准，缺字段输出 `-`，不得猜测。

### 3.3 定位瓶颈原因

按 `references/bottleneck-classification.md` 分类：

- 先按实际代码分支，再按主要 pipe（busy 占比最高，或造成最大 gap 的 pipe）判断瓶颈；
- `vec_busy_ratio` 是 RVECEX/RVECLD/RVECST/RVECSU 四类 vector 执行阶段的 cycle 并集（不含 PUSHQ），不能直接当计算占比；vector-exec bound 必须看 `EX/span%`、`EX/vec%`，并与 `PUSHQ/vec%` 比较；
- `IPC_vf < 0.6` 只作诊断信号，不单独触发失败或退回，也不等于 vector compute bound；
- 结论必须引用 camodel/trace 证据，不能只写“向量化/调优”。

### 3.4 方案选择

- 每次只选一个方案，并用唯一的 `scheme_id` 标识；
- 优先解决主要瓶颈，不在占比低的 pipe 上做局部优化；
- 目标瓶颈、备选方向、`required_features`、`expected_effect`、可验证或可推翻的预测和风险，按 `references/scheme-and-contract.md` 组织；
- 没有可直接执行的方案时，写清已排查方向、证据、未知项和后续范围有限的诊断；不得伪造方案。

### 3.5 实施方案约定（contract）

生成 `implementation-contract-<scheme_id>.json`，完整 schema、字段和约束见 `references/scheme-and-contract.md`。

`expected_effect` 只是预测，不作为备选方案的最低收益要求；最终是否保留或退回，由 implementation 阶段按 `camodel_span_v1` 判定。

### 3.6 source-isolation scope

按 `references/scheme-and-contract.md` 生成 `snapshot-<scheme_id>.json` 和 `source-isolation-<scheme_id>.json`：

- 只登记实际需要的文件、代码行和新增文件；
- 公共文件只允许标记为 `kind=routing`，不扩展到多个 SoC；
- scope 交给 `ops-direct-invoke` 节点 9「性能门禁」及后续方案重设计使用，作为设计输入；本 Skill 不进入 implementation 阶段。

### 3.7 写报告与状态

- 写 `analysis/analysis.md`、`analysis/阶段总结.md`，报告结构见 `references/analysis-report.md`；
- 记录 `analysis` 阶段的完成状态（保存点；同名文件会被本次覆盖，历史版本以 `.workflow/history/` 归档为准），命令见 `references/analysis-report.md`；
- 不修改源码、设计或测试资产，不写回原工程。

## 4. 输出文件

本阶段的关键输出：

- 报告：`analysis/analysis.md`、`analysis/阶段总结.md`
- 辅助证据：`analysis/compute-share.md/json`、`analysis/vf-ipc.md/json`，可选 `analysis/bandwidth-tiling.md/json`
- 方案与范围：`analysis/implementation-contract-<scheme_id>.json`、`analysis/source-isolation-<scheme_id>.json`、`analysis/snapshot-<scheme_id>.json`

完整输出树见 `references/analysis-report.md`。

## 5. 通过条件

完整检查清单见 `references/gates-and-routing.md`：

- 每个已确认的性能用例只出现一次；
- 每个用例都有 camodel 指标；
- 每个用例都有 trace/analysis，或者记录了 `trace_unavailable`；
- `compute-share.md/json` 已生成，计算占比使用 `EX/span%`，未把 `vec_busy_ratio` 当计算占比；
- `vf-ipc.md/json` 已生成（如适用）；`IPC_vf < 0.6` 只作诊断信号，不单独触发失败或退回；MemBase-style 代码或无 VF 事件记 `ipc_unavailable`；
- 带宽/Tiling 诊断（如果生成了）字段、平台参数和证据来源一致；不作为 PASS/FAIL 的判定条件；
- 瓶颈结论有证据；
- 只有一个 `scheme_id`；
- `exact/forbidden`、`required_features` 双向对应；
- `expected_effect` 使用 camodel span（见 §3.5）；
- source-isolation scope 已准备好；
- analysis 阶段没有修改源码、没有重新采集、没有更换用例；
- 公开接口/dtype/golden/cases/非目标分支不变。

## 6. 失败处理

完整处理表见 `references/gates-and-routing.md`。常见路由：

| 情况 | 处理方式 | 类型 |
|---|---|---|
| camodel/trace 缺失或失效 | 退回 baseline 阶段（必要时由 collector 补采） | 软重试 |
| 版本标识不一致 | 退回 baseline 阶段；只作废不一致部分的证据（源码/构建/cases 已变，不能只补采） | 硬停止 |
| `IPC_vf < 0.6` | 只作诊断信号，不单独触发失败或退回 | 不阻断 |
| 没有可直接执行的方案 | 写清证据/未知项/后续范围有限的诊断；由节点 9/方案重设计决定（见 §3.4） | 硬停止 |
| 方案超出 scope | 回到 analysis 重新确认 scope | 软重试 |
| 方案改变公开接口约定/golden/cases | 拒绝 | 硬停止 |
| analysis 期间源码被改 | 退回 baseline/implementation 阶段；重新生成版本标识 | 硬停止 |

## 7. 禁止

- 不重复采集、不更换用例、不修改源码；
- 不使用 `msprof application`、MBU/MFU/roofline、`compute_efficiency`；
- 不使用知识库/MC²/SIMT 专用路线/schedule/search/泛化/DSL；RegBase/VF 只有在目标 SoC 支持，且工具链、Simulator 与 camodel/trace 的统计方式都确认后才会使用；
- 不用 total tick 代替 camodel span；
- 不做泛泛“向量化”，方案必须对应主要瓶颈；
- 不把 `unknown` 写成不可行或已经收敛。

## 8. 阶段总结

`analysis/阶段总结.md` 固定三部分（模板见 `references/analysis-report.md`）：

1. 做了什么（输入、方法、方案）；
2. 成果（逐个用例的瓶颈、方案、contract、scope 和关键输出文件路径）；
3. 未决项与下一动作。
