# 按数据可见和异步末读交接 buffer

**对象与条件**　异步搬运写入一份 buffer，矩阵单元稍后从中读取。追踪同一物理区域在相邻代次之间的所有权。

**实现与观察**　分别标出搬运发出、所需区域写入完成、读者域可见、异步矩阵单元物理末读。发布只授权相应读者消费指定代次与区域。下代最早覆写点取所有实际读者的末读，随后归还写者。可比较整面板发布与分区发布，增加通知时计回同步和在途 buffer。

**替代与失效条件**　普通参与者全部到达时，数据仍可能在传输。异步矩阵任务发出后，操作数仍可能被硬件读取。过早释放会覆盖旧代，延迟释放又会阻塞下代。目标平台需分别提供完成、可见、末读和参与范围的保证。

**证据范围**　NVIDIA CUTLASS 4.8.1 CUDA DSL 的 TMA、UMMA 及异步线程流水说明使用 acquire、commit、wait、release 表达各方协议。TMA 的传输完成包含预期字节计数。这些接口和时序属于来源平台，现有材料没有目标 NPU 性能数字。 [流水类型和物理读写者](https://docs.nvidia.com/cutlass/4.8.1/media/docs/pythonDSL/ts_general/ts_pipelines.html) · [CUTLASS 原语](https://docs.nvidia.com/cutlass/4.4.1/media/docs/cpp/pipeline.html)

可迁移生产消费角色与依赖关系，具体指令和吞吐受目标设备限制。　[CUTLASS](https://docs.nvidia.com/cutlass/4.2.1/media/docs/cpp/efficient_gemm.html) · [CUTLASS 实现](https://github.com/NVIDIA/cutlass/blob/main/include/cutlass/gemm/kernel/sm100_gemm_tma_warpspecialized_mma_transform.hpp)

**关联方法**　[按最后一次读取确定各对象需要的 buffer 数量](../methods/memory/buffer-lifetime.md) · [把局部发布和最终释放分成两个事件](../methods/synchronization/partial-publication.md) · [分别定义通信发出、完成和下游可消费](../methods/synchronization/communication-completion.md) · [用零有效工作验证尾部生命周期](../methods/synchronization/empty-participants.md) · [让共享的物理操作数跨两个消费者保活](../methods/memory/shared-operand.md) · [用有限波次推导最优流水深度](../methods/scheduling/pipeline-depth.md)
