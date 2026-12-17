# 不同均值下的块中心矩合并

**证据范围**　数学推导

**来源与观察**　Pébay 的 Sandia SAND2008-6212 给出分区中心矩的合成式。单遍并行时两段各自采用不同均值，离差平方和需要均值差的校正项。

**对手与变化**　相邻块 [1,1] 和 [3,3] 的局部 M2 均为零，合并后 M2=4。可重放四个值，也可只交换两侧的 `(n,μ,M2)`。对两非空块，须在两侧 M2 的和上加 `(μ₂−μ₁)²·n₁n₂/(n₁+n₂)`。此例为按报告公式的手算。

**解释和适用边界**　把统计量转换到同一参照的动作能迁移；整数计数、极大均值与极小方差时必须检查精度，全体归一化输出还要重读输入。报告给出数学支撑，不报告目标 NPU 速度。

**原始出处**　[分块中心矩的合并公式](https://www.sandia.gov/research/publications/details/formulas-for-robust-one-pass-parallel-computation-of-covariances-and-arbitr-2008-09-01/)

**关联方法**　[用可区分的后缀寻找缺失状态](../methods/algebra/distinguishing-suffix.md) · [让局部统计在共同参照下合并](../methods/algebra/merge-statistics.md)
