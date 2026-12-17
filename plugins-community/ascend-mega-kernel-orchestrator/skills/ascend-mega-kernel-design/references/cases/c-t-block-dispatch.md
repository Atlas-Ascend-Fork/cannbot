# 有限候选与最慢组剪枝

**证据范围**　固定提交的 Host 选择器与布局说明

Block Attention Prepare 的 Mix 在固定 T/D/S 候选里考察有效工作。先过滤会加大最忙组 token 工作量的 T 合并，再对两次矩阵工作与两侧容量计算准入。Vector 按 D tile 数和循环次数分别给 Q、O、V 配一或两份，扣除暂存后再看能缓存几行 V。源码找到可行解即返回，不能把返回顺序当作最优性证明。[Vector 操作数和余量](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/block_attn_res_story/block_attn_res_recipes/include/tiling/block_attn_res_prepare_tiling.h#L28) · [Mix 的有限候选与剪枝](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/block_attn_res_story/block_attn_res_recipes/include/tiling/block_attn_res_prepare_tiling.h#L138)

Grouped W4A8 的小 N 分支同时考虑每核连续传输和尾轮，scale 可取独立的 4096 K 窗口供多个 kL1 复用。该样例中对目标带宽通路的 sector 假设只在对应 SKU 与布局采用。[scale 窗口](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/grouped_matmul_story/docs/weight_quant_grouped_matmul_mxfp8fp4_performance.md#L144) · [分核及尾轮](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/grouped_matmul_story/docs/weight_quant_grouped_matmul_mxfp8fp4_performance.md#L163)

固定形状的 SIMT Histogram（FP32 一百万项、100 bins）从 float4 读宽获得较少 load 指令，但耗时 255.8→258.7 µs。另一组固定 512 线程/block 的扫描给出 GridDim=16/32/64 的 69.9/40.5/46.1 µs。逻辑 block 数和物理核数分别记，源数据分布和冲突概率改变时重新评估。[读宽的反例](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/simt_histogram_story/README.md#L275) · [网格扫描](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/simt_histogram_story/README.md#L313)

通用尺寸筛选的另一种实现　[通用 GEMM 启发式](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristics.hpp#L413-L476)

**关联方法**　[由真实输出和最慢角色选择分核](../methods/tiling/core-work.md) · [逐层绑定输出、传输、运算与交接块](../methods/tiling/tile-hierarchy.md) · [按物理跨度和请求批次定价](../methods/tiling/transfer-transactions.md) · [用具体负载与边界复判固定配置](../methods/tiling/boundary-validation.md)
