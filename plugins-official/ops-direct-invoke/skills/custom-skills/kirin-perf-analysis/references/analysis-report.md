# Analysis 报告

## 1. `analysis/analysis.md` 结构

1. **本次输入与版本标识**
   - 当前 baseline、source/`_sim`/cases/golden/sim_log/trace SHA。
2. **逐个用例基线表**
   - case、shape、实际分支、span、vec_busy、vec_gap、scalar_blocked、issque_full、trace_status/scope。
3. **瓶颈诊断**
   - 每个用例的主要瓶颈、证据、目标差距；
   - 按实际分支分开；
   - trace 的 pipe/gap/overlap/top opcodes/PC；
   - 可选：带宽/有效带宽/Tiling/VF 规模诊断，见 `references/bandwidth-and-tiling.md`。
4. **备选方向**
   - 每个方向的预期收益、成本、风险、证据可信度；
   - 未采用方向的原因。
5. **本次方案**
   - 一个方案（`scheme_id`）、为什么选它、覆盖哪些用例/分支；
   - `required_features` 与正文双向对应；
   - `expected_effect` 与可验证或可推翻的预测。
6. **contract 与 scope**
   - contract 路径、source-isolation 路径；
   - 节点 9 性能门禁/方案重设计节点的接收点（source-isolation scope 作为设计级输入）。
7. **风险 / 未决 / 下一动作**。

## 2. 逐个用例覆盖表

```text
case | shape | 实际分支 | span | vec_busy | compute% | IPC_vf | ipc_verdict | vec_gap | scalar_blocked | issque_full | bound_hint | trace_status
```

- `compute%` 取 `compute-share.md` 的 `EX/span%`（RVECEX busy / 整体 span），不是 `vec_busy_ratio`；
- `IPC_vf` / `ipc_verdict` 取 `vf-ipc.md`；仅 RegBase/VF-style 代码记录；`IPC_vf < 0.6` 只作诊断信号，不单独触发失败或退回（见 `SKILL.md` §6）；MemBase-style 代码或无 VF 事件记 `ipc_unavailable`，按 MemBase 指标分析；短格式日志无 VF marker/ID 时 `vf-ipc.json` 为 `mode=case_aggregate`，`VF 数/低于阈值 VF 数/per-VF 分布` 记 `per_vf_unavailable`，不得伪造 per-VF 计数；
- `bound_hint` 取同表，只作提示；结论仍必须由 trace gap/opcode 复核；
- 每个已确认的用例只出现一次；没有 trace 的标 `trace_unavailable`。

### 2.1 带宽与 Tiling / VF 规模诊断（可选）

仅在 `MTE2/MTE3` 高、gap 大、startup/tail 高，或 `IPC_vf` 低且 VF 指令数小时填写：

```text
case | total_bytes | packets_128b | tile_bytes | packets_per_request |
instant_gbps | average_gbps | ddr_util_pct | arithmetic_intensity |
instr_num | ipc_max | vf_latency | ipc_model | measured_ipc_vf |
scalar_cycle_per_loop | mte2_cycle_per_loop | vector_cycle_per_loop |
scalar_bound | head_tail_pct | ub_double_buffer | evidence
```

- 公式、数据来源、平台限制和脚本用法见 `references/bandwidth-and-tiling.md`；
- 缺失字段写 `unavailable`，不得猜测；
- 该节只作诊断和方案预测，不作为 PASS/FAIL 的判定条件；
- 平台示例值（频率、DDR 带宽、总线/VF 延迟、scalar 开销等）不得写成通用阈值。

## 3. 方案表

```text
方向 | 目标 pipe | 预期收益 | 新增成本 | 风险 | 证据 | 处置
```

至少包含一个被选方案；未采用方向写原因。

## 4. 可验证或可推翻的预测

一行：

```text
预测 <metric + comparison + value + 用例集>；若观测到 <具体现象> 则记录 prediction_missed。
```

预测未命中不改变已实施方案的通过条件和最终入选资格，但供后续复盘。

## 5. 阶段总结

`analysis/阶段总结.md`：

1. 做了什么（输入、方法、方案）；
2. 成果（逐个用例的瓶颈、`IPC_vf`（仅诊断）、带宽/Tiling 诊断（可选）、方案、contract、scope 和关键输出文件路径）；
3. 未决项与下一动作。

## 6. 报告纪律

- 只有这一份 `analysis.md`；不拆成多个阶段状态文件或重复方案报告；
- 先写临时文件，检查所有用例都已覆盖、引用有效、contract 映射完整后，再整体替换；
- 返回 status、输出文件的绝对路径和未解决的证据，不在对话里复制整份报告。

