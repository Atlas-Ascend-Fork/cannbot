# 按数值编码的线性关系移动反量化补偿

**证据范围**　作者设计与分通路分析

**设计机制**　写出存储码到真实数值的映射，找出可抽出内积的公共系数。如果编码值为 αw，累加结果为 αΣxw，所需输出为 Σxw+b；若先加 bias 再除以 α，应先加入 αb。分别比较逐元素转换、分组补偿、结果搬出时补偿。

**改选依据**　当比例沿归约轴变化，须先各自形成该组部分积才能补偿。列出中间舍入、饱和、零点及有序浮点累加；核对导出路径允许的格式和运算顺序。

**来源记录**　CANN 的 MXFP8×MXFP4 权重乘法利用该编码的数值关系减少 VF 转换，把固定比例补偿放在结果的 FIX 通路；含 bias 的扩展相应变换 bias。该编码、目标格式和导出组合是来源条件。

**原始出处**　[CANN MXFP8 与 FP4 权重量化矩阵乘性能分析](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/matmul_story/docs/weight_quant_matmul_mxfp8fp4_performance.md#L169)

量化补偿的实现　[CANN FP8×FP4 Matmul 设计](https://github.com/hicann/cann-samples/blob/master/Samples/2_Performance/matmul_story/docs/weight_quant_matmul_mxfp8fp4_performance.md)

**关联方法**　[由累加器最后读者决定后处理所处通路](../methods/memory/accumulator-handoff.md) · [沿线性计算移动量化缩放或补偿](../methods/algebra/quantization-compensation.md)
