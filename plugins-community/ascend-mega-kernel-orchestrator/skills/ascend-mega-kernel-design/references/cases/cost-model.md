# 模板分派、资源能力与成本

<a id="hardware-inputs"></a>

## 平台参数的取值与出处

建立本次调用可用的平台快照。优先用题面或当前 SKU 和配置的已有记录。每个判断关心哪条通路，就给哪一项注明单位、证据来源、适用范围和缺项。对保留的目标配置分别建账，避免跨 SKU 混用参数。

| 平台输入 | 应写清的口径 |
|---|---|
| 核组与吞吐 | 可用 AIC/AIV 数及配对约束，按输入和累加类型记录 Cube 峰值，Vector 按主要指令类别给峰值、校准值或未知区间。区分单核与全芯片。 |
| 存储与容量 | 每侧私有 UB、L1、L0A/B/C 和可用 GM 工作区，区分物理容量、预留及本次可分配字节。 |
| 供数与导出 | 对需要的 HBM、L2、MTE、FIX 边写方向、共享端口、有效带宽或峰值。小请求可补净载荷、在途数和服务时间。 |
| 启动与交接 | 热调用允许的启动边界、可见域、并发驻留和进展条件。数据通路是否保持所需精度和布局。 |

未给实测带宽或核数时保留变量，先用公开规格形成具名情景。硬约束采用本次能保证的数值，特定算子的估算或单次测量保留原条件。

在所引 950 系列文档中，每个 AIV 的物理 UB 为 256 KiB，所列构建可静态分配的预算为 248 KiB。计算多代 buffer 时从对应的可用预算起算，只扣一次已包含的预留。不同 AIV 各有私有 UB，需分别检验峰值。Cube 算力注明精度和计算模式，带宽注明端点和读写口径。有效吞吐、VF 耗时、启动与同步开销优先采用匹配负载的测量，缺项保留区间或翻转阈值。

