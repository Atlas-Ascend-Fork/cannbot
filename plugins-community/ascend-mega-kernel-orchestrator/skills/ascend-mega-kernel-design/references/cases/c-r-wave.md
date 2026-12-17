# 有限波和收尾修正

DeepGEMM-Ascend 固定版本的候选选择器比较单元服务项并考虑波次。理想双级独立服务每块耗时 a,b，p 块总时 a+b+(p−1)max(a,b) 是纸面模型的特例；多路共用一个搬运口时会低估。把真实的非整波、共享传输和首个消费者的就绪点补入时间线，再比较增加生产者与加宽消费侧的两种分工。源码说明选型机制，无目标负载实测。

[DeepGEMM-Ascend 的 heuristic_mega_gate.hpp](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristic_mega_gate.hpp)

**关联方法**　[从瓶颈反推能改变工作的边](../methods/performance/bottleneck-cost.md) · [以局部重算绕开全局等待](../methods/synchronization/forward-progress.md) · [以有限波次比较核配比](../methods/performance/finite-waves.md)
