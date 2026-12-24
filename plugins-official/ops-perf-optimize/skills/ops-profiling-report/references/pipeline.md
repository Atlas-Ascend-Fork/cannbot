# 上板流水与单卡仿真

上板流水可以看目标组件实际的时间掩盖，CA 仿真可细查指令依赖、同步与等待。已有 [trace 或数据库](pipeline-metrics.md)可直接计算覆盖范围和重叠比例。插桩和仿真可能耗时数分钟，或受静态 PC 上限、内存和磁盘限制。

## 选样与减核

上板插桩与仿真都可能耗尽内存、磁盘，或长时间没有结果。从原始测量中选一条能代表关键分支的用例，先估算输入、输出、workspace、重放备份与每核迭代。优先在专用副本上用一次目标调用、最少相关通路和足以暴露问题的小样。观察耗时、内存和产物增长，再决定是否扩大。

| 问题 | 微缩时保持 |
|---|---|
| Vector、SIMT | dtype、布局、选键、步长和对齐、标签或掩码分布、尾 Warp |
| Cube | tile 形状与搬运路径，足够多的 K 循环以观察填充、稳态和收尾 |
| MIX | AIC/AIV 配比、完整生产消费组、依赖与全核同步，保留参与和等待两种角色 |

在 host 分块前限制核配额，或用诊断 runner 重算每核分片、尾块、动态 UB、workspace 和实际 blockDim。只改启动数可能漏算或死锁。核数降低也可能增加单核循环。核对原例与小样的分派、设备机器码、每核工作、必要的别名和同步，重新生成输入和 Golden。关键特征丢失就调整样本或限定结论。微缩不能证明原尺寸带宽、全核负载或正式性能。

## 采集和解读

- 上板用 [msopprof](../tools/tool-msopprof/references/cli.md#上板流水) 的 PipeTimeline 看重叠，必要时另采 InstrTimeline 定位 PC。MIX 优先查 [msprof BIU](../tools/tool-msprof/references/data.md) 的共同时间戳。统计型 PMU 和独立的 Warp 入口记录无法证明多通路同时活跃。
- 950 及后续新仿真只用 [NPUSim](../tools/tool-npusim/TOOL.md)。910B/C 等旧平台用 [msopprof simulator](../tools/tool-msopprof/references/cli.md#旧平台仿真与历史原件)，按工程选择 sim 构建及对应模型库。记录启动、采集、解析三种核范围。
- [计算区间](pipeline-metrics.md)时，Cube 看 MTE2/MTE1/CUBE/FIXP/Scalar，Vector 看 MTE2/Vector/MTE3/Scalar，MIX 看同组 Cube 与两条 Vector 的重叠和等待。只在同次执行的共同时钟上计算。跨通道起点不明时，分别报告核内结果与模型结论。
- 无结果时查目标 launch、采样范围、内存快照、PC 上限、丢点和超时日志。即使小样已打印 Golden 通过，板上采集退出与导出也可能再耗数分钟。[采集进展](collection.md#运行进度与历史成本)可查看进程、日志和文件变化。已有原件可补解析，也可按缺口缩小规格、调整通路或用保真的小样仿真。失败信息和实际覆盖范围能帮助区分实测、推断与未知。

微缩实验的适用范围取决于原例与小样保留的特征、观测区间和未覆盖项。[正式验收](../../ops-perf-acceptance-criteria/references/performance-collection.md)使用原规格、原始比较器和独立板上计时。