来源中的 `get_platform_info()` 与 `get_mem_size("ub"|"l1"|"l0a"|"l0b"|"l0c")` 分别提供该环境的流可用资源与目标存储容量查询。复用证据时保留版本和返回口径。[CANNBot DSL 设备规格与查询口径](https://cannbot-dsl.gitcode.com/zh/guide/hardware-specifications.html)

<a id="two-cost-passes"></a>

## 对同一候选做两轮成本账

两轮及流水期的局部复算都从 [统一估算入口](../estimation.md) 提交固定工作量。先按模板并列 MAD、VF、GM/MTE、FIX、发布与内部启动的覆盖，再比较同一时钟、物理工作、资源路径和公开完成边界。对下界、局部服务和 elapsed 分开记账。服务成本可按物理签名复用，跨流水等待、共享带宽和队列依赖需用新排程复算。RV 频率无法溯源时留下条件式结果。小型或非连续访存、FP4 解码和跨级 FIX 对照各自支持的路径和 dtype，保留 VF 的依赖、发射和满尾不确定性。启动开销只记在它实际约束的边界。

**初估方向。** 针对早期登记的每个公式和负载域，列有效计算、在给定起始驻留下至少跨越指定边界的字节，以及必须经过的串行依赖。给粗映射一个具名假设，如每组处理的行数、复用次数、累加器驻留位置。外部 shape 与这些可选的内部参数分别记录。对宽范围选能改变排序的代表点和边界，写出时间量级或随未知量变化的不等式。即使选了可表达的矩阵乘，限制项也可能落在取数、FIX、Vector 或最慢依赖上。

**核实映射。** 保持同一模板名、相同输入分布和计时边界，将假设替换为实际有效核数、补齐后的矩阵工作、每层读写及重复次数、首尾波和暴露等待。指出哪一项由早期估算变成了新的限制。若更换公式、主要所有权或启动策略，增记可比较的模板分支；单个搬运假设失效时先替换相应数据边再估。

对 [组内交接](cv-handoff.md) 的每条边画出源物理轴、分片、目标私有 UB、目的 dtype 与随路转换。若一笔事务可分别送达两侧不同分片，可和两次定向送达、整 tile 轮换或显式中转比较。两次定向需要分别计算发射、等待、峰值活跃字节与总通路流量。反向 UB→L1 按区域检查写者、对齐、收齐与末读。

在所引实现版本，L0C→UB 的未分区源在未覆盖缺省目标时送 AIV0。解释源码应同时核对包装器继承的搬运选项。双目的传输受 dtype 与随路转换组合限制；所列 UB→L1 文档另有启动和对齐条件。将这些观察用于别的执行环境时逐项核对组合保证。[DSL 定向搬运及双目标约束](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/data-movement/copy-options.md#L62) · [DSL 分片](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/data-structures/tensor/partition.md) · [Ascend C UB→L1 的启动和对齐要求](https://asc.gitcode.com/api/SIMD-API/c_api/vector_datamove/asc_copy_ub2l1.html)

按同一 shape、布局、精度、缓存假设和计时边界建小表。第一列写参考语义有用运算和 I/O，第二列写本候选实际发给各资源的工作。矩阵乘用同一 MAC/FLOP 口径；填充、重算、精度拆分都计入实际工作。HBM 冷输入各一次只在给定驻留假设下成立。工作区峰值、累计读写和片上重复读取要分列。性能目标按用户关心的端到端延迟或吞吐，MFU/MBU 标注分子、峰值精度与时间口径。

资源上限及依赖均可靠时，模板耗时下界是各资源需求/对应峰值与依赖路径下界的最大值。先在同一资源上累计不可重叠的工作，对必经串行段沿路径累加，再取最大以免两次计算同一等待。单向读峰、单向写峰不能直接相加成共享读写带宽。指令类型不同的 Vector 工作不可全部按最高 FP 吞吐折价。经验效率、缓存命中率、启动延迟和重叠比例进入情景估计，写清来源。两个乐观下界排出了顺序，仍不能证明谁更快。强制目标，如 workspace 上限或某路线即使用乐观峰值仍超过硬目标，可直接排除该映射。

具体数值见[成本比较算例](cost-examples.md)。

## 只求能翻转结论的量

共享前置的分歧是最慢链减少的暴露时间能否盖住额外物化、发布和争用。如果四个读者本来同时重算，省掉三份总工作不等于省三份墙钟时间。归约 p 份，每份 s 字节，若各经 GM 写读一次，新增逻辑流量为 2ps B/任务；还要考虑读写分向、合并者与非满波。若有几乎相同的两个指标，优先找改变首选所需的效率阈值、有效行数或复用次数。复用预计算至少满足“一次准备成本/有效复用次数＋新增读写”低于每次可消除的暴露成本，失效重建也计入。

优先重用已有的、与 SKU、版本、dtype 和资源路径相符的估算或校准。CANN 理论评估的纯 Vector 流和 OpModel 支持的模型族范围不同。若已有兼容的成本表可直接作证据；缺表时使用工作量、条件和反例继续设计。实现以后可把两个具体对手交给已有优化插件作同协议实测。[理论估算与现有模板](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-theoretical-performance-estimation/SKILL.md) · [OpModel 能力说明](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-theoretical-performance-estimation/ops-opmodel-toolkit/references/capabilities.md) · [优化插件的分析契约](https://gitcode.com/cann/cannbot/blob/fdb5a9e63b2eeffc8fb5d72a79ae2ef71c2c07ac/plugins-official/ops-perf-optimize/skills/ops-perf-analysis/references/analysis-execution.md)

## 早期候选的三个适用域

建立候选模板时，登记三个不同问题。**合法域**写公式、精度、输入或状态及平台必须满足的条件。**优先验证域**写大概在哪些负载有获益机会，以及会改变预计排序的输入。两者可与另一模板重叠。**部署分派域**在映射和证据足够时给出能实际求值的判定，仍待校准时保留重叠对手和保守退路。若切换模板要求重排长驻缓存、改变量化尺度或重建索引，说明谁进行迁移，将转换、同步及临时双份容量计入首次调用或摊销区间。

同一 Prepare 的纯 Vector 与 Cube+Vector 可以在一段外部 shape 上都合法。哪种结构优先看独立输出数、有效收缩尺寸和额外 workspace；部署 Host 可用的输入与设备读到的实际长度可能不同。[Block Attention 的候选与部署谓词](c-h-block-attn-dispatch.md)

每个模板声明合法域和覆盖 case、选择条件的来源及获取代价、兜底。区分 **Host 已知**（shape、dtype、用户属性）、**已有设备元数据**（长度表、分组结果）、**执行后自然知道**（首遍筛选后的桶大小）、**需要额外统计**（分布或重复率）。最后两类可以进入设备内分流或显式预处理，不能凭空写成 Host 分支。缺统计时给合法的保守版本。用几项交叉测试检查谓词重叠和缺口，含空、极短、边界相等和大尾段的情形。不同分派顺序如影响精度/确定性，需在合法域中提前区分。

每个模板登记选择谓词及其求值位置、负责的计算与分核、每次启动的资源数量、运行时 tile 参数和临时存储需求。一种策略可由多次启动组成；同一策略改变 tile 数值时可以沿用模板。对关键通路记录 `SKU / 资源与传输方向 / dtype、布局及转换 / 可见域与进展 / 证据及配置`。已证实支持的组合可纳入当前映射；待证的组合与一个可行退路并列；确定不支持时替换受影响的边，重算转换、中转、发射和等待。组件各自支持某操作或两侧各有 UB，均不足以推出组合通路可用。

原始文档分别展示用 TilingKey 选择入口、用 TilingData 传参数以及 blockDim 和 workspace 的职责，并给出其他实现中的特化与参数传递方式。[Ascend C tiling 输出](https://www.hiascend.com/document/detail/zh/CANNCommunityEdition/83RC1alpha001/opdevg/Ascendcopdevg/atlas_ascendc_10_0079.html) · [DSL tiling](https://cannbot-dsl.gitcode.com/zh/guide/tiling-parameters.html) · [Host 和设备代码生成](https://cannbot-dsl.gitcode.com/zh/guide/code-generation.html) · [性能指南](https://cannbot-dsl.gitcode.com/zh/guide/performance.html)

## 三种退回

输出或数值缺口退回公式；某种分核通路不合法，只否决该映射；硬件参数未知而候选区间重叠，保留条件首选与备选并结束纸面裁决。小尺寸补齐、重尾元数据、非连续读、启动占比可改变分派；不把同族论文、不同 SKU 测量或孤立 API 文档记成目标 kernel 上板验证。

设计交接中的信息组织　[DSL 设计 skill](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/cannbot-dsl-op-design/SKILL.md) · [设计范式](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-design-paradigms/SKILL.md) · [官方设计落稿核对](https://gitcode.com/cann/cannbot/blob/8aee9c7db2f27823562a376e5f054127d976e81a/plugins-official/ops-direct-invoke/skills/custom-skills/doc-templates/ascend/dsl/templates/设计落稿核对.md)

核对可用平台信息和分派参数　[TilingKey 模板化编程](https://gitcode.com/cann/cann-learning-hub/blob/master/blogs/operator/tilingkey_template_programming/TilingKey%E6%A8%A1%E6%9D%BF%E5%8C%96%E7%BC%96%E7%A8%8B.md) · [平台能力](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/compilation/host/platform/get-platform-info.md)
