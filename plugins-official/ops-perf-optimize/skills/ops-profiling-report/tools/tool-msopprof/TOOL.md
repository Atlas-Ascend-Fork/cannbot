---
name: tool-msopprof
description: msopprof / msprof op 单算子上板、流水、热点、PMU、计时、旧平台仿真与历史原件读取。
---

# msopprof

上板用 `msopprof [选项] ./app [参数]`，支持 MSTX 范围、kernel 筛选与重放。也可用 `--config` 直载 .o。

**Ascend 950 及后续平台的新仿真只用 [npusim](../tool-npusim/TOOL.md)**。`msopprof simulator`、`TimelineDetail` 和 `--config` 的 `ca` 模式仅用于旧平台仿真或解读历史原件。

- **上板**　BasicInfo 计时，七组 PMU、分段统计、核间负载、计算与内存热力图、Cache、Roofline、源码与寄存器热点。
- **[上板流水](references/cli.md#上板流水)**　950 Pipe / Instr 最多采样 6 个物理核组，Instr 每条通路最多 1024 个静态 PC。SIMT 可查 Warp 入口区间、PCSampling 等待样本及 VF 指令数、IPC。另有通算打点和多卡合并。
- **[仿真原件](references/results.md#仿真原件)**　逐核源码和指令周期、同步依赖、UB 冲突、吞吐波形和 Scalar 开销。历史记录带 Warp 与调度器编号时可查逐 Warp 指令。

[流水选择与缩样](../../references/pipeline.md) · [参数和容量](references/cli.md) · [原件与排障](references/results.md)。诊断可直接使用原生命令和原件，无需 BasicInfo。计时衔接见[设备绑定](../../references/device-context.md)。
