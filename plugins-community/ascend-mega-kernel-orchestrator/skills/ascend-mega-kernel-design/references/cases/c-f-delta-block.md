# 从低秩有序更新构造区间状态变换

**证据范围**　算法论文、固定版本源码和项目纸面对照

**来源与观察**　Gated Delta Rule 的门控更新逐步依赖上一步状态，但每次增量沿键向量更新。保持区间初态为符号，把增量与后续读向量先做内积，得到只依赖块输入的因果系数。

**对手与变化**　先写逐步 Vector 递推。构造另一条路时，把块入口状态留作变量，展开两步更新，将新增量与后续读向量先收缩，把只依赖本块输入的因果系数排列为矩阵。再应用入口，逐项恢复公开输出及块末态。检查严格过去项与当前步所需对角线的区别，代入非零入口和单元素尾块核对。

**解释和适用边界**　系数预计算会增加中转，块长与长尾改变分派；全局前缀积下溢时不应直接作比。只在日常知识库保留该同题证据。该机制在目标设备上的执行时间尚未测量。

**原始出处**　[递推的分块等式](https://arxiv.org/abs/2412.06464) · [固定提交的分块状态读写](https://gitcode.com/cann/ops-transformer/blob/758bb62bd2138e577674fbf21a3f584fdb6e2669/attention/chunk_gated_delta_rule/op_kernel/arch35/chunk_gated_delta_rule_arch35.h)

分块与块内恢复　[Delta Rule 分块并行](https://arxiv.org/abs/2406.06484) · [作者的块算法及推导](https://arxiv.org/html/2412.06464v3#S3.SS3)

**关联方法**　[把一段有序递推表示为入口到出口的函数](../methods/algebra/segment-composition.md)
