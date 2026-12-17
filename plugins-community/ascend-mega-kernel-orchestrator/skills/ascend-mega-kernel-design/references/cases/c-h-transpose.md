# 按同一指令的地址映射选择片上行步幅

**证据范围**　作者仿真与开发样例

**设计机制**　为转置的一次并行读或写列出各 lane 的物理地址。根据元素宽度、bank/subbank 映射估算冲突，枚举原步幅与少量 padding、替代布局。

**改选依据**　padding 随在途行数与副本累积，可能降低容量上限。采用模拟的单指令周期估算整核时还要测算其暴露在关键路径的比例。

**RoPE ND2NZ 与 SIMT 转置的片上步幅**　9589 的 npusim BF16 RoPE/ND2NZ 组合；补充参考为 950PR/DT SIMT 转置 Case 5/6。前者在私有 UB 将 stride 96 改为 97，作者报告 scatter store 平均约 56.93→10.05 周期，业务 VF 约 993→905 周期。后者按特定 lane/元素宽度将行 32 列改 34 列，分散 subbank 访问。不同地址映射下需要重新推导 padding。仿真指令周期与实际整核时延是两种证据；目标缓冲增加多少行/份，应按同时活跃量核算。

**原始出处**　[CANN BF16 RoPE ND2NZ 示例](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/vf_data_transform_story/vf_data_transform_tutorials/bf16_rope_nd2nz/README.md#L103) · [asc-devkit 矩阵转置实践](https://gitcode.com/cann/asc-devkit/tree/master/examples/03_simt_api/03_best_practices/00_memory_optimizations/matrix_transpose_practice)

**关联方法**　[由同次访问的地址映射选择片上步幅](../methods/memory/bank-stride.md) · [让上游直接生成下游的消费布局](../methods/memory/producer-layout.md)
