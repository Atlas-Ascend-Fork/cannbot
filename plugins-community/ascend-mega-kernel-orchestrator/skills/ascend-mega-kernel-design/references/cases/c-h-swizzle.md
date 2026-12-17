# 按遍历窗口的唯一面板估计读量

**证据范围**　固定选择器源码

**设计机制**　按输出 tile 的多个遍历顺序列出在途窗口实际需要的唯一 A/B 面板，按权重所属组区分对象身份。比较工作集与有效缓存容量。

**改选依据**　若并发访问压缩可用容量、缓存命中假设失效，或换序增加最忙核时间，重算预期读量与完工时间。

**DeepGEMM 将遍历窗口的唯一输入工作集计入读量**　行列 swizzle 的矩阵块，含按 M 变化的组权重。给定同一批输出块，模型按窗口估算 A 和 B 涉及的数据，在超过设定的 L2 容量时调整预期 GM 读。分组矩阵中需要按实际权重所属组计 B 面板的复用。几何上相邻不保证对应同一个数据对象。模型给出的缓存收益有容量与命中假设；若并发调用共享缓存或换序加重最长核，应重算。

**原始出处**　[DeepGEMM-Ascend 的 heuristics.hpp](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristics.hpp#L278-L335)

**关联方法**　[改变并行任务次序以缩短共享对象复用距离](../methods/scheduling/traversal-order.md)
