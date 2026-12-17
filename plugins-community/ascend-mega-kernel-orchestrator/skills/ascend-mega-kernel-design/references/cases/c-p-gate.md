# 按有限波次合算生产、局部结果导出与归并

**粗判和精算使用不同信息。** 初筛比较每个输出所需的局部结果数量与字节，必要时继续保留拆 K 和不拆 K 两支。选定 tile 形状、核数和局部结果格式后，才足以确定波数及末波暴露时间。把同一批输入代入两个具体候选，若首尾开销可能反转排名，就保留让拆分获胜所需的最少任务量或最低带宽这一条件。

**对象与条件**　DeepGEMM-Ascend 固定 JIT 选择器，任务数由 M、N 块数、K 拆分和核数决定，读取目标硬件描述。

**实现与观察**　对改变矩阵切块或内部轴分拆数的候选，先数 AIC 波次与局部结果字节，再数 AIV 读入、排序与归并的波次。该选择器估 AIC GEMM 和局部结果写出的服务量，按导出与 GM 上限折算写入时间。按实际 wave 数处理两个阶段相互隐藏以及尾段暴露。

**替代与失效条件**　同样的总 FLOP 在不同波数下会有不同尾项。只计稳态速率或只计 AIC 会漏掉 AIV 与 partial 读写；移到另一条生产消费拓扑需要重新界定时序。

**证据范围**　固定选择器源码，估价模型并非对应每个输入的实测胜负。 [get_mega_gate_cost](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristic_mega_gate.hpp#L5-L91)

选型代码与性能数据范围　[Mega Gate 的波次成本](https://raw.githubusercontent.com/deepseek-ai/DeepGEMM-Ascend/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristic_mega_gate.hpp) · [基准与口径](https://raw.githubusercontent.com/deepseek-ai/DeepGEMM-Ascend/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/README.md)

**关联方法**　[从等待点反推可以先发的独立工作](../methods/scheduling/ready-work.md) · [保持公式固定只改变交接位置](../methods/memory/handoff-location.md) · [用有限波次推导最优流水深度](../methods/scheduling/pipeline-depth.md)
