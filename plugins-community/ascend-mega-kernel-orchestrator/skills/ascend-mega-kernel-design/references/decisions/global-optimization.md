# 全局优化

分治产生第一条可行执行路径。重新开放每条内部边的表示、核归属、发布粒度和执行顺序。以下节点按可见症状选用，允许联合修改。在原序上留下可复查的对照。

<a id="objective"></a>

## G0　哪些工作真正推迟完成

从最后一项输出和状态提交向前追，区分数据依赖、资源争用、协议等待与未建模区间。[重算限制项](../methods/performance/bottleneck-cost.md)和[有限波次](../methods/performance/finite-waves.md)，检查最快可能时间与当前窗口的差距。若只有逻辑顺序，先找能缩短必经链或减少流量的候选。

用相同输入及精度的有效计算量除以整程时间和对应峰值算力衡量 MFU。MBU 注明按哪层、哪些读写字节、何种带宽口径计算。固定有用字节与实际物理流量分别列出。按每种资源的能力核算混合计算。降低重复流量可能同时降低耗时和实测带宽占用。优先改善用户指标，保留空档未覆盖的活动。

| 最主要的观察 | 先查 | 可能需要联合改变 |
|---|---|---|
| 整段排队，只有部分读者在等 | [G1](#boundaries) → [G2](#synchronization) | 输出归属、发布范围、末读回收 |
| 相同准备重复执行或中间量落地 | [G3](#work) → [G6](#storage) | 分发、再生成、消费布局 |
| 部分核心很忙，另一组或尾波空闲 | [G4](#partition) → [G5](#retile) | 组间分工、分块与搬运 |
| 相邻阶段、无依赖分支有可用空档 | [G7](#schedule) | 重排、核集合与共享带宽 |
| 局部指标提高，整程持平或变慢 | [G8](#adjudicate) | 重判关键链，检查收益是否重叠 |

<a id="boundaries"></a>

## G1　每条边必须传递什么

从[读者的实际覆盖域](../methods/decomposition/consumer-coverage.md)反推最小表示和就绪区域。为每条边列出生产者、读者、版本、位置、最早消费和最后释放。尝试同核直接消费、部分融合及改变[交接位置](../methods/memory/handoff-location.md)。要求单次 launch 时，给出驻留和进展证明，无法满足的切分只作放宽约束的对照。允许多次启动时，连同启动、强制写回重读和启动间顺序定价。

<a id="synchronization"></a>

## G2　逐一缩小同步范围

对每道全核同步列出它保护的所有事实。按下列顺序选择有证据的最小范围。

1. 若读写集合不交或已由同一持有者的合法顺序完整保证，尝试删除冗余等待。检查异步写完成和读者可见性。
2. 若只依赖局部，换成[按组或按分片发布](../methods/synchronization/partial-publication.md)。对所有消费者列齐贡献者。单独处理[空组和尾部](../methods/synchronization/empty-participants.md)、通信的[发出与可见](../methods/synchronization/communication-completion.md)、同址下一代覆写。通知须覆盖正确版本及所有接收者。
3. 若需要全域值，尝试改成分层收齐或可合并的局部摘要。若等待者可能挤占未启动生产者的全部驻留资源，检查[前向进展](../methods/synchronization/forward-progress.md)。无法证明时保留安全屏障或另换所有权。分别验证首轮、环回和排空。

例如读者只需第 j 列块时可尝试分片交接。若该读者先做整行归一化，就还需要其他列块的统计量。只传 j 的完成信号会造成早读。改为局部统计、合并、恢复后重新核算等待。

<a id="work"></a>

## G3　哪些工作应当移出关键链

用两个不同入口状态测试哪些工作只依赖输入。比较[提早准备](../methods/scheduling/hoist-independent-work.md)、沿[共享操作数](../methods/memory/shared-operand.md)一次产生多处分发、保持局部重算。三案均计准备、读取、同步和占用的空间。若同一中间量有多个读者，单个融合读者节约的写回可能仍需为其余读者保留。

<a id="partition"></a>

## G4　能否跨模块重新分核

先铺开[独立输出](../methods/parallelism/output-ownership.md)，删去确实无任务的[空网格](../methods/parallelism/compact-grid.md)。按最忙核比较统一分区和[中途转移所有权](../methods/parallelism/transfer-ownership.md)，允许相邻阶段沿不同轴分工。少数重段尝试[拆尾](../methods/parallelism/split-tail.md)，独立任务不足才引入[分段归并](../methods/parallelism/reduction-split.md)，计 partial 的精度与写回。

对每条 [C↔V 重边](../cases/cv-handoff.md)列出实际工作者、分片目的地、通知者和回收者。平台允许时对比单侧接力、两侧拆分、完整 tile 轮换和[异构分工](../methods/parallelism/heterogeneous-roles.md)。另一侧已有任务时计其被挤出的时间。核组已分配不代表每侧都有有效工作。

<a id="retile"></a>

## G5　沿交接边重新分块

分别选择生产粒度、首读粒度和存储轮换。试改变[遍历顺序](../methods/scheduling/traversal-order.md)、[非对称首尾块](../methods/tiling/asymmetric-chunks.md)或只重切瓶颈轴。用具体 [tiling](refinement.md#tiling)核算失去的对齐、并发度、重复加载及新增信号。[CATLASS 对照](../cases/c-h-tile-layout.md)展示同样消除尾波在两种布局下方向相反。

<a id="storage"></a>

## G6　能否消除一次中转

从[累加器交接](../methods/memory/accumulator-handoff.md)跟到最后一名读者。让[上游生成消费布局](../methods/memory/producer-layout.md)，对比[面板打包](../methods/memory/panel-packing.md)和[显式转换](../methods/memory/layout-conversion.md)。核实目标通路、数据类型和每侧地址可达。按[活跃区间](../methods/memory/buffer-lifetime.md)检验提前发射延长的持有，检查[可驻留容量](../methods/memory/residency.md)。不能把不同核的私有空闲空间相加。

<a id="schedule"></a>

## G7　有无真正可移动的工作

在语义 DAG 上算每项工作最早就绪与不推迟消费者的最晚结束。包含版本、外部就绪、上一代末读和交接。先找[可用任务](../methods/scheduling/ready-work.md)，再把时间范围与空闲核组、引擎、通路及容量相交。时长未知时列前后事件与所需时长上限。跨分支或相邻 tile 尝试前移、交错、切分、换核，检查是否拖慢原有关键路径。

例如已知独立准备要 4 μs，最早 10 μs 可开始，16 μs 前须交给消费者，目标资源只在 [9,13) 空闲。交集仅 3 μs。整段放不下，可尝试先产出首个独立子块，或换核并计交接。两个优化填同一空档时按实际排布重算。

<a id="adjudicate"></a>

## G8　用整图裁决

将最有可能相互制约的改动配成一案，如重分核、改生产 tile 和局部发布。沿首块、稳态、首次覆写和末态追踪，保存原序、关键单项与组合的整程结果，注明同时发生的变化。[Kimi Delta](../cases/c-p-kimi.md) 中准备阶段约 4766→4951 μs，而状态输出约 9559→6544 μs。作者两个 kernel 的中位数之和下降约 19.8%，多项改动共同生效。该结果不能单独证明一次前移的收益。

若剩余差距集中在实际事务、发射或波次，进入[性能精化](refinement.md#evidence)。若关键链由算法本身决定，回[开放探索](exploration.md#open-search)。若已无可改变结论的证据，按[退出条件](../decision-tree.md#finish)交付。
