# 联合选择供数请求、导出分工与交错发射

**从首版排布到发射顺序。** 先用逻辑块 k、k+1 画出稀疏 KV 搬入、QK、在线归一化、PV 和输出累加的依赖与 buffer 寿命。在等待当前块归一化时插入下一块 QK，前提是它的输入已到、两个得分块可以同时保存，而且不会覆盖当前块稍后还要消费的数据。把两个在途块画到同一组真实核上后，再考虑队列是否取得足够提前量。若第二块因地址未产生或 buffer 容量不足而不能前发，应退回到原骨架，重新估计共享读、在途深度或交接位置。[共享头数与早期容量估计](c-h-flash-heads.md)

**对象与条件**　DeepSeek FlashMLA 的 Ascend 950 稀疏 MLA prefill 深度解析，示例 d=512、每组 64 个查询头。

**实现与观察**　先按核组列出当前块交给 Vector 后，哪些下块输入已就绪。将下一块独立矩阵任务穿插其间，与按块顺序排布对照，同时核算供数与 FIX 导出通路争用。针对每 AIV 可在途的请求限制，将两段 token 组织进一个 strided copy；按 token 相邻存储负载与 scale，减少小请求。源连续但目的跨步时实测无法合并，采取 GM→UB→转换→L1。另有条件重标路径，由生成条件的向量端向消费条件的多个单元发布同一判定。

**替代与失效条件**　作者曾考虑留一个 AIV 给其他计算或通信。对其 950 负载，单 AIV 的 MTE2 在途请求上限是 16；在 decoding 微基准中单侧反量化供不上 Cube。另按单侧 FixPipe 128 B/cycle、每组 64 个查询头推导，KV tile 需大于 73.14 才有机会隐藏出数，增大 tile 又挤占 UB。因此该例选双侧共同承担取数、反量化与处理结果。由一侧改两侧时分别核算两份私有 UB 的活跃集、最忙 AIV 的服务量及共享导出字节。若另一侧已有可提前的独立任务，也要计其被推迟的关键时间。这些是适用该形状的约束和部分微基准，整核单双侧加速比未单独测出。条件重标的安全跨度须按具体公式与精度重新验证。[作者的配比论证](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L113-L123)

**证据范围**　作者设计分析、微基准和发射顺序；本题真实发射窗口未测。 [原始设计及队列、布局、同步、流水](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md)

数据路径、硬件约束与发射顺序　[FlashMLA 搬运和核配比](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L113-L189) · [FlashMLA 发射顺序](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L139-L189) · [FlashMLA 硬件约束分析](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L103-L189) · [原例的依赖与发射顺序](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L139-L156)

**关联方法**　[从等待点反推可以先发的独立工作](../methods/scheduling/ready-work.md) · [移动格式转换到能够摊销它的边界](../methods/memory/layout-conversion.md) · [把在途请求上限加入供数候选](../methods/performance/inflight-requests.md) · [检查微观冲突是否足以推翻模板](../methods/performance/bank-contention.md) · [只有满足同一数值不变量时才推迟昂贵的归一化](../methods/algebra/deferred-normalization.md)

**交接选型。** [为异构核组择定相同分片或按阶段分工](../methods/parallelism/heterogeneous-roles.md)
