---
name: ops-profiling-report
description: 从应用或已有性能数据分析 Ascend 算子，查找采集参数、时间线和指标，按需生成可复核的对比报告。
---

# 性能分析

| 想看什么 | 工具与参数索引 |
|---|---|
| Host/API、任务链、通信重叠、系统负载、网络时间线及数据库 | [msprof](tools/tool-msprof/TOOL.md) |
| 单算子计时、算力与访存、源码热点、SIMT 等待、Warp / Pipe / 指令流水、旧平台仿真 | [msopprof](tools/tool-msopprof/TOOL.md) |
| Ascend 950 及后续平台单卡仿真、逐核指令、SIMT Warp、气泡和同步 | [npusim](tools/tool-npusim/TOOL.md) |
| 板上逐 PC 活跃线程、GM 访存合并、共享 UB 冲突、VF 与 Warp 时钟关联 | [npu-compute 补充诊断](tools/tool-npu-compute/TOOL.md) |

围绕性能问题，自主选择采集内容、用例、时机和次数。强烈建议每个任务交付前至少看一次上板流水。遇到性能停滞、极致调优或判断流水瓶颈时尝试仿真。见[微缩与成本](references/pipeline.md)。

## 工作流计时与报告

```bash
python "$REPORT_SKILL_DIR/scripts/report_contract.py" --initialize --context "$CONTEXT" --out "$INITIAL"
python "$REPORT_SKILL_DIR/scripts/report_contract.py" --prepare --context "$CONTEXT" --out "$BINDING"
python "$REPORT_SKILL_DIR/scripts/profile_report.py" --report "$CHILD_REPORT_JSON" --analysis "$ANALYSIS_JSON" --out "$REPORT_DIR"
```

- 每个任务先选一个代表例做[快速首采](references/collection.md#首采和恢复)，确认目标组成及其在进程中的位置。预筛、选优和验收均按每例每样本独立启动应用。
- 正式比较按[采集口径](../ops-perf-acceptance-criteria/references/performance-collection.md)选 `measurement`。单 kernel 用 `kernel_timing`，任一侧有相依多 kernel 时两侧都用 `invocation_timing`。设备号沿用调用方的应用可见编号。见[调用接口](references/caller-contract.md)。
- 合并子报告时可重复传 `--report`。用 `--analysis` 提供发现、建议或 [kernel 对照](references/collection.md)。结合原始指标、工作量及适用范围解释瓶颈和验证办法，区分实测、推断和未知项。

另见[设备身份](references/device-context.md)、[二进制与回放](references/identity-and-replay-evidence.md)、[Ascend 950 DSL 仿真](references/ascend950-dsl-simulation.md)。
编译器静态专项仅在用户明确要求时通过顶层 `user_requested_tools: ["compiler-report"]` 开启，准备和汇总共用任务 context，参见 [专项指南](tools/tool-compiler-report/TOOL.md)。