## 7. 指标定义

- `EX/span%` 是计算占比；`EX/vec%` 是 veccore 内计算占比；`PUSHQ/vec%` 是向量下发占比。
- `bound_hint` 只作提示，必须用 trace gap/opcode 复核。
- `compute-share.json` 的 `metrics` 包含 `recv_cycles`/`vector_busy_cycles`（RVECEX/RVECLD/RVECST/RVECSU 四类 vector 执行阶段的 cycle 并集，不含 PUSHQ）、`cube_busy_cycles`/`cube_span_cycles`（cube 核 `CUBE` pipe busy 与 cube 核窗口）、`scalar_cycles`（取 `issue_cycles`，见 `scalar_cycles_source`）与 `mte1_cycles/mte2_cycles/mte3_cycles/fixp_cycles`（camodel core `instr_log` 的 pipe busy 周期并集）。
- `cube_busy_pct`、`vector_busy_pct`、`scalar_pct`、`mte1_pct`、`mte2_pct`、`mte3_pct`、`fixp_pct` 的分母均为 `total_cycle`，用于性能分析报告表 2；旧的 `vec_busy_ratio_pct`/`cube_busy_ratio_pct` 是 per-core span 诊断，不得用于表 2。
- `ex_over_vec_pct/ld_over_vec_pct/st_over_vec_pct/su_over_vec_pct/pushq_over_vec_pct` 与 `vec_total_cycle`、`dominant_stage` 来自 camodel，分母为 `vec_total_cycle`；trace 版本为 `*_over_vec_trace_pct`，不得混用。
- `IPC_vf`：有 per-VF 边界时 `IPC_vf = Σ RVECEX / Σ per-VF (last_non_PUSHQ - first_non_PUSHQ + 1)`；短格式日志没有 VF marker/ID 时退化为一整个用例的窗口（同样 +1），`vf-ipc.json` 记 `mode=case_aggregate`，per-VF 计数和分布记 `per_vf_unavailable`。
- `IPC_vf < 0.6` 只作诊断信号，不单独触发失败或退回；`IPC_ex`、`IPC_lat` 只作诊断，不要拿来和 0.6 比较。
- 该 pipe 无事件时为 `null`，报告中写 `-`。

## 8. 辅助计算命令

计算占比/pipe share：

```bash
python3 "$STAGE_SCRIPTS/compute_share_report.py" \
  --camodel-summary "<当前 baseline 的 camodel-summary.json 绝对路径>" \
  --trace-analysis "<当前 baseline 的 trace-analysis 目录绝对路径>" \
  --out-md "$OUTPUT_DIR/analysis/compute-share.md" \
  --out-json "$OUTPUT_DIR/analysis/compute-share.json"
```

VF IPC：

```bash
python3 "$STAGE_SCRIPTS/compute_vf_ipc.py" \
  --log-root "<当前 baseline 的 camodel 目录绝对路径>" \
  --out-md "$OUTPUT_DIR/analysis/vf-ipc.md" \
  --out-json "$OUTPUT_DIR/analysis/vf-ipc.json" \
  --min-ipc 0.6 --ipc-metric vf
```

带宽/Tiling 诊断命令见 `references/bandwidth-and-tiling.md`。

## 9. 状态登记

记录 `analysis` 阶段的完成状态（保存点；同名文件会被本次覆盖，历史版本以 `.workflow/history/` 归档为准）：

```bash
python3 "$OPS_DIRECT_INVOKE_ROOT/tools/kirin_state.py" mark \
  --state "$OUTPUT_DIR/kirin-state.json" \
  --stage "analysis" --status complete \
  --artifact "$OUTPUT_DIR/analysis/analysis.md" \
  --artifact "$OUTPUT_DIR/analysis/implementation-contract-${SCHEME_ID}.json" \
  --artifact "$OUTPUT_DIR/analysis/source-isolation-${SCHEME_ID}.json" \
  --message "analysis 完成"
```

其中 `--artifact` 是 `kirin_state.py` 的参数名，用于登记输出文件路径。

## 10. 输出文件树

```text
analysis/
├── analysis.md
├── compute-share.md/json          # 辅助证据，由本阶段脚本生成
├── vf-ipc.md/json                 # VF IPC / <0.6 诊断
├── bandwidth-tiling.md/json       # 可选：带宽/Tiling/VF 规模诊断
├── implementation-contract-<scheme_id>.json
├── source-isolation-<scheme_id>.json
├── snapshot-<scheme_id>.json
└── 阶段总结.md
```
