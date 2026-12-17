# 只枚举三角有效域并选择调度计划的生成位置

**证据范围**　版本化开发文档与示意

**设计机制**　把三角形等不规则有效域中的 tile 紧凑编号，再把编号分给执行组。对非方形 tile 可按宏块枚举，并单独推导边缘判断。与对完整矩形分工后跳过无效 tile 比较，每组只统计实际工作。

**改选依据**　可在设备端从编号计算坐标，或在提交前生成计划再传输。先查哪一侧已知实际有效域。估算定位算术、计划生成/传输、重复表项和最忙组时间，避免为同一组的连续 tile 多次存相同描述。

**来源记录**　CUTLASS 4.2.1 的 grouped Rank2K 与 grouped GEMM 示例将四个 2×2 块的下三角问题分给八个 threadblock，在专用映射中紧凑枚举有效域，以宏块和边缘判断支持非方形 tile。还提供设备端定位及 Host 预计算后传输两种模式。GPU warp 指令及性能数据仅适用于来源环境。

**原始出处**　[CUTLASS 分组调度器](https://docs.nvidia.com/cutlass/4.2.1/media/docs/cpp/grouped_scheduler.html)

**关联方法**　[把部署阶段或负载分布翻译为真实分派谓词](../methods/decomposition/dispatch-predicate.md) · [用有效任务的紧凑编号替代密铺后退出](../methods/parallelism/compact-grid.md)
