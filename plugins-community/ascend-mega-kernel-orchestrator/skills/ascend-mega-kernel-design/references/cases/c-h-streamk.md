# 比较全程拆分归约与仅拆尾波

**证据范围**　论文与 CATLASS 实现对照

**设计机制**　给整块独占、所有内层迭代分摊与仅在尾波拆归约三种方案分别写所有者。分摊可降低核间有效工作量的量化误差，却会产生跨核部分结果。

**改选依据**　把部分结果的发布、遍历次序、精度与归并纳入关键链；仅拆尾波让主体的完整输出仍能直接写回。

**Stream-K 以归约迭代分摊量化不足的工作**　GPU 原论文跨 32,824 个 GEMM 形状；独立昇腾 CATLASS 37_streamk_matmul 例讨论尾轮切分。GPU 论文在全部内层迭代上分摊工作，缓解整输出块分配的量化效应。昇腾案例只在尾轮切 K，从而让整主体块保有局部结果。可分别构造整块独占、全切和只切尾部。GPU 的测试范围与速度不能迁移为昇腾数据。额外部分结果、锁/归并、精度和非满波的实际代价应在自己的合同内重算。

**原始出处**　[Stream-K 论文](https://arxiv.org/abs/2301.03598v1) · [CATLASS 矩阵乘优化实践](https://catlass.readthedocs.io/zh-cn/latest/1_Practice/others/matmul_kernels_optimization/)

**关联方法**　[只在有紧凑、合法的部分结果时跨核切内部轴](../methods/parallelism/reduction-split.md) · [仅把压住最后一波的工作拆给空闲核](../methods/parallelism/split-tail.md)
