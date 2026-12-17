# 两侧 AIV 分别给矩阵乘供数与接收后处理

**证据范围**　固定内核源码

**设计机制**　在同一个 1C2V 组内，沿 V→C、C→V 两条独立数据边分别指派供数与后处理。写明数据写到 L1、私有 UB 或 GM 的哪处，收到就绪事件的核可能读取 GM，也可能直接从自己的 UB 取数。

**改选依据**　对相邻阶段核对实际已就绪的工作。省掉一份面板 buffer 可为提前归并腾空间，但可能减少在途面板数，须追踪复用时刻。

**DeepGEMM MegaMoE 的两类 AIV 职责**　异构核组由 AIC 与配对 AIV 执行，含低延迟及流式分支。在同一个 1C2V 核组，routed 权重的 V→C 边由 V0 将 FP4 转为 FP8 NZ、写 L1B 并发布；Cube 按这一路的 ready 搬入 L0B。Linear1 的 C→V 边由 FixPipe 定向写 V1 的 UB，V1 处理 SwiGLU 和量化。Linear2 写 GM 后也通知 V1，此时事件表明结果已就绪，物理数据目的地是 GM。流式分支让部分 NZ 面板只保留一份 buffer，为提前 combine 留出空间。字段和所有权来自代码；不能单凭 buffer 数量判断路线胜负。其他题目须核对本机的配比、UB 使用权限和变长任务造成的不均。

**原始出处**　[供权重的 V0](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/mega_moe.hpp#L462-L479) · [两个 Linear 的写出目的地](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/mega_moe.hpp#L679-L697) · [角色分派](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/mega_moe.hpp#L1270-L1292) · [DeepGEMM-Ascend 的 mega_moe.hpp](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/mega_moe.hpp)

不同流水分支中的资源分配　[MegaMoE 的角色与缓冲](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/mega_moe.hpp#L399-L417) · [实际流水分支](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/mega_moe.hpp#L1207-L1291)

**关联方法**　[为异构核组择定相同分片或按阶段分工](../methods/parallelism/heterogeneous-roles.md)
