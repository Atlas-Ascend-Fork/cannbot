# 转置打分面板按逻辑查询行双向交接

**证据范围**　固定版本 DSL 源码，API 文档

**设计机制**　对逻辑行 q 的归约要覆盖全部有效 k。把每个消费者的逻辑轴映射到累加器的物理坐标。例如 S[k,q]=KQᵀ 的物理 N 是 q，沿 N 切给两个 AIV 时每侧保留自己的完整查询行；若值乘积按 [q,d] 输出，交给后处理时沿物理 M 切同一逻辑轴。跨 key tile 的部分统计量仍须按同一行合并。

**改选依据**　V→C 时两个 AIV 在各自私有 UB 产生概率行，写入同一代 L1 面板的不重叠区间，标明首次 Cube 读需要哪几块、谁发布就绪、末次读取后谁收到可复用通知。若 R 行按两侧前后分配，各有 ⌈R/2⌉ 与 ⌊R/2⌋ 行。R=1 时第二侧无数据，逐个事件核对空侧是否仍欠一次通知。固定双侧就绪时补空片就绪；只有回收要求双侧通知时，只在回收环节补齐。可变参与者协议须两端同意。

**来源记录**　两段证据来自不同的实现。QuantBlockSparseAttn 的 K×Qᵀ 结果沿 L0C 的 N 分给向量侧，PV 结果沿 M 分；另一个 FlashAttention 实现按 `part_id=self.subblock_idx` 将两侧概率行写入 L1 并记录尾部有效行数。底层 Ascend C `asc_copy_ub2l1` 文档在 950PR/950DT 上规定 AIV 的 MTE3、MIX 1:2、连续搬运地址及长度的 32 B 约束。这是该通路的版本条件。代码未提供两种参与人数的独立耗时消融。

**原始出处**　[打分布局与 N 分片](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/samples/attention/quant_block_sparse_attn/quant_block_sparse_attn.py#L194-L215) · [PV 的 M 分片](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/samples/attention/quant_block_sparse_attn/quant_block_sparse_attn.py#L267-L275) · [P 写入](https://github.com/hicann/cannbot-dsl/blob/5e5f849caddfe4de1de39b7477b4c0dede5b75b9/samples/attention/flash_attn/flash_attn.py#L1185-L1193) · [尾部有效行数](https://github.com/hicann/cannbot-dsl/blob/5e5f849caddfe4de1de39b7477b4c0dede5b75b9/samples/attention/flash_attn/flash_attn.py#L1958-L1959) · [Cube 消费面板](https://github.com/hicann/cannbot-dsl/blob/5e5f849caddfe4de1de39b7477b4c0dede5b75b9/samples/attention/flash_attn/flash_attn.py#L2032-L2054) · [Ascend C API 约束，查阅于 2026-12-08](https://asc.gitcode.com/api/SIMD-API/c_api/vector_datamove/asc_copy_ub2l1.html)

**关联方法**　[为异构核组择定相同分片或按阶段分工](../methods/parallelism/heterogeneous-roles.md)
