---
name: ops-perf-analysis
description: 用于冻结性能任务的基线 profiling、逐 case 瓶颈诊断和方案规划。产出分析报告、精确实施契约与待冻结 scope。触发：仅由 ops-perf-optimize 工作流按阶段派发时使用。
---

# 诊断分析

每轮选定一个就绪实施方案。启用 `search_policy` 时先读取 [搜索决策](../ops-perf-acceptance-criteria/references/architecture-search.md) 与 `inspect.search`，消费历史实测和重试条件，按需重新评估架构，再在本轮契约中记录父实现、依赖与机制验收条件。

从派发信封读取 `WORKFLOW_ROOT`、`WORKFLOW_SCRIPTS`、`REQUEST`、`RUN_MANIFEST`、`WORKFLOW_STATE`、`CODE_DIR`、`TARGET_SOCS` 和输入/输出路径；manifest/state 必须已初始化并通过身份核验。只执行当前阶段，返回状态、产物绝对路径、源码/二进制 SHA、门禁与未决项，不以对话替代产物。输入缺失、证据身份不一致、阶段前置未满足或缺少写入范围时返回主 Agent，不猜测环境或权限。

信封中的路径均为解析后的绝对路径；调用工作流脚本（`scripts/` 目录下）必须直接使用这些绝对路径，不要把 `$WORKFLOW_ROOT`/`$WORKFLOW_SCRIPTS` 当作环境变量。工作目录内对普通文件的常规相对路径操作不受此限制。

## 语言路由

从已确认的 request（freeze 前）或 manifest.configuration 读取 `backend`，缺省为 `ascendc`。先加载本阶段 Skill 和 `ops-perf-acceptance-criteria` 的共享验证契约，其余技能按本阶段任务调用，使用前完整读取。

- `ascendc`：执行下文的 AscendC 步骤，保留原有 TTK、工程工具及排障要求。
- `cannbot_dsl`：执行下文的 DSL 步骤；共享验证与领域边界见 `ops-perf-acceptance-criteria` 的 [cannbot-dsl.md](../ops-perf-acceptance-criteria/references/cannbot-dsl.md)，功能验证使用原 pytest/checker/golden。原工程包含 Native/AOT、C++ 扩展或注册入口时保留相应工程检查；生成 AscendC 中间代码本身不要求改造为 C++ 注册工程。

两条路径均执行冻结输入、源码隔离、精度、性能与阶段交接门禁；DSL 按其共享验证契约补齐编译及实际加载证据。

## Agent 的参考输入

以下资料没有固定先后顺序，按当前瓶颈和证据选择。检索、引用和证据处理见[分析执行参考](references/analysis-execution.md)，本节只给入口和用途。

