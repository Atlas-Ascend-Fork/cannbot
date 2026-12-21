---
name: tool-npu-compute
description: Ascend 950 上板补充诊断。逐 PC 线程活跃度、GM 访存合并、UB Bank 冲突和 VF 与 Warp 时钟关联。
---

# npu-compute

复用 `report_context.upstream_skill` 指向的共享技能和目录检查脚本。本工作流只取下列增量，采集固定 `--cache-control none`，排除算子计时、L2 指标及 MS 工具已有的分析。

- **SourceCounter**　`summary.db` 按 `address` 对照 `objdump.txt`。SIMT 的 `active_threads / instructions_executed` 为每次 Warp 执行的平均活跃线程数，分母须为正。`avg_cache_lines_num` 和 `avg_cache_line_utilization` 是 GM 访问模式的样本加权均值，利用率按 `FieldUnitMap` 区分百分数和比值。`ub_bank_conflict` 是每条共享 UB 或受支持 SIMD VF 访存指令的最大冲突值。
- **Occupancy**　`SimtWarpOccupancy.json` 中按核、子核和 `vf_start_syscnt` 关联 VF 调用与 Warp 区间。`alignmentMode` 可为全部对齐、部分对齐或子核本地时钟，跨子核比较仅限同次重放中已对齐的事件。

[采集、导入与报告](CAPTURE.md) · 大用例插桩或流水采集可能耗时很长、耗尽内存或磁盘，可用同路径小样估算开销。
