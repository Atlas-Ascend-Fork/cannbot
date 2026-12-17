# 按有效行保留尾部通知，并为相邻块提前发射

**对象与条件**　CANN FlashAttentionLite 性能故事，固定提交中 Ascend 950PR，单 batch 单头、S=131072、D=128、因果注意力。

**实现与观察**　故事按版本分别改变 buffer 数量、预发射时序与向量后处理。作者针对长序列公布约 58,697、24,256、15,120、10,619 µs 的版本成绩；角色、核数和每阶段改动应随对应版本读取。尾部有 AIV 无有效行仍要参加同步；无效 key 必须在指数归一化前排除。

**替代与失效条件**　与整块串行相比，只有下一块输入已就绪且不复用尚有读者的 buffer 时才可提前发射。尾块要分别列有效行、合法读写地址和协议参与者。若约定两侧都要通知，零有效行的一侧仍发本代通知。长序列下的调度次序依赖充足块数。一次融合的向量计算、布局转换和 UB 读写减少是共同变化。短序列只有一块时依然要处理跨单元就绪，但没有下一块计算可掩盖。

**证据范围**　作者案例的条件测量和实现说明；跨场景成本与编译支持待证。 [性能故事与版本对照](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/flash_attn_lite_story/README.md#L180) · [AIC 发射循环](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/flash_attn_lite_story/src/v11/kernel/falite_kernel_aic.h#L283)

**关联方法**　[从消费者反推生产覆盖区](../methods/decomposition/consumer-coverage.md) · [按最后一次读取确定各对象需要的 buffer 数量](../methods/memory/buffer-lifetime.md) · [把局部发布和最终释放分成两个事件](../methods/synchronization/partial-publication.md) · [移动格式转换到能够摊销它的边界](../methods/memory/layout-conversion.md) · [用零有效工作验证尾部生命周期](../methods/synchronization/empty-participants.md)

**交接选型。** [核对单侧有效尾块与两侧参与的同步](../methods/parallelism/heterogeneous-roles.md)
