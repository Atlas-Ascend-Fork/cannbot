# 矩阵算力、结果导出和写带宽可分别主导

**证据范围**　作者基准报告

**设计机制**　对有矩阵乘的每个阶段，分别算物理计算、累加器导出和最终存储的服务需求，按结果宽度、类型和复用次数计字节，再看哪些可重叠。

**改选依据**　同一硬件的另一种矩阵形状可能已由不同通路限速。跨设备比较须重取相应能力参数。

**DeepGEMM 按导出与写带宽解释不同矩阵核**　950DT，冷 L2；独立记录大型 GEMM、MQA logits 与 HC prenorm 的基准，计时口径沿用原表。大型 BF16 [4096,7168,16384] 在作者报告中接近峰值算力；MQA logits 的 FIX 利用率约 99%，HC prenorm 接近 HBM 写入上限。矩阵计算的存在不足以判定哪个通路制约整体。这些是不同工作负载，并非只修改一个旋钮的消融。按实际输出维度和 dtype 对导出定价，950PR 的带宽与实现需另查。

**原始出处**　[DeepGEMM-Ascend 性能数据](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/README.md#performance)

**关联方法**　[窄收缩先核算填充再分配异构算力](../methods/parallelism/narrow-contraction.md) · [由累加器最后读者决定后处理所处通路](../methods/memory/accumulator-handoff.md) · [沿线性计算移动量化缩放或补偿](../methods/algebra/quantization-compensation.md)
