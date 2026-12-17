# 结构搜索的推导与研究实例

## 从双向推导开始

先看消费者能区分什么，再看数据从哪一代、哪一个独立轴而来。从结构相近的已知方法取一个可代入本题的动作；若现有方法无法给出闭合的公式，用下列双向推导继续。每次记下生成的等式、恢复所有输出的步骤及它允许的输入域。候选来自独立推导还是方法卡可以顺手标注。

把算子画成带索引的表达式，选最长状态链、最大物化或最重读者之一。正向把未知入口记为 H，展开两步，保留相同因子；逆向问最后一个消费者能区别哪些历史。若两段看似相同的摘要追加同一后缀却得出不同的公开结果，写下区分它们的最小信息，再扩展摘要。若某中间表示暂时昂贵却暴露了一个因子、一条因果三角边或可合并性，允许保留到下一步。负证据针对具体表示。一种稠密实现太大，不足以排除一切因子化实现。[Mirage](https://www.usenix.org/system/files/osdi25-wu-mengdi.pdf) · [Flashlight 的归约变换](https://proceedings.mlsys.org/paper_files/paper/2026/file/bc52716d13d2d72ea0f335667d86c0f8-Paper-Conference.pdf)

## 按结构扩展再选参数

为每条分支记录父方案、被改变的依赖、在题目中的变量、新增及消去的工作、被堵住的子问题。先保持一个可实现的直算方案，再保留各自覆盖不同负载优势的少数结构。两条计算图可由同一组受约束等式导出，可把它们视为同一语义下的多个表示。用输出或存储草图约束无关展开，遇见非线性、数据相关控制流和可见舍入要停下来证明。图层的等价性和后端调度的合法性各自给证据。[Cleave](https://github.com/nyu-systems/cleave/tree/c1faef4db08055a46e98a7d436f468c6f1bbe64f) · [Trinity](https://github.com/kaist-ina/Trinity-AE) · [egg-sketches](https://github.com/Bastacyclop/egg-sketches) · [EqiForge](https://arxiv.org/abs/2609.12330) · [EggMind](https://arxiv.org/abs/2604.17364)

同一公式的实现骨架要分两步挑。先写归约轴是否跨组、结果所有权和主要驻留边，再给 tile、遍历顺序和 buffer 数量范围。若只疏密程度或尾部改变，先查同一骨架的参数能否覆盖。在并行模板中给真正独立的块和依赖事件，不照搬 GPU 线程束或 GPU IR。[Ansor 骨架策略](https://github.com/apache/tvm/blob/v0.14.0/src/auto_scheduler/search_policy/sketch_policy.cc) · [CAKE 的反馈与合法性分层](https://arxiv.org/html/2608.12629v1) · [Twill 的流水与单元分工](https://www.usenix.org/conference/osdi26/presentation/soi)

## 从成本倒推还值得找哪条路

从输出 tile 沿读边回推上游覆盖区，分别给整批物化、片上接力和按需重算定价。排列对地址跨度的影响与总字节量并列。把同一个中间保留在不同容量预算下，构造“可用空间—最少搬运量”对照，别把一个固定 cache 假设当全局下界。相同资源使用不可重叠时计入服务总量。已有模型只给可信支持范围内的方向，目标 SKU、有效资源、传输组合或发射语义改变时，对受影响的候选重新定价。[Welder](https://www.usenix.org/conference/osdi23/presentation/shi) · [Roller](https://www.usenix.org/system/files/osdi22-zhu.pdf) · [Orojenesis](https://github.com/NVlabs/timeloop/tree/oaves_keep_max/orojenesis) · [AccelForge](https://github.com/Accelergy-Project/accelforge) · [TileSight](https://github.com/tile-ai/TileSight/tree/75428c41b7a1127497151a3db4316a1223d342cf) · [跨架构移植的形状敏感性](https://arxiv.org/abs/2611.22844)

## 让开放分支有具体任务

若多个候选都堵在同一处，先只交给下一次推导四件事：最小未解式、语义域、失败反例、要降低的量。请提出一个等式、局部状态或实际可用的时间重排；从一个很小且刁钻的输入试图推翻它。优先保留与已有方案覆盖不同区域的对手，例如更低的峰值空间、更短的依赖链或短输入的启动次数更少。两个技巧都在填同一空档时先分别作对手，再给二者的组合定价。在无板阶段，各支保留的依据是数学和成本条件；设备成绩不可补写。[Meta KernelAgent](https://github.com/meta-pytorch/KernelAgent/blob/e0647170da36ef9b059ac0bd3d60103aa4ed378b/triton_kernel_agent/opt_worker_component/searching/strategy/beam_search.py#L27-L49) · [KernelEvolve](https://engineering.fb.com/2026/04/02/developer-tools/kernelevolve-how-metas-ranking-engineer-agent-optimizes-ai-infrastructure/) · [KernelFoundry](https://github.com/isl-org/kernelfoundry) · [GPU Kernel Scientist](https://arxiv.org/abs/2506.20807)

## 让失败去到能改变决定的节点

某个父方案改动后正确性回退，优先找最小反例。已知传输组合不可用或结果未在读者域可见，先修对应通路及发布；缺少证据时保留条件候选。容量或中转代价过大，考虑另一种表示。重复读来源仍想不出变体，就用另一族的相同依赖构造替代。区分可迁移的方法和仅对本题成立的事实。[AKO4X](https://github.com/TongmingLAIC/AKO4X/blob/ce030ebd855dffb7ba6bdaef7ba7504a92cb9393/master/MASTER.md) · Atrex GPU Wiki（文末列出源码位置） · [KernelSkill](https://arxiv.org/html/2603.10085v1#S5.SS5) · [KLineage](https://github.com/ict-agent/klineage) · [AscendEvolve](https://arxiv.org/html/2610.27588v1#A6) · D2K-Bench（arXiv:2610.03226）

等价改写与实现对照　[Mirage 论文](https://arxiv.org/html/2405.05751v3) · [作者实现](https://github.com/mirage-project/mirage)

核对生成结果与上游接纳范围　[生成内核上游记录](https://github.com/flashinfer-ai/flashinfer/pull/4262)

候选对照与反馈回写　[设备反馈实例](https://pytorch.org/blog/kernelagent-hardware-guided-gpu-kernel-optimization-via-multi-agent-orchestration/) · [AKO4X master](https://github.com/TongmingLAIC/AKO4X/blob/ce030ebd855dffb7ba6bdaef7ba7504a92cb9393/master/MASTER.md#L70-L105) · Atrex 的设计与知识反馈

### 源码与文献定位

- Atrex Kernel Agent 的 GitHub 仓库为 `alibaba/atrex-kernel-agent`。本文引用提交 `e09aea9a1c888171d188559398e9d9ebe5b9eadf`。设计说明见 `docs/design.md`，知识写入与查询见 `gpu-wiki/README.md` 第 28–79 行。
- D2K-Bench 论文为 *Can LLM Agents Turn Expert Designs into Efficient GPU Kernels?*（arXiv:2610.03226）。评测任务与设计指导见 GitHub 仓库 `QwenLM/D2K-Bench` 的提交 `dcd24c8fc213c37ce9312207b51f907b68109d16`。
