---
name: tool-msopprof
description: msopprof / msprof op 单算子上板、流水、热点、PMU、计时、旧平台仿真与历史原件读取。
---

# msopprof

`python scripts/prof.py inspect "$DIR" --view pc --table --limit 5` 从 [visualize_data.bin](references/results.md#visualize_databin) 读指令、源码和等待热点。`wait` 只计未发射样本，`Active` 计成功发射样本，均不能直接换算为周期。

- **已有指令热点**　`python tools/tool-msopprof/scripts/msopprof_tools.py blocks "$BIN" --type 4` 读逐 PC 指令、搬运量和采样。3 号块按源码行汇总，15 号块汇总等待原因。字段随采集项变化。
- [逐块负载](../../references/blocks.md)　`python scripts/prof.py inspect "$RUN" --view activity --brief` 列出指令非零的块与负载。`--view blocks` 可联合多表自选分组。另见[多次计时和证据对照](../../references/samples.md)、[流水关系与出图](../../references/intervals.md)。
- **[已有记录](references/timing.md)**　用 `python tools/tool-msopprof/scripts/msopprof_tools.py inspect "$DIR" --launches` 查组内序号、完整 Op Name 和原件。已定位单份 OpBasicInfo 时直接传 CSV 可减少读取。
- **上板**　`msopprof [选项] ./app [参数]` 支持 MSTX 范围、kernel 筛选和重放，或用 `--config` 直载 .o。可查 BasicInfo 计时、七组 PMU、分段统计、核间负载、计算与内存热力图、Cache、Roofline、源码与寄存器热点。
- **[上板流水](references/cli.md#上板流水)**　950 Pipe / Instr 最多采样 6 个物理核组，Instr 每条通路最多 1024 个静态 PC。SIMT 可查 Warp 入口区间、PCSampling 等待样本及 VF 指令数、IPC。另有通算打点和多卡合并。
- **[仿真原件](references/results.md#仿真原件)**　逐核源码和指令周期、同步依赖、UB 冲突、吞吐波形和 Scalar 开销。历史记录带 Warp 与调度器编号时可查逐 Warp 指令。

Ascend 950 及后续平台仿真见 [npusim](../tool-npusim/TOOL.md)。`msopprof simulator`、`TimelineDetail` 和 `--config` 的 `ca` 模式仅用于旧平台仿真或解读历史原件。

[中断残片与区间分析](../../references/pipeline-metrics.md) · [流水选择与缩样](../../references/pipeline.md) · [参数和容量](references/cli.md) · [原件与排障](references/results.md)。诊断可直接使用原生命令和原件，无需 BasicInfo。计时衔接见[设备绑定](../../references/device-context.md)。
