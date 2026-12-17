# 卷积的虚拟展开、隐式与变换路线

**证据范围**　库作者的算法与参数说明

**来源与观察**　NVIDIA 卷积性能指南列出隐式 GEMM 和变换域算法。相同卷积公式能从输出坐标取邻域，或边取数边构造规则矩阵操作数。

**对手与变化**　直接式、显式 im2col、隐式面板和变换域之间可比较实际落 GM 的临时量、边带重复、补齐、变换次数及可预处理的权重。

**解释和适用边界**　密集规则支持域更有利于矩阵化。stride/dilation 会改变覆盖与访存，任意稀疏支持域不能默认沿用相同供数方式；GPU 指南中的实测不能直接用于 NPU 选阈值。

**原始出处**　[隐式矩阵乘与变换域卷积](https://docs.nvidia.com/deeplearning/performance/dl-performance-convolutional/)

**关联方法**　[改变收缩次序，按输入规格比较有效形状](../methods/algebra/contraction-order.md) · [将长变换分解成规则小变换和数据重排](../methods/algebra/transform-factorization.md) · [按输出支持域选择直接、虚拟面板或变换域](../methods/decomposition/output-support.md)
