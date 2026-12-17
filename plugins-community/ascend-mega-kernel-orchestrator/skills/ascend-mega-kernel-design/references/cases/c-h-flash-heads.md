# 合并共享输入的查询头直到累加器容量成为约束

**证据范围**　作者设计说明与周期估算

**一次可以复核的方向判断。** 作者示例取 d=512、topk=512、32 AIC、1.65 GHz、每 AIC 每周期 4096 FMA 和全片 L2 5 TB/s，假定每组 KV 只读一次。每核处理 32 个共享头时，Cube 与 L2 分别约 4096 和 6229 周期；64 头时约 8192 和 6921 周期。在后者的假设中，若 Cube 仍能接近峰值，L2 只达到给定带宽的 6921/8192≈84.5% 以下就会重新成为两项中较慢的一项。这里的比例是用作者数字推导的翻转条件。128 头的 FP32 输出累加器单独就要 256 KiB，又需考虑放置与重缩放。相同方法可先估共享读的必要程度，再判断额外容量是否可负担。[作者计算式、周期开销与容量讨论](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L68-L100)

**设计机制**　在查询头确实读取相同 KV 集合时，让一组同时处理多个头，分摊稀疏搬入与反量化；按同时在途的得分、输出累加器和副本计容量。

**改选依据**　头集合、页命中、稀疏请求的在途上限和有效填充会改变最优头数。

**FlashMLA 稀疏 prefill 的共享头数与容量**　Ascend 稀疏注意力 prefill；固定同一次 KV 选择集合，核组的查询头数在 32、64、128 间比较。扩大一组处理的 Q 头数，共享 KV 搬入与反量化，作者估算的 Cube/L2 周期比例随之改变。再扩大到 128 头时，累加器活跃容量限制候选。稀疏读取的请求在途数也制约供数。将增益归到同数据复用的机会，只能在读者确实查询同一集合时迁移。不同分组、硬件或返回中间态会改变填充与容量，本记录无通用最优头数。

**原始出处**　[FlashMLA 的 Ascend Prefill 实现分析](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L67-L189)

形状与核组选择的不同范围　[FlashMLA 形状分析](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L67-L138) · [FlashMLA 的形状选择](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L67-L113)

**关联方法**　[窄收缩先核算填充再分配异构算力](../methods/parallelism/narrow-contraction.md) · [按需生成、一次共享或上游预排矩阵面板](../methods/memory/panel-packing.md)
