# 局部冗余计算与全局进展

Merrill、Garland 的 GPU 前缀扫描将块状态标成尚未发布、本块摘要或完整前缀，后继块向前合并已知片段，核心输入输出流量约一次读一次写，另计状态。比较单次启动内按就绪情况向前合并与多启动分级扫描。估算已发布状态的附加访问、最长回溯和跨启动中间读写。浮点重结合及非驻留生产者可能使迁移失效，单向等待必须有进展保证。作者报告 GPU 上吞吐接近拷贝；对 Ascend 没有本地测量。

[NVIDIA Decoupled Look-back 论文](https://research.nvidia.com/index.php/publication/2016-03_single-pass-parallel-prefix-scan-decoupled-look-back)

**关联方法**　[以局部重算绕开全局等待](../methods/synchronization/forward-progress.md)
