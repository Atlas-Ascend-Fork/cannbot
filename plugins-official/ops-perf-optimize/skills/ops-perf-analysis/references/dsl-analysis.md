# DSL 诊断分析细则

结合 `dsl-environment.json`、原测试、当前编译/加载证据和[DSL 文档与样例](../../ops-perf-acceptance-criteria/references/cannbot-dsl.md#文档与样例检索)，核对当前安装版本的表达和编译能力。计算语义、引擎重映射和精度路径遵循[计算映射与精度路径](analysis-execution.md#计算映射与精度路径)。复用流水图时核对 case、tiling、核数、编译身份及覆盖范围。

按瓶颈和平台归组，记录影响决策的观测。正式评估前核对选定方案覆盖的冻结用例与目标 SoC。在实施契约或已有分析中说明关键路径、新增成本、可验证的预期效果及不确定性。融合多阶段、量化 MM 或讨论 MBU/小收益时，解释阶段流水、固定开销和理论空间如何影响完整调用。估计不参与正式终选，未知量不能证明收敛。

启用 `schedule_policy` 时，按[调度契约](../../ops-perf-acceptance-criteria/references/async-schedule-contract.md)完成 A1 独立程序恢复、A2 约束检查、A3 候选，在分析记录引用 `schedule-contract-<scheme_id>.json` 和 model 检查报告。关键安全或同步事实未知时标记 `needs_probe`，先做隔离诊断并登记证据。纯性能收益未知可进入合法候选实测。仅为 `ready_for_implementation` 方案生成实施契约和 scope，`deferred` 保留理由及重新评估条件。
