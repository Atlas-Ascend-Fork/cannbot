# 独立累加链的发射窗口与阶段完成屏障

**证据范围**　作者逐版性能故事

**设计机制**　同一行拆多条独立累加链可缓解串行等待，多个独立行也可交错发射。记录最终归并、活跃寄存器、溢出、下一阶段实际就绪点。两种改动填的是同一窗口时应单独和合并定价。

**改选依据**　将执行单元可异步接受下一任务的时刻，与要求本阶段全部完成的排空/等待边界区分。若预取仍要等后者，增加第二份 buffer 只能解除覆盖风险；需要独立可发射的搬运以及硬件允许的在途路径才有实际重叠。

**来源记录**　CANN RegBase softmax 作者在 950PR、FP32 [256,2048] 上对照了行内拆链与跨行交错，两者叠加可能退化。另一次预取与双缓冲的改动将 7.747 µs 降至 7.689 µs；原文归因为该实现的 VF 调用屏障限制重叠。数值对应整项改动，未独立测得拆链或屏障的影响。

**原始出处**　[CANN Softmax RegBase 示例](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/softmax_regbase_story/README.md#L97)

同一空档的优化对照　[Softmax RegBase](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/softmax_regbase_story/README.md#L128)

**关联方法**　[在行内多累加链和跨行交错之间选择](../methods/scheduling/vector-accumulators.md)
