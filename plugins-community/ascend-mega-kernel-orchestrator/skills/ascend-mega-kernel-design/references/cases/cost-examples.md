# 哪个成本值得改变下一次设计

用同一代表输入先估限制项，再用实际映射和时间窗口复算。区分硬件上限、作者估算、测量与手算。[成本口径](cost-model.md#two-cost-passes)

## 1　从第一张 Roofline 账生成新分支

在契约固定的一个 case 上记下参考有用工作 F、对应精度算力 P、跨选定存储边界的字节 Q 和有效带宽 B。若指令类型和资源确实匹配，强度 F/Q 与 P/B 的关系提示哪项先查。矩阵化可改变实际指令和 Q，等价公式甚至可以改变 F。用同一个参考 F 报有效效率，同时对每个候选另造真实服务量账，把补齐、重算和转排计进去。针对持续供数的瓶颈，分别造一个减少字节的对手和一个合并请求的对手。针对串行链，寻找能提前的独立项。若用户给了时间目标且某路线的可信下界已经超过目标，就指明最少需要消去多大工作量。高 MFU 和高 MBU 不能作为每个 case 都同时满足的验收条件。[原始 Roofline 及 DRAM 字节定义](https://escholarship.org/uc/item/5tz795vq)

**判断对哪个参数敏感。** 假定同一候选有两条不同资源的服务项，按峰值估得 A 与 B 周期，有效效率分别为 η₁、η₂。比较 A/η₁ 与 B/η₂，转折在 η₂/η₁=B/A。例如 A=8192、B=6921 时，若第二资源相对效率降至约 84.5% 以下，它的服务时间会更长。这里的 A、B 须对应同一组、同一输入和同一计量窗口。每组复用的 head 数属于粗映射；相同外部形状可重新分组而改变两项。该比较区分资源模型中的主导项，完整结论仍要核查依赖、首尾和未建模的执行单元。[核组与容量的估算条件](c-h-flash-heads.md)

一个纸面算例：按 FP32，t 个独立行分别做 yᵢ＝AᵢW，每次只有少数结果被后续归约使用。行主序和权重形状既定时，若 t 个消费者每人重读权重，字节下界“权重一次”就过于乐观。候选一把若干行拼成面板并在片上复用 W，候选二在合法的线性区间内先归约再投影。第二条取消了多次乘加，但可能剩一个矩阵极窄的长尾任务。先问是否有逐行公开输出或中间舍入，再用实际矩阵形状和读者数定价。

## 2　把容量转成反向构造模板的约束

对某条计算图在一层快存内可同时活跃的字节设预算 S。以矩阵乘为例，一个 i×k 的 A 面板、k×j 的 B 面板、i×j 的累加器要分别乘各自元素字节和缓冲副本数；还要扣除暂存、对齐、队列固定开销。先枚举哪些对象能一起留到最后一次消费，再反推出允许的索引跨度和循环嵌套。为“留住输出，流入两侧”造一个“留住高扇出输入，分批完成输出”的对手。对外存和片上通路各计一次实际供需。经典红蓝卵石模型中，标准 n×n GEMM 在 O(S) 字快存下有 Ω(n³/√S) 的 I/O 界；这里 S 的单位是字。该量级描述给定计算图与存储层，不给具体 SKU 的 GB/s，也不适用于任意重写后的图。当数据分置于 L1、L0C、UB 且彼此不可互换时，分别给每一层预算。[Hong–Kung 原论文](https://doi.org/10.1145/800076.802486) · [Orojenesis 容量与流量曲线](https://github.com/NVlabs/timeloop/tree/oaves_keep_max/orojenesis)

## 3　把有限波次和单通道做成一道判别题

设 p 个同构块顺序经过各自独立的两条单服务器流水级，每块在两级服务 a、b，两级不同块可完全重叠、没有共享带宽冲突，则总时间为 a+b+(p−1)max(a,b)。平均每块为 max(a,b)+min(a,b)/p。只有一块时两项相加；稳态足够长才接近较慢级。DeepGEMM Mega Gate 的局部选择器也加回有限波次不能隐藏的尾项。对一个未知算子，手算首块、一个满波和最后一个不满波；当准备占用同一 AIV、间歇发布或块很不均匀时改用逐组关键路径。减少 split 的收尾可能比提高峰值更划算。[作者的选择器](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristic_mega_gate.hpp#L9-L99)

另一种翻转更靠近底层。在 FlashMLA 的一种 1C1V 假设中，单块矩阵约 16B 周期、FIX 约 1024+2B 周期。从 16B≥1024+2B 得 B≥74（整数），还需检查大 B 的 UB 和在途请求；这里 B 为块长。构造方法是先把核数、块长代入两个资源的服务式，再找给哪条边加生产者、合并发布或把工作移回其他单元。常数、通路与此案例绑定。[原作者的 1C1V 对照](https://github.com/deepseek-ai/FlashMLA/blob/98cea9223f942d0dac14e19a7151da860207d169/docs/20260930-ascend-prefill-deep-dive-zh.md#L113-L138)

## 4　给共享准备、物化与重算列出三个价格

纸面例。稀疏行有 N 个 16 位列号增量，4 个特征分片共享按序累加得到的 32 位列号。只数逻辑索引字节（不含特征、输出与命中缓存的折算）。各分片分别读取增量共 8N；公共生成器读取增量、把全量列号写一次 GM，再由四个读者读取，共 2N＋4N＋16N＝22N；同一拥有者在行内立即分发给四个消费者时，理想 GM 增量读取为 2N。第四种方案将每块增量和 D_b 与局部前缀 p_bj 分开，各项位置为 c₀＋Σ_{u<b}D_u＋p_bj。跨块所需公共信息变小，但需要块偏移、边界会合及可能的二次读取。只能重排产生列号的整数计算，特征的累加顺序由契约决定。若列号基址、增量或溢出规则随分片变化，共享失效。这个例子来自本项目旧设计稿，费用为推导；启发来自共享准备的 CANN 消融。[CANN 的共享工作前移](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/kimi_delta_attn_lite_story/README.md#L1279)

## 5　逐边核对数据通路和执行保证

为非常规数据边记录同一代次的生产者、源域与目标域、dtype、布局、有效区域、消费者及其末读点。分别标出写入何时完成、发布何时对该消费者生效，以及下一代最早何时覆写。完整组合的证据须覆盖这些条件，并标明硬件、负载和配置。若只验证了其中两段，各自保留证据，段间交接列为待证。比如，只对有效 Vector 元素执行算术时，DMA 仍须有合法可访问的字节范围。两次设备启动能否传值取决于其执行顺序和相应可见性。相同的环形 buffer 编号也可能各指向不同核的私有地址。逐项移去保证，先试调整传输与所有权，再比较显式物化或分启动，计回工作区、收齐、读写与最晚完成时间。

**来源范围。** 所引公开 README 快照声明 950PR/DT、ARCH 3510、CANN 9.2.1、DSL 0.8.4，这组版本只用于该快照。[固定版本说明](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/README.md) · [同步能力表](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/guide/programming/advanced/synchronization.md) · [融合通路](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/guide/programming/advanced/fusion-design.md)

## 6　用成本模型覆盖的阶段比较候选

围绕同一个性能问题保留完整对手、输入条件、各自成本和入选理由。拆出有相同口径的已建模阶段及未覆盖的交接、合并、发射和尾部，把后者列入符号估算。由此求翻转排名所需的效率、字节数或固定开销。模型支持某一段只说明该段能估价。组合的地址可达、精度、可见性和进展仍要单独取证。设计阶段可用纸面估算完成对照，在交付中标出由哪种未来观测区分两案。

**来源范围。** CANNBot stable 设计任务按 active 性能 case 分流到 model_groups 或范式入口，提供同问题分组、回放、阶段与开发单元交接的实例。OpModel 文档包含公式、固定 DAG、多实现族等入口，能估价哪些结构取决于支持子集与已有模型。已有实现可用 ops-perf-optimize 的基线、知识检索、候选筛选和实测回传复核假设。引用已有结果应带单位、版本和适用范围。引用工具时分别说明源码公开、二进制可得、本机运行情况。[设计任务的实际分流](https://gitcode.com/cann/cannbot/blob/8aee9c7db2f27823562a376e5f054127d976e81a/plugins-official/ops-direct-invoke/orchestrations/tasks/ascend/cannbot-dsl/stable/方案设计.yaml) · [模型族接入](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-theoretical-performance-estimation/ops-opmodel-toolkit/references/agent-dag-opt/search-integration.md) · [已有 unit planner](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/cannbot-dsl-unit-planner/SKILL.md)

## 7　库中的“最优”怎样变成可以反驳的一对候选

若只看到一个最终实现，从它的输出布局、循环边和缓冲寿命推断一个**可观察机制**。构造只移除该机制的纸面对手，固定其他选择，记录被改变的读写、次序、精度和可行条件。例如将留驻统计量改为重读、将部分就绪改为整批发布、将有序所有者改为共享归并。除非有作者说明，不把反推过程写为作者真实的发明过程；除非有足够相同条件，不把性能差归于单一改动。结果可分别用于候选库的“低物化”“短关键链”“低固定成本”几种区间。先过滤语义，再保留某一条件下有独特价值的对手。闭合后仍不可判别，就把会翻转选型的条件一并交付。[KLineage 的逆向构造和验证](https://arxiv.org/html/2605.28213v1#S4.SS5) · [KernelFoundry 对多种实现特征的保留](https://proceedings.mlr.press/v306/wiedemann26a.html) · [AscendEvolve 的组合与正确性反例](https://arxiv.org/html/2610.27588v1#A6)
