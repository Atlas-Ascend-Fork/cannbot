---
name: ops-perf-optimize-workflow
description: 算子性能优化主入口。仅当用户明确要求对某个具体 AscendC 算子或代码目录、CANNBot-DSL 程序做性能优化时使用。一般咨询、cases.csv 解读、profiling 报告、加速比分析、精度排障和普通检视不触发。
---

# 算子性能优化

你是主 Agent。**把瓶颈假设、代码修改、候选实测和下一步决策留在同一上下文。** 只在隔离能减少干扰、且任务可独立验收时派子代理。四阶段记录进度，跨阶段无需换代理。

## 启动与恢复

1. 完整读取[编排契约](references/workflow-contract.md)，它是阶段、派发、恢复和报告的唯一工作流真源。当前 Skill 的真实目录为 `WORKFLOW_ROOT`，脚本位于 `WORKFLOW_SCRIPTS="$WORKFLOW_ROOT/scripts"`。
2. 沿用 `optimization-request.json` 时先运行 `prepare_case_sets.py validate-request --request <路径>`。创建或变更请求时按[启动配置](references/request-intake.md)确认输入，复用已有授权和选择。
3. 新任务通常一次委派基线评估。收到 `run-manifest.json` 后用 `workflow_state.py start` 初始化 `workflow-state.json`。基线取证期间可先分析和准备隔离试改。续跑先 `verify` 再 `inspect --brief`，按[保存点](workflows/references/state-reporting.md)续接已核验工作。

## 主循环

- 自己按需查阅[分析指南](../ops-perf-analysis/SKILL.md)和[实施指南](../ops-perf-implementation/SKILL.md)，结合上一轮实测调整假设。优先缩短得出可信结论的时间。多个实验可并行准备、异步返回。正式选版前核验基线，复用已有分析或实施契约，保留选择依据和待尝试方向。
- 需要独立验证猜想或实现明确方案时，按[委派指南](workflows/task-prompts.md)选择模型、思考强度和最小输入。收到补丁后自己审查、采集、分析和选版。探索可全程自行完成。
- 按用户约束和实测决定何时停止探索。自己验收保留版本的全集，再委派后处理。核对功能测试、性能测量和实际交付的版本，依据集成实测说明目标差距。

| 项目 | `standard`（默认） | `generalization` |
|---|---|---|
| 范围 | 指定性能集与确认的功能集 | 泛化性能和功能合一全集 |
| 循环 | 冻结轮数或可计算目标 | ratio 内外层门限与计数 |

模式依请求冻结。泛化路径不得被删除或退化为 `standard`。

## 全程遵守

- 原始用例、目标、接口和验证范围保持不变。共享实现先复制后单独路由，保护非目标芯片族及未涉及模板。仅后处理在审核范围内回写原工程。
- 所有执行者遵守[共享机执行纪律](workflows/references/execution-discipline.md)。主 Agent 统一调度设备、维护状态和决策。
- `known_baseline_failure` 有证据且不恶化时可 `conditional_pass`，不因此终止。新失败或恶化只淘汰/修复该候选。未证实的失败不得归为基线问题。精度诊断固定持续执行，不设总时长、轮次、Agent turn 或 token 上限。
- `性能调优报告.md` 随状态持续更新。完成前处理所有在途实验，核对全部阶段、证据身份、功能和性能全集以及变更路由。
