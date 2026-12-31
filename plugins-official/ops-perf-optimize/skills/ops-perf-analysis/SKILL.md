---
name: ops-perf-analysis
description: ops-perf-optimize 工作流中主 Agent 按需查阅的诊断指南。用于核验基线、分析逐 case 瓶颈、选择方案与冻结实施范围。
---

# 诊断分析

主 Agent 在同一上下文中完成诊断、实施和复盘。可先读源码和已知结果，基线通过后用冻结 manifest 和有效原件核对正式方案。恢复时先 `verify`，用 `workflow_state.py inspect --brief` 定位进度，按需查原件。

先用最能区分假设的代表用例做独立实验。多个方向可并行，不需要逐个写下列方案材料。按实际结果选择值得正式验收的版本。

## 正式评估

1. **准备性能基线。** 按 `ops-perf-acceptance-criteria` 确认当前基线与采集身份，用 `ops-profiling-report` 复用可比结果、补齐缺失证据。`standard` 使用冻结调优集。`generalization` 先按 [ratio 规则](../ops-perf-acceptance-criteria/references/ratio.md) 对比当前全集与竞品，再按[泛化选例](references/generalization-selection.md)确定本轮子集。
2. **定位瓶颈。** 按[分析执行参考](references/analysis-execution.md)核对逐 case 目标差距，结合实际关键路径与数据复用诊断。按需使用双 roofline。从数学语义推导计算映射、精度路径和流水。结合上轮实测、未尝试方向及重试条件主动验证假设，根据新证据修正判断。
3. **评估候选。** 按 manifest 的 `configuration.backend` 选择下文路线。启用 `search_policy` 时结合 `inspect.search` 与[搜索决策](../ops-perf-acceptance-criteria/references/architecture-search.md)核对父实现、已接受依赖和机制证据，必要时重新评估架构。每轮最多选定一个就绪方案。
4. **冻结范围。** 按 `$WORKFLOW_ROOT/workflows/references/source-isolation.md` 确定最小修改范围。启用 `schedule_policy` 时按[调度契约](../ops-perf-acceptance-criteria/references/async-schedule-contract.md)核验适用性和模型，关键同步事实未知先取证。
5. **保存判断。** 在 `$OUTPUT_DIR/analysis/roundN/` 复用实施契约和已有分析依据。有新增方向时附[候选清单](../ops-perf-acceptance-criteria/references/architecture-search.md#候选前沿与搜索执行frontier)。就绪方案登记 exact/forbidden 实施契约及 scope SHA。没有就绪方案时用 `analysis.md` 记录原因和未决方向。

## 语言与精度

- `ascendc`（默认）核对目标芯片、原有及改写产生的 MM、VF/SIMT、API 和工程约束，沿用基线的构建与 TTK 入口。
- `cannbot_dsl` 按 [DSL 共享验证与领域边界](../ops-perf-acceptance-criteria/references/cannbot-dsl.md) 核验原入口、pytest/checker/golden、编译与实际加载身份。正式评估前按 [DSL 诊断分析](references/dsl-analysis.md) 核对完整调用净收益。选用最佳实践时按目标平台和问题查询公共能力、cannbot-dsl 公共库或族级 `cannbot-dsl/` 实现。

`implementation_mode=exact` / `substitution_policy=forbidden` 要求忠实实现冻结路线。除非用户或原契约明确要求，不把逐位一致（`mere==mare==0`）写入 `required_features`。按[精度规则](../ops-perf-acceptance-criteria/references/precision-policy.md)评估 HF32、归约顺序调整、跨引擎异步重叠、硬件 img2col 等等价改写。

## Agent 的参考输入

结合当前瓶颈、平台和证据选择资料，无固定检索顺序。优先复用适用范围未变的结论。概览和索引用于定位正文及代码，缺失来源注明原因，未经检索不能判定无覆盖。

- **本地知识库**启用时使用已安装的 `knowledge-query`，先读其 SKILL 与 `references/cli.md`，按[知识检索方法](references/analysis-execution.md#知识检索)确认任务目标平台和语言。按需查 `runbooks` 的实战经验和排障案例，或 `optimizations` 的优化原理和适用条件。
- **最佳实践**用 `ascendc-performance-best-practices` 按目标代际和算子族查参考实现，对照布局、Tiling 和流水。
- **优化方法**用 `ascendc-perf-optimize` 做 Tiling 建模或卡间、核间、单核流水分析，与 profiling 对照。
- **理论建模**按整体计算结构选工具。MM/Cube、融合算子、多阶段 DAG、流水空泡和映射/参数寻优优先用 `ops-opmodel-toolkit`。单一纯 Vector/RegBase 链使用 `ops-theoretical-performance-estimation` 的标定引擎。跨阶段 Vector 按整体 DAG 评估，内部子图可单独细化。核验版本、硬件绑定、成本可信度和模型范围。模型辅助选案，运行模型或达到特定预测精度均非实施前提。

仅 AscendC 路径使用以下资料。

- 多卡通信/多 rank 用 `ascendc-mc2-best-practice` 分析通信隐藏和通算重叠。
- 静态检视用 `ascendc-performance-review` 按检查点索引只读排查，把 finding 作为待实测假设。
- 方案依赖具体 AscendC API 时用 `ascendc-docs-search`，结合目标 SDK 核验。
