---
name: tool-msprof
description: msprof 网络级性能采集、时间线、PMU、整次调用计时与离线分析。
---

# msprof

`msprof --output="$OUT" [选项] "$APP" [参数]`，离线解析用 `msprof --export=on --output="$PROF"`。`msprof op` 见 [msopprof](../tool-msopprof/TOOL.md)。

- [采集与导出](references/cli.md) · 应用、动态挂接、延迟、系统、打点、API、设备信息、分片、通信分析。
- [Timeline 与 CSV](references/data.md) · Host 下发、任务与迭代、SIMT 网格、Block、流水占比、访存与冲突、核频、内存、通信重叠、链路、CPU 与调度。单算子跨子核活动区间见 [BIU 时钟与限制](references/data.md#biu)。
- [SQLite](references/database.md) · 表字段、单位、关联查询、ftrace、Host PMU、通信矩阵。

[工作流计时](references/cli.md#工作流计时)用 `python "$TOOL_SCRIPT" inspect "$PROF" --brief` 看 launch，`python "$TOOL_SCRIPT" report "$PROF" --case-id "$CASE" --out "$REPORT"` 生成子报告。专项诊断可直接使用原生命令。
