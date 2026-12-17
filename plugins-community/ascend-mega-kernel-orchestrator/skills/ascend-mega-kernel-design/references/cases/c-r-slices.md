# 按输出轴切换以消除局部结果的通信

沿输出行切分，各组可独占行内完整归约与最终写回；沿规约轴切分，会产生同一输出的多个 partial。将两案都推到最终结果，对比局部结果的写读与收齐、共同输入的重复读取，以及最忙组承担的有效输出。独立输出行少时，拆规约带来的并行度可能抵消合并。迁移到 Ascend 时按真实核组的可见域判断哪些操作数可共享，私有 UB 的多个副本要分别计入。

**证据范围**　FlashAttention-2 §3.3 在 GPU 线程块内对照切 K/V 与切 Q，后一方案由各 warp 独占输出。论文报告的整核加速还包含其他变化，未提供该项对目标 NPU 的单独加速。

[FlashAttention-2 论文第 9 页](https://tridao.me/publications/flash2/flash2.pdf#page=9)

**关联方法**　[由容量反解应驻留的对象](../methods/memory/residency.md) · [交换独占输出与拆分内部轴](../methods/parallelism/work-decomposition.md)
