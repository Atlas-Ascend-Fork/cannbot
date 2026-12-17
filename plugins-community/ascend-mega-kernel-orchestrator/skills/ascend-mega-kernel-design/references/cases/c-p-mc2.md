# 按通信与计算的依赖方向选择首尾块

**对象与条件**　CANN Community Edition 9.0 指南，AllGatherMatmul 与 MatmulAllReduce 实例；MatmulAllReduce 的分块建议有指定产品和负载范围。

**实现与观察**　AllGather→Matmul 可先使用已到达的本卡数据，给首个远端块的通信制造重叠；依赖反转，如 Matmul→AllReduce，可安排本地运算填充另一端的空档。文档对计算偏慢和通信偏慢分别讨论缩短尾部通信和提前首批发送。

**替代与失效条件**　比较等长切分与首尾缩块。小块可缩短首发、末次排空，同时会增加消息启动和补齐。每个参与者都要给出一致的收发次序、数据区域及目的端可见点。若只能整批获知完成，则局部先到的远端数据还不能交给消费者，退回整批发布并重算重叠。

**证据范围**　上述 MC² 时序与负载条件来自官方指南。CANN 9.1 的 Iterate 重载另有芯片支持矩阵。特定版本与封装可表达的组合随来源登记，应用到新算子要另行验证其分片可见范围并定价。 [本地优先的调度](https://www.hiascend.com/doc_center/source/en/CANNCommunityEdition/900/programug/Ascendcopdevg/atlas_ascendc_10_10034.html) · [切块实践](https://www.hiascend.com/doc_center/source/en/CANNCommunityEdition/900/programug/Ascendcopdevg/atlas_ascendc_best_practices_10_0043.html) · [9.1 Iterate 支持表](https://www.hiascend.com/en-sg/document/detail/en/CANNCommunityEdition/910/API/ascendcopapi/docs/en/api/SIMD-API/advanced_api/hccl_communication/HCCL-Kernel/Iterate-99.md)

**关联方法**　[从等待点反推可以先发的独立工作](../methods/scheduling/ready-work.md) · [分别定义通信发出、完成和下游可消费](../methods/synchronization/communication-completion.md) · [按方向调整通信与计算的首尾切块](../methods/tiling/asymmetric-chunks.md) · [把只有输入依赖的重活移出最晚到达的链](../methods/scheduling/hoist-independent-work.md) · [用有限波次推导最优流水深度](../methods/scheduling/pipeline-depth.md)
