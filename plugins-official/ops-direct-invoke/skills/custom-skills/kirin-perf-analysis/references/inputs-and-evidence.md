# Analysis 输入与证据

## 1. 必需输入

| 输入 | 内容 |
|---|---|
| `kirin-manifest.json` | 已确认的 request、cases、collections、配置 |
| `kirin-identity.json` | 版本标识：source/`_sim`/cases/golden/sim_log/trace SHA |
| `camodel-summary.json/csv` | span、vector busy/gap、cube busy、scalar issue/blocked、MTE1/MTE2/MTE3/FIXP busy cycles、issque_full、cache |
| `camodel/<case>/sim_log` | veccore0 `instr_log.dump` / `instr_popped_log.dump`，用于 VF IPC |
| `trace-analysis/<case>.md/json` | per-pipe busy/gap/overlap、idle-while-busy、top opcodes/PC |
| `trace/<case>/OPPROF_*/simulator/trace.json` | 需要进一步查看原始事件时 |
| `perf-cases.yaml` | 已确认的性能用例 |
| current baseline（当前基线） | 本次 baseline 阶段确认并采集的当前版本 |
| request target | `target`（camodel span / 降幅） |
| 可选 | `ascendc-performance-review` finding、API 文档 |
| 可选（带宽/Tiling） | NPU 频率、DDR/SC 配置、case/tile bytes、DataCopy `blockLen/blockCount/stride` |
| 可选（VF 规模） | VF 内 VLD/VEX/VST 计数、gather/scatter 计数、`IPC_max`、`vf_latency` |

## 2. 检查证据

- 每个已确认的性能用例只出现一次；
- 每个用例都有 camodel 指标；
- 每个用例都有 trace 和 trace-analysis，或者记录了 `trace_status`/`trace_scope`；
- 每个用例都有 veccore0 sim_log 用于 `IPC_vf`（如适用），或者记录了 `ipc_unavailable`；
- source/`_sim`/sim_log/trace SHA 与版本标识（`kirin-identity.json`）一致；
- 当前 baseline 的版本标识与证据一致。

缺失或失效（失效 = SHA 与版本标识不一致，或文件无法解析）：

- 退回 baseline 阶段（必要时由 collector 补采）；
- 不在 analysis 内重新采集、不猜测、不伪造；
- trace 缺失但 camodel 可用：记录 `trace_unavailable`，用 camodel 指标和其他可用用例的代表 trace 做诊断。

## 3. 逐个用例表

```text
case | shape | 实际分支 | span | vec_busy | compute% | IPC_vf | ipc_verdict | vec_gap | scalar_blocked | issque_full | trace_status
```

- 每个用例都要填写；
- `compute%` 取 `compute-share.md` 的 `EX/span%`；`IPC_vf` / `ipc_verdict` 取 `vf-ipc.md`；
- 仅 RegBase/VF-style 代码记录 `IPC_vf`；`IPC_vf < 0.6` 只作诊断信号，不单独触发失败或退回（见 `SKILL.md` §6）；MemBase-style 代码或无 VF 事件记 `ipc_unavailable`，按 MemBase 指标分析；
- 没有 trace 的用例标 `trace_unavailable` 并写明原因；
- 不把 total tick 放进主表。

### 3.1 带宽 / Tiling 可选表

仅在 `MTE2/MTE3` 高、gap 大、startup/tail 高，或 `IPC_vf` 低且 VF 指令数小时填写：

```text
case | total_bytes | packets_128b | tile_bytes | packets_per_request |
cycles | npu_freq_mhz | bytes_per_cycle | instant_gbps | average_gbps |
ddr_gbps | arithmetic_intensity | burst_len/stride |
instr_num | ipc_max | vf_latency | ipc_model | measured_ipc_vf |
scalar_cycle_per_loop | mte2_cycle_per_loop | vector_cycle_per_loop |
head_tail_pct | ub_double_buffer | trace_status
```

- 字段缺失写 `unavailable`，不得猜测；
- 详细公式、适用性和脚本用法见 `references/bandwidth-and-tiling.md`；
- 这是诊断表，不作为 PASS/FAIL 的判定依据。

## 4. trace 分析字段

`trace-analysis/<case>.json` 至少提供：

- 每 core / pipe 的 `busy_us`、`util_pct`、`gap_us`、`max_gap_us`；
- `top_gaps`：start/end/dur/before/after；
- `idle_while_busy`；
- `overlap`；
- `top_ops_by_count` / `top_ops_by_dur`；
- `pc_hot`；
- 20 个时间桶 busy%。

## 5. 当前 baseline

- 当前 baseline 为本次由 baseline 阶段确认并采集的当前版本；历史对比使用历史归档中的 baseline；
- 本次只与当前 baseline 比较；
- 累计对比仍用历史归档中的 baseline（由报告/state 维护，不在 analysis 里重新计算）。

## 6. 不使用

- `msprof application` / canonical10；
- MBU/MFU/roofline / `compute_efficiency`；
- 知识库 / MC² / SIMT 专用路线 / schedule/search；
- 目标 SoC、工具链、Simulator 与 camodel/trace 统计方式尚未确认的 RegBase/VF 专用输入；
- 泛化 / DSL / 多 SoC；
- total tick 作为主指标；
- 用 roofline/MBU/MFU 或理论带宽估算替代实测；带宽/Tiling 诊断只作解释和预测。