- **本地知识库（启用时）**：使用已安装的 `knowledge-query`，先读其 SKILL 与 `references/cli.md`，按[分析执行参考的知识检索方法](references/analysis-execution.md#分析标准)确认任务目标平台和语言，分别查询 `runbooks` 与 `optimizations`。本轮回流经验位于对应语言的 `runbooks/performance/`，已有优化方法仍在该语言的 `optimizations/`；两类均需覆盖，不把 Profile 当作 OKF type 或目录导航的同义词。
- **最佳实践（`ascendc-performance-best-practices`）**：按目标代际和算子族找参考实现，对照布局、Tiling 和流水。
- **优化方法（`ascendc-perf-optimize`）**：Tiling 建模或卡间/核间/单核流水分析，把模型与 profiling 对照。
- **理论建模（`ops-theoretical-performance-estimation` / `ops-opmodel-toolkit`）**：在搜索、比较方案时评估适用性和决策价值；粗粒度 roofline 不足以解释实测差距，或需要比较融合、驻留、tiling、分核等候选收益时，优先尝试或复用能回答当前问题的模型。按整体计算结构选择入口：MM/Cube、融合算子、多阶段 DAG、流水空泡和映射/参数寻优优先使用 `ops-opmodel-toolkit`；单一纯 Vector/RegBase 计算链使用 `ops-theoretical-performance-estimation` 的标定引擎。跨阶段数据流即使全由 Vector 组成，也按整体 DAG 评估建模路线，内部 Vector 子图可按需细化。输入含 Skill 入口、适用平台与工作流索引；实际版本、硬件绑定、成本可信度和模型范围以核验结果为准。模型是搜索辅助证据，运行模型或达到某个预测精度不是方案进入实施的必要条件。

**以下三项仅适用于 AscendC 路径：**

- **MC² 最佳实践（`ascendc-mc2-best-practice`）**：确认多卡通信/多 rank 路径后使用，分析通信隐藏和通算重叠。
- **静态性能检视（`ascendc-performance-review`）**：按检查点索引只读排查，把 finding 作为待实测假设。
- **API 文档检索（`ascendc-docs-search`）**：方案依赖具体 AscendC API 时使用，并结合目标 SDK 核验。

概览和索引不能代替正文、代码或实测证据；来源缺失时说明原因，不把未检索写成无覆盖。

## AscendC 执行与交付

1. **准备性能基线。** 按 `ops-perf-acceptance-criteria` 复用或采集当前基线；诊断按证据缺口使用 `ops-profiling-report`。

2. **分析瓶颈并选择方案。** 按 [分析执行参考](references/analysis-execution.md) 从数学语义、数据复用和逐 case 瓶颈推导计算映射、精度路径与流水方案，结合上述[参考输入](#agent-的参考输入)选择本轮方案；当前代码使用的执行引擎不限定候选空间。实际采用的实现须核对目标芯片、原有及改写产生的 MM、VF/SIMT 和 API 约束。generalization 按共享 ratio 口径计算全集结果，再按 [泛化选例](references/generalization-selection.md) 确定性选例。

3. **确定修改范围和调度约束。** 读取 `$WORKFLOW_ROOT/workflows/references/source-isolation.md`，形成源码隔离 scope。启用 `schedule_policy` 时按 [调度契约](../ops-perf-acceptance-criteria/references/async-schedule-contract.md) 核验适用性；涉及跨 tile、多 engine、异步复用时补齐独立程序、约束及候选模型，未知同步事实先取证。

4. **交付本轮方案。** 按分析执行参考输出一份 `analysis/roundN/analysis.md`，以及就绪方案的 exact/forbidden 实施契约和 source-isolation scope。报告覆盖每个调优 case 的瓶颈、目标差距与证据。主 Agent 冻结 scope 后交实施。其中 `implementation_mode=exact` / `substitution_policy=forbidden` 仅约束忠实实现冻结方案、不替换 route，**不等同于要求输出逐位一致**；除非用户或算子原契约显式要求逐位一致，默认**不得**将“逐位一致 / `mere==mare==0`”写入 `required_features`，允许在公开契约与原精度门禁内评估高精度等价重写（如 HF32、归约顺序调整、跨引擎异步重叠、硬件 img2col 等）。

## DSL 执行与交付

1. **准备性能基线。** 按 `ops-perf-acceptance-criteria` 复用或采集当前基线；同一 sample 的全部相关 target launches 聚合后取中位数，JIT 编译/加载在正式样本前完成。诊断按证据缺口使用 `ops-profiling-report`。

2. **分析瓶颈并选择方案。** 按 [分析执行参考](references/analysis-execution.md) 从计算语义和数据复用推导映射及精度路径，结合源码、profiling 和历史结果，自主选用上述[参考输入](#agent-的参考输入)中的资料，逐 case 给出 bound、瓶颈和优化方向；上节末尾三项仅用于 AscendC。选用最佳实践时，按目标平台和问题查询公共能力、cannbot-dsl 公共库或族级 `cannbot-dsl/` 实现；API 事实按 [DSL 共享验证与领域边界](../ops-perf-acceptance-criteria/references/cannbot-dsl.md) 的「文档与样例检索」核验。

3. **评估方案净收益。** 候选生成前按 [DSL 诊断分析](references/dsl-analysis.md) 的净收益要求，评估关键路径可节省的耗时和新增成本；不调用仅适用于 AscendC 的静态性能检视参考输入。

4. **确定修改范围和调度约束。** 读取 `$WORKFLOW_ROOT/workflows/references/source-isolation.md`，形成源码隔离 scope。启用 `schedule_policy` 时按 [调度契约](../ops-perf-acceptance-criteria/references/async-schedule-contract.md) 完成 A1 独立程序恢复、A2 约束检查、A3 候选，交付 `schedule-contract-<scheme_id>.json` 与 model 检查报告；未知同步事实先取证。

5. **交付本轮方案。** 按 [DSL 诊断分析](references/dsl-analysis.md) 输出一份 `analysis/roundN/analysis.md`，包含逐 case 的 MBU/MFU/bound/headroom、双 roofline、瓶颈和目标差距证据；另交就绪方案的 exact/forbidden 实施契约与 source-isolation scope。主 Agent 冻结 scope 后交实施。

两条路径的阶段产物均写入 `$OUTPUT_DIR/analysis/`。

需要调用工具时使用 `$WORKFLOW_SCRIPTS/`；写进度或提交保存点时按需读取 `$WORKFLOW_ROOT/workflows/references/state-reporting.md`。保持现有 phase/round/gen 键，代码与证据身份不变时复用已有结果。阶段内不加载主编排 Skill `ops-perf-optimize-workflow` 或其他阶段 Skill；工程机械能力与共享验证能力按上述路由调用。
