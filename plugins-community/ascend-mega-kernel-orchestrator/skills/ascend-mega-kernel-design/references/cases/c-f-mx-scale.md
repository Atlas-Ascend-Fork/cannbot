# 根据缩放因子的作用轴选择应用位置

**证据范围**　固定版本的官方性能材料

**来源与观察**　CANN 的 MXFP8×FP4 教学案例利用编码关系处理类型转换，讨论在 FIXPIPE 矩阵结果导出时缩放及 bias 补偿。案例对应特定数据类型、输入布局与导出功能的组合。

**对手与变化**　对 `Σₖ sₖ·uₖ+b`，比较逐元素重编码与 Vector 缩放、组内先求和再乘组尺度、以及尺度对整个归约恒定时在矩阵结果导出时缩放。给每条路线标出转换、累加精度、部分和搬运及最终舍入。

**解释和适用边界**　把 bias 提前到缩放前必须找到 `s·b′=b` 的可表示 b′。当 s=0、b≠0 时无解。即使代数等价，中间饱和、零点或额外舍入也会改变结果。核实目标型号的输入编码、尺度粒度以及导出时执行缩放和加偏置的次序。若不能组合，保留显式后处理并计费。

**原始出处**　[矩阵结果导出缩放及偏置补偿](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/matmul_story/docs/weight_quant_matmul_mxfp8fp4_performance.md)

**关联方法**　[把缩放移动到满足精度约束的边界](../methods/algebra/scaling-boundary.md)
