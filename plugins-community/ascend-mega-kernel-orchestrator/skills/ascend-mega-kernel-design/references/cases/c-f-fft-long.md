# 将长卷积分解为小矩阵变换与重排

**证据范围**　作者论文及开源实现

**来源与观察**　FlashFFTConv 研究长卷积经 FFT 降低算术复杂度的路线。GPU 上不同变换级之间的 I/O 与矩阵单元利用率影响收益。作者把 FFT 分解成小矩阵乘、置换及 twiddle 相位乘，使部分阶段能融合。

**对手与变化**　保持同一长卷积的边界和数值契约，比较逐级执行正逆 FFT 与将子变换映射成小矩阵乘。改变分解层数时逐项计算乘加、级间转排和 I/O，核对哪些转排可在相邻阶段所需读写中完成。

**解释和适用边界**　精确 FFT 卷积与论文另列的稀疏近似变体应区分。对 NPU 重新验证复数表示、填充、布局和单元利用率；对短卷积不直接套用作者 GPU 的最优区间。

**原始出处**　[长卷积的变换分解](https://arxiv.org/abs/2311.05908) · [变换层的融合实现](https://github.com/HazyResearch/flash-fft-conv)

**关联方法**　[将长变换分解成规则小变换和数据重排](../methods/algebra/transform-factorization.md) · [按输出支持域选择直接、虚拟面板或变换域](../methods/decomposition/output-support.md)
