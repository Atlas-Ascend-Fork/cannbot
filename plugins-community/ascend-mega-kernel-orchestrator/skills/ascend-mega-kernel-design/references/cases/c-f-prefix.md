# 有序前缀和的区间摘要与回看

**证据范围**　基础算法及 GPU 实现论文

**来源与观察**　Blelloch 的 scan 依结合律按序组合区间前缀。Merrill 与 Garland 的 decoupled look-back 以少量局部重复工作减轻前驱传播的等待。论文在 GPU 上报告主数组流量约为单遍 2n、常规 reduce-then-scan 约 3n，协议元数据另计。

**对手与变化**　保留顺序扫描为基线。分阶段路线先各组产出总量，再把前驱各组的前缀作用到该组的局部结果。另一条路线发布局部总量或已确定的前缀，后继向前查找，遇到已完成前缀即可停止并按原顺序合并。比较主数组再读、状态发布、逆向查找及等待成本。

**解释和适用边界**　保留顺序即可处理许多非交换的结合算子。跨核发布可见性、公平调度与协议进展需在新平台独立确认；缺少保证时以分阶段完成边界保证前进。

**原始出处**　[有序区间前缀的结合律](https://www.cs.cmu.edu/~guyb/papers/Ble93.pdf) · [局部回看与主数组流量](https://research.nvidia.com/sites/default/files/pubs/2016-03_Single-pass-Parallel-Prefix/nvr-2016-002.pdf)

**关联方法**　[用可区分的后缀寻找缺失状态](../methods/algebra/distinguishing-suffix.md) · [把一段有序递推表示为入口到出口的函数](../methods/algebra/segment-composition.md)
