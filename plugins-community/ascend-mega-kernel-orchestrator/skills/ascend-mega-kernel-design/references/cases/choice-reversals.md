# 哪些条件会推翻一次局部选择

以下手算与作者观察分开使用。迁移时以目标输入、平台及测量边界重新比较。

## 结合顺序为何应当按 shape 搜索

以 W=逐行 softmax(scores)，Y=ReLU(WXP+b) 为例，两次乘加可在激活以前重关联。令 W[h,s]、X[s,d]、P[d,o]。对 (4,128,48,16)，(WX)P 是 27,648 MAC、中间 192 元素，W(XP) 是 106,496 MAC、中间 2,048。换 (64,16,96,8)，两条路线为 147,456/6,144 与 20,480/128，顺序翻转。**迁移**：列所有仍需用某根轴的读者，再枚举首对有共享归约指标的输入；按有效 M/N/K 另算可映射工作。**反例**：把非线性移至某次投影与后续归约之间，需重新证明合法性。以上数字按两次收缩公式计算，不能直接当作 GM 流量或芯片时延。[收缩顺序参照](https://numpy.org/doc/stable/reference/generated/numpy.einsum_path.html)

## CGDR 怎样从昂贵的合法中间节点继续生长

可复用的推导动作：把入口矩阵 H 留作符号，把 rank-one 增量保留为外积。若历史项写成 rⱼ kⱼᵀ，消费者只读状态乘 kᵢ，则 (rⱼ kⱼᵀ) kᵢ = rⱼ (kⱼᵀ kᵢ)，内积系数不依赖未知入口。按因果时间索引排列后，残差只依赖严格之前的项，输出可能还依赖本步；据此可推单位下三角系统、逐 token 输出与块末态。对三角系统，分别提出“右端到达后直接前代”和“先为多个右端预备对角因子”。对后者再问：形状和复用次数够不够抵消存储与舍入，能否在前一块消费时准备下一块？非零初态、非交换的顺序、极小衰减、公开所有中间输出均可能推翻简化。累积衰减可能下溢时，不用两个全局前缀积相除。[块算法](https://arxiv.org/abs/2412.06464) · [Ascend 参考](https://gitcode.com/cann/ops-transformer/blob/758bb62bd2138e577674fbf21a3f584fdb6e2669/attention/chunk_gated_delta_rule/op_kernel/arch35/chunk_gated_delta_rule_arch35.h#L27)

## 模板覆盖的证据应当是什么

稳定 Top-32 若有明确定义的全序，任意分区只交出本区前 32 项便可精确合并。一个 65,536 元素长段，64 份候选各含 32 条、每条 8 B，逻辑往返共 32 KiB；有许多短段时输出并行已经足够。可进一步只拆重段。若语义为保留截止值的所有并列项，32 项上限失效。真正按重段决策前还要问长度是否在 Host 已知，或者能否使用已有设备任务表。[DeepSelect 阈值与接口边界](https://github.com/deepseek-ai/DeepSelect/blob/e90f113014a2b8ad49082ecc4829c4511b1e9c13/README.md)

## 从正确的局部优化追到关键路径

CANN FlashAttentionLite 长序列模板的演进分别观察了单 buffer、双 buffer、预发射和 Vector 后处理。正确的因果比较是明确每步改变了哪条交接、哪份进出缓冲保持活跃；当一版同时改变数项时，端到端收益不全归给其中一项。Kimi Delta 的一个版本将共享 W 移出状态链并改写输出路径及顺序；Prepare 约 4766→4951 µs，StateOutput 约 9559→6544 µs，为该文两 kernel 各自中位数。对新题可允许前段变慢，前提是最慢链减少的暴露时间能覆盖更多准备与中转；四读者本已并行时不要把四份总量当墙钟。[FlashAttentionLite](https://github.com/hicann/cann-samples/blob/master/Samples/2_Performance/flash_attn_lite_story/README.md) · [Kimi Delta](https://github.com/hicann/cann-samples/blob/master/Samples/2_Performance/kimi_delta_attn_lite_story/README.md)

## 两个看似可叠加的技巧可能填同一空档

950PR、FP32 [256,2048] 的 CANN Softmax 演进里，同一行拆多条独立累加链与多行交错都可以提供可发射工作，叠加为四链却可能回退；预取能否兑现又受 VF 调用屏障限制。拿到类似新题，要写“第一种优化后还剩哪个可暴露的等待”，再决定是否读第二种方法。相反，Ascend 架构论文的 Add_ReLU 对照先消除上一轮输出与下一轮输入共址的假依赖，再提升不变量搬入，解决的是两个可区分的问题；旧设备的时延不能外推。窄 MatMul 也可让空闲向量承担独立部分，但要有真实空档和合并路径。[Softmax RegBase](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/softmax_regbase_story/README.md#L97) · [Ascend 架构案例](https://grace-liu.github.io/static/papers/25-ASPLOS-ascend.pdf#page=9) · [窄矩阵异构分工](https://arxiv.org/html/2609.16009v1)

## 物理布局和可达容量可以推翻经验排序

CATLASS 20 AIC 的 FP16 M=20,N=6144,K=16384，从 24 块变 20 块消去了尾波。同一分块改动在 B=zN 时为 181.4→139.6 µs，在 RowMajor 时为 238.8→252.4 µs。应同时构造“减尾波”与“保留访问粒度”。CANN 纯 Vector 估算示例所用版本中，FP32 4096×32768 的整行方案在该模型需要 524288 B，超过可用 253952 B；分段重读仍能建模。模型可否决这一特定映射，但不能排除同一算法别的分块。银行冲突的步长也需以实际 SKU 的访问映射为准。[CATLASS 布局反例](https://catlass.readthedocs.io/en/latest/1_Practice/11_matmul_optimization/#tileshape-adjustment) · [CANN 纯 Vector 模板](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-theoretical-performance-estimation/references/examples/softmax_flow.json)

## 分派所需的“已知”也有成本

FlashInfer 的部署路径会为不同请求长度和 KV 布局建立调度，部分接口区分 plan 和 run。迁移做法是在题面中标明规划信息在哪产生、在几个消费者或调用间重用、地址或索引变化后何时重建。设备才知道的直方图或动态段长不能免费决定 Host 侧模板。可比较一个预扫描规划方案和一个由 kernel 在必需的第一遍中自然获得统计量的方案，另保留无统计的直接路线。迁移时分别核对目标环境能否复用已建计划、哪些更新会使其失效，以及实际规划时间。[FlashInfer 原论文](https://arxiv.org/abs/2501.01005) · [计划与执行接口](https://docs.flashinfer.ai/api/attention)
