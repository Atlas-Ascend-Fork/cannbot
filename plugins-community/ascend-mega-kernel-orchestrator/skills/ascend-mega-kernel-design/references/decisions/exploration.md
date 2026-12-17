# 探索与分治

<a id="formulation"></a>

## 从公式构造对手

从输出往回追必需信息，再从输入向前算一次直接式。先找最大的中间量、最长依赖链或最频繁的重复工作。在下表中选能改变它的一行，写出新式、成立域和最小反例。无需遍历全表。

| 观察 | 可以试的变换 | 先排除什么 |
|---|---|---|
| 相邻收缩、共享权重或多个线性项 | [换括号](../methods/algebra/contraction-order.md)、[分解变换](../methods/algebra/transform-factorization.md)，比较两边中间形状与复用次数 | 公开中间结果、非线性、[缩放和舍入点](../methods/algebra/scaling-boundary.md)或[量化补偿项](../methods/algebra/quantization-compensation.md) |
| 归约、归一化或选择 | 写两段的[合并规则](../methods/algebra/merge-statistics.md)，考虑[推迟归一化](../methods/algebra/deferred-normalization.md)或[安全筛选](../methods/algebra/selection-pruning.md) | 空段、并列、特殊值和顺序。尝试找到[同摘要不同后缀结果](../methods/algebra/distinguishing-suffix.md) |
| 递推或跨调用状态 | 给入口一个非零符号值，展开两步。试[块转移](../methods/algebra/segment-composition.md)或[保留残差乘积](../methods/algebra/residual-product.md) | 恢复每个块内输出与末态，检查中途舍入、读写[状态版本](../methods/synchronization/versioned-reads.md) |
| 稀疏、重复索引、随机或稠密局部窗口 | 从[输出支持域](../methods/decomposition/output-support.md)反推，利用[有序元数据](../methods/decomposition/ordered-metadata.md) | [冲突写](../methods/parallelism/conflicting-writes.md)、[随机序列重放](../methods/decomposition/random-replay.md)、恢复顺序和准备成本 |

只剩直接式时，仍可改变信息传递、所有者或工作次序。手算对照见[收缩、布局与分派](../cases/choice-reversals.md)。

<a id="decomposition"></a>

## 是否值得拆开

在已有成熟结构、可隔离的代数子式或只共享少量状态的位置试切。对每条切边写一个可核验的约定。

- **值**由哪个索引式给出，哪个版本、精度、有效域和布局对读者可见。记录空域、尾部和别名。
- **就绪与释放**从读者反推最早可用分片、需收齐的贡献和最后读者。区分数学上最小信息和既有实现物化的张量。
- **代价**包括生成、转换、通信、驻留和重用次数。说明允许替换的维度，如返回部分和、换写出布局、提前发布或重算。

按结构匹配[矩阵乘](../patterns/matmul.md)、[归约](../patterns/reduction.md)、[注意力](../patterns/attention.md)或 [MLA](../patterns/mla.md)。对齐输入域和边界，列出沿用及失效的前提。若一次切分会固定最昂贵的中间量或阻断等价变换，同时保留跨边界直接推导的对手。只有子问题确实变小、接口能独立检验时才递归。

例如 Mega MLA 中尝试沿用 MLA 主体，把前置准备单独推导。令第 j 段主计算需要集合 R(j)，对比整批就绪、按 R(j) 产生并发布、随消费者重算三案。若多个 head 共享变换，统计重算次数，若缓存要跨步复用，计入持久化和刷新。先做[负载映射与首版分块](#mapping)，再放开切点、布局和角色评估整图。已有骨架可直查[融合边界](global-optimization.md#boundaries)。

<a id="mapping"></a>

## 让候选落到真实负载

1. 每个模板给出合法域、优先验证域和决策时能取得的[分派条件](../methods/decomposition/dispatch-predicate.md)。区分 shape 等外部量与核数、tile 等选择。区分启动前可知与核内统计后的分流。谓词有扫描成本时计入，检查[准备结果的复用期限](../methods/decomposition/preparation-reuse.md)。覆盖阈值两侧、相等与兜底。
2. 按[实际工作](../methods/parallelism/work-decomposition.md)列 AIC、AIV、搬运和标量角色。给最忙分片一个粗映射。窄收缩比较[合批、Cube 与 Vector](../methods/parallelism/narrow-contraction.md)，不规则读先查[索引供数](../methods/memory/gather-access.md)。主中间分别试[共享准备](../methods/decomposition/shared-preparation.md)和[重算](../methods/memory/checkpoint-recompute.md)。
3. 选一个能跑通首块、相邻块和末态的骨架，给主路径一个[可行分块](refinement.md#tiling)。若协议或驻留边界变化，分成两个模板。仅参数不同就在同模板内比较。把尚未解决的相互影响交给[整图比较](global-optimization.md#objective)。

<a id="open-search"></a>

## 已有方法都受同一限制时

把问题写成“在这些可见条件下，能否把某项需求降到这个量以下”。先不看近邻答案，从反例和下界倒推。可换信息表示、计算方向、时间顺序或付款次数。例如整行归约阻断下一段时，问下游是否只需带可合并尺度的分子。若两个前缀给出相同表示却能被同一后缀区分，就[补充必要状态](../methods/algebra/summary-refinement.md)或换边界。

新方案写出一个可检验等式或调度变换，以及比现有对手更好的必要条件。用极小、非整倍、全空和极端偏斜输入尝试推翻。反例只排除对应假设。邻近案例用于核对机制，保留库外路线。若发现限制来自硬约束，回[主树比较](../decision-tree.md#compare)。

需要构造全新候选时，可查[结构搜索的研究实例](../cases/structural-search.md)。
