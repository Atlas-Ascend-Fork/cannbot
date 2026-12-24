---
name: tool-npu-compute
description: Ascend 950 上板诊断。逐 PC 查看 SIMT 线程参与、GM 访存合并和 UB Bank 冲突最大值，关联 VF 与 Warp 时钟。
---

# npu-compute

用户指定 npu-compute 或需深入诊断时，可按需加载 cannbot-skills 的完整 `tool-npu-compute` Skill。未安装也可用 prof [直接查原件](../../references/offline-views.md#指令热点与执行记录)。

`python scripts/prof.py inspect "$A" "$B" --view pc --table --limit 5` 分别列出每份报告的等待热点和指令，每个列表最多 5 行。`?` 或 SQL `NULL` 表示未知或不适用，`0` 是实测值。

## SourceCounter 与等待采样

同次调用内按原始 PC（`address`）对照 `summary.db` 的计数与等待、`objdump.txt` 的指令和 `symbolizer.json` 的符号。缺行号仍可看计数。

- **线程**　SIMT 的 `active_threads / instructions_executed` 是每次 Warp 执行的平均活跃线程数，分母须为正。标量的 `instructions_executed` 计基本块执行次数。
- **GM**　`avg_cache_lines_num`（条/样本）和 `avg_cache_line_utilization` 均按该 PC 的有效 Warp 访存样本数加权。利用率按 `FieldUnitMap` 区分比值和百分数，单位未知时保留原值。
- **UB**　`ub_bank_conflict`（`UB_peak`）是每个 PC 的有效 Bank 冲突最大值，覆盖 SIMT 共享 UB 直接访问和受支持的 SIMD VF 访存，无法推算频率或损失周期。
- **等待**　`--section PmSampling` 对应 `PcSampling` 或旧表 `pc_sampling`。`summary.db` 可能缺表，已执行的指令也可能无等待样本。八类等待计数不能直接换算周期。

## 时钟、流水与工具差异

- **Occupancy**　`SimtWarpOccupancy.json` 按核、子核和 `vf_start_syscnt` 关联 Warp 与 VF。`alignmentMode` 区分全部对齐、部分对齐和子核本地时钟。跨子核只比较同次重放中已对齐的事件。
- **流水**　`--view pipes` 查 PipeUtilization，各 block 等权平均与按累计时间算的占比可能不同。`--view blocks` 可[跨表分组](../../references/blocks.md)。
- **[msopprof](../tool-msopprof/TOOL.md)**　常用于单 kernel 指标和[正式计时](../../../ops-perf-acceptance-criteria/references/performance-collection.md)。`Active` 计成功发射样本。部分 npu-compute 版本的 `aiv_simt_vf_ipc` 将指令数乘以 0.25，与 msopprof 的 `aiv_simt_instruction_per_cycle` 口径不同。
- **上游**　`python scripts/prof.py tools npu-compute --metric PipeUtilization.aic_mte2_ratio` 查 Ascend 950 块级指标的单位与公式。上游路径见 `tools.npu-compute.upstream_skill` 或绑定的 `report_context.upstream_skill`。
- **[采集、导入与报告](CAPTURE.md)**　专项 inspect 复用上游目录检查，仅列专项文件。查 CSV 等成员和字段可用 `python scripts/prof.py inspect "$DATA" --deep`。仿真也有 `.npu-rep`，能解包不足以证明上板来源。
