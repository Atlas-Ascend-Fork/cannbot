---
name: ops-profiling-report
description: 查询 Ascend 性能工具与指标，采集和解读算子计时、逐块负载、访存、流水及仿真热点，按需出图或生成报告。
---

# Ascend 性能分析

优先沿用已确认的环境和可比数据。缺数据时，每个用例的同一指标通常采一次即可。单次有效值也能用于分析。已有样本的波动影响判断或数据有疑点时，可针对性复测。

路径相对本 Skill。原件可离线查。

- [多用例对照](references/samples.md)　`python scripts/prof.py compare "$ROOT" --manifest "$CSV" --table` 列设备耗时、执行位置、逐核负载和流水覆盖。索引可用 `case,path` 或 `case,path_under_raw`，省略 `--table` 查带出处的 JSON。
- [逐块负载](references/blocks.md)　`python scripts/prof.py inspect "$A" "$B" --view activity --table` 查 Cube、SIMT、SIMD 指令非零的块号、负载、搬运量及零值组耗时。

## 指令热点与 SIMT

`python scripts/prof.py inspect "$A" "$B" --view pc --table --limit 5` 按报告列 PC、源码、执行与等待样本。也可只传一个目录。`--limit 5` 让每个列表最多显示 5 行。`--address 0x120` 查单个 PC。

- [msopprof / msprof op](tools/tool-msopprof/TOOL.md) 通常足以采集单 kernel 耗时、PMU、访存和流水。[visualize_data.bin](tools/tool-msopprof/references/results.md#visualize_databin) 的等待样本不含成功发射的 `Active`。[选行](tools/tool-msopprof/references/timing.md)的组内 `--occurrence` 从 0 计。
- [npu-compute](tools/tool-npu-compute/TOOL.md) 的 [summary.db 逐 PC 查询](references/offline-views.md#指令热点与执行记录)可对照 PcSampling 和 SourceCounter，查线程参与度、GM 缓存行利用率、共享 UB Bank 冲突最大值（`ub_bank_conflict`）。深入分析 SIMT 指令效率或 Warp 时钟可加载上游 `tool-npu-compute` Skill。
- [objdump](tools/tool-npu-objdump/TOOL.md) 从宿主程序查设备 ELF，用 CANN `llvm-objdump` 按函数反汇编。混合指令缺映射时可能误解码。深入定位可加载上游 `tool-npu-objdump` Skill。

## 工具

| 目的 | 入口 |
|---|---|
| [工具与参数](references/caller-contract.md) | `python scripts/prof.py tools`，`--probe` 查本机，`--context "$CTX"` 查生效值 |
| [目录、CSV、DB、trace、归档](references/offline-views.md) | `python scripts/prof.py inspect "$DATA"`，`--deep` 查字段和覆盖，`--view launches` 查执行 |
| [逐核打点 CSV](references/device-artifacts.md) | `python scripts/prof.py inspect "$DIR" --view markers --table`，`--pair START_ID END_ID` 查阶段 Cycle 差。正式耗时另计 |
| [NPUSim 覆盖](tools/tool-npusim/references/metrics.md) | `python scripts/prof.py inspect "$RECORD" --view sim-coverage --table` 按调用查事件和可重算项，区分缺表与空表。`--core 0` 选核 |
| [跨表分组](references/blocks.md) | `python scripts/prof.py inspect "$RUN" --view blocks --group-by 'aiv_simt_instructions>0' --columns 'aiv_time(us)' --brief`，可用 `--where` 筛选 |
| [多次计时](references/samples.md) | `python scripts/prof.py inspect "$CASE"/run* --view samples --label "$ID" --brief` 标记同一用例，`compare "$A" "$B"` 对照证据 |
| [流水与绘图](references/intervals.md) | `python scripts/prof.py inspect "$TRACE" --view intervals --brief`，可加 `--svg "$NEW_SVG"` |
| [进度与成本](references/collection.md#运行进度与历史成本) | `python scripts/prof.py status "$DIR" --wait 30`，`history` 查历史 |

- [msprof](tools/tool-msprof/TOOL.md) 查 Host、通信、BIU、任务链。[按来源选取和求和](tools/tool-msprof/references/timing.md)，全局同名序号随输入范围变化。
- [NPUSim](tools/tool-npusim/TOOL.md) 用于 950 及后续单卡仿真，[按核解析录制库](tools/tool-npusim/references/replay.md)查 VF、队列和 SIMT 访存。旧平台见 msopprof。
- [编译器静态专项](tools/tool-compiler-report/TOOL.md) 仅按用户明确请求开启，顶层 `user_requested_tools: ["compiler-report"]`。

## 计时与报告

- [调用清单](references/collection.md#首采和恢复)　`python scripts/report_contract.py --initialize --inventory-only --context "$CTX" --out "$DIR"`。普通初始化通常还采 BasicInfo。ready 表示可读，reviewed 标明归属复核。
- [正式比较](../ops-perf-acceptance-criteria/references/performance-collection.md)每样本独立启动。单 kernel 用 msopprof 的 `kernel_timing`，任一侧含相依多 kernel 时两侧都用 msprof 的 `invocation_timing`，保持自然顺序和缓存。
- [汇总与复用](references/collection.md#汇总与复用)　`python scripts/profile_report.py --report "$CHILD" --out "$NEW"`。可重复传 `--report`，支持 `--reuse` 或 `--analysis`。
- [流水 A/B 对比](references/pipeline-metrics.md#ab-对比归因)　`python scripts/pipeline_diff.py --baseline "$BASE" --candidate "$CAND" --format text` 对比两份同口径流水记录（NPUSim 950+ CA 指令级仿真、`msopprof` 上板 Pipe/Instr 或 910B/C 仿真、`msprof` 上板 BIU）。
