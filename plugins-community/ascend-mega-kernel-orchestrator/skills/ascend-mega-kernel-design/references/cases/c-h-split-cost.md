# 按有限波次和部分结果的读写选择分片

**证据范围**　固定提交的启发式模型

**设计机制**　从允许的对齐和最少有效工作量枚举整数分片数。为每个分片记录部分结果的表示、按有效范围分派的最多波次、最终合并顺序。

**改选依据**　累加的可重复性可能约束分区是否可随 batch 改动。携带参照值等附加信息时重算部分结果字节。

**Mega Gate 用有限波次和部分结果读写选择分片**　DeepGEMM-Ascend Mega Gate 的 K 分片选择器，分片有对齐与最少有效工作约束。候选在整数分片数上变化，FP32 partial 写入和合并读回进入定价。有限波次影响最忙核工作量；某模式固定不依 batch 变化的分区以保持累加次序。源码说明哪些量进入作者选择器，未证明其代价常量适用于另一代硬件。若 partial 还需携带统计参照或顺序元数据，必须更换 partial 大小和归并公式。

**原始出处**　[DeepGEMM-Ascend 的 heuristic_mega_gate.hpp](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristic_mega_gate.hpp#L8-L93)

划分与收齐的实现　[CATLASS 分段结果合成](https://catlass.readthedocs.io/zh-cn/latest/2_Design/04_contrib/00_XAttention/04_fd_kernel/) · [CATLASS 950 FAI 优化](https://catlass.readthedocs.io/zh-cn/latest/1_Practice/others/FA_kernel_optimization/)

**关联方法**　[只在有紧凑、合法的部分结果时跨核切内部轴](../methods/parallelism/reduction-split.md)
