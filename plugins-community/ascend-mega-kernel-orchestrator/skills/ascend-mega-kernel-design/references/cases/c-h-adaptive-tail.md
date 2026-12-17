# 滑窗调度只细分未铺满的尾波

**证据范围**　作者实现说明与成对测量

**设计机制**　主循环保留原来的输出 tile。独立输出不足一波时，只沿输出轴细分剩余 tile，各写唯一地址。若改切归约轴，另付部分结果与合并开销。

**改选依据**　比较减掉的尾波时间与细分后降低的单块搬运效率。主体也不满或数据布局改变时，重新按分布估价。

**CATLASS 滑窗调度只再切剩余块**　对照两个 basic_matmul 调度器，FP16 A/B、FP32 C，L1 [256,256,128]、L0 [256,256,64]。文档浮动版，2026-12-06。主体按滑窗遍历。剩余块不足铺满核时，进一步细分这部分输出；文档示意 20 核最后 9 块改为 18。M/N/K=2208/2048/1024 时 swizzle 38.15→ASWT 30.51 µs，但 1024/1024/1024 为 14.95→15.08 µs。案例对等 tile 规格下的调度器作对比。收益对形状敏感；尾部切输出与切归约需区分，后者还需 partial 合并。文档表中的测试 SKU 未在该表明确。

**原始出处**　[CATLASS 滑窗调度设计](https://catlass.readthedocs.io/en/latest/2_Design/01_kernel_design/05_aswt/)

**关联方法**　[先切彼此独立的公开输出并确定唯一写者](../methods/parallelism/output-ownership.md) · [仅把压住最后一波的工作拆给空闲核](../methods/parallelism/split-tail.md) · [改变并行任务次序以缩短共享对象复用距离](../methods/scheduling/traversal-order.md) · [用有效任务的紧凑编号替代密铺后退出](../methods/parallelism/compact-grid.md)
