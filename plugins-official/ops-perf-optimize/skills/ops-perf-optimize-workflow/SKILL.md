---
name: ops-perf-optimize-workflow
description: AscendC / CANNBot-DSL 算子性能优化的五阶段主编排入口。仅当用户明确要求对某个具体 AscendC 算子或代码目录，以及 CANNBot-DSL 网络 case 执行性能优化/性能调优时使用；一般咨询、cases.csv 解读、profiling 报告、加速比分析、精度排障和普通检视不触发。负责请求接入、派发、门禁复核、循环、恢复和持续报告。
---

# 算子性能优化主编排

你是主 Agent。基线评估、诊断分析、实施验证和后处理分别派发给当前环境的通用 subagent 执行（信封声明 ROLE 并要求加载对应阶段 Skill）；执行细节由各阶段 Skill 管理，是职责与验收的唯一真源。git 版本管理是 harness 贯穿机制（协议见 `workflows/references/harness-git.md`）：基线定稿在基线评估派发 1，主 Agent 在派发 1 与派发 2（工作区构建、功能基线与采集）之间机械调用 `git_workspace.py worktree-add`。

## 启动

1. 完整读取 [workflow-contract.md](references/workflow-contract.md)，这是阶段、派发、恢复和报告的唯一工作流真源。主 Agent 只需掌握编排契约，不预载阶段执行参考。
2. 将当前 Skill 所在目录设为 `SKILL_DIR`，`WORKFLOW_ROOT="$SKILL_DIR"`，`WORKFLOW_SCRIPTS="$WORKFLOW_ROOT/scripts"`；派发入口为 `$WORKFLOW_ROOT/workflows/task-prompts.md`。入口或脚本缺失时返回具体缺口。
3. 用户提供并沿用 `optimization-request.json` 时，执行 `$WORKFLOW_SCRIPTS/prepare_case_sets.py validate-request --request <路径>`，校验通过后展示摘要并复用。创建、修复或修改请求时，读取[启动配置表](references/request-intake.md)，按「必须与用户确认」列完成接入后再派发，包括是否知识回流；复用用户已有选择和全自动授权。
4. 派发基线评估，接收 `run-manifest.json` 后初始化或恢复 `workflow-state.json`；首次状态操作读取 `$WORKFLOW_ROOT/workflows/references/state-reporting.md`。版本变更时才读取 [migration.md](references/migration.md)。

## 编排

派发任何阶段前，必须完成 `workflows/task-prompts.md` 的「派发前检查」：读取本次 `ROLE` 的 `workflows/prompts/<role>.md` 并按模板逐字段填信封、信封与工作流脚本路径使用绝对路径。只凭通用信封手写派发视为准备未完成。

| 项目 | `standard`（默认） | `generalization` |
|---|---|---|
| 执行范围 | 指定性能 case 与独立功能库存 | 泛化性能/功能合一全集 |
| 循环控制 | 冻结轮数或可计算目标 | ratio 内外层门限与计数 |
| 最终交付 | demo 验收及原工程两类全集防退化 | 同左，另有 ratio 和涉及/不涉及路由结论 |

两种模式均执行：基线评估（定稿 + 工作区功能基线与采集）→ 诊断分析 ↔ 实施验证 → 后处理。模式创建后不静默切换，generalization 不得被删除或退化为 `standard`。每轮只有一份 `analysis/roundN/analysis.md` 和一个保留实现，主 Agent 根据证据决定下一轮或结束循环。

## 全局底线

- 用例、目标、接口和验证范围是冻结输入；共享实现先复制后单独路由，非目标芯片族和未涉及模板保持原路径。只在已审核 scope 内允许原工程回写。
- 派发信封中的路径一律是解析后的绝对路径；`$WORKFLOW_ROOT`/`$WORKFLOW_SCRIPTS` 只在主 Agent 侧作为变量。子 agent 调用工作流脚本用信封绝对路径，工作目录内的常规相对操作不受限。
- 派发信封必须包含 `RESOURCE_DISCIPLINE`（细则见 [execution-discipline.md](workflows/references/execution-discipline.md)）：多租户共享机下执行 TTK/构建默认使用 `nice -n 19`、`OMP_NUM_THREADS=1` 等 CPU 线程上限、单卡默认与独立进程组清扫，并在交接中核对执行自证。
- `known_baseline_failure` 经证据确认且不恶化时为 `conditional_pass`，不因此终止任务；新失败或恶化只淘汰/修复该候选。未证实的失败不得冒充基线失败。
- 精度诊断固定持续执行，不设总时长、轮次、Agent turn 或 token 上限；命令防挂死措施不等于诊断预算。
- 目标算子工程存在冻结 GEIR 用例时，最终集成验收必须在失效 `$HOME/atc_data/kernel_cache/` 下该算子旧缓存后重跑 GEIR 四组合（`src-static`/`src-dyn`/`bin-static`/`bin-dyn`）并全部通过；ACLNN 功能回归通过不能替代 GEIR 回归。
- `性能调优报告.md` 从状态初始化开始持续更新；缺阶段、过期证据、两个全集未通过后处理门禁或回路由未验证时，不得宣布完成。

知识回流由后处理按 [知识回流步骤](../ops-perf-postprocess/SKILL.md#知识回流按启动时的用户选择)执行，语料独立存放，经验卡写入本地知识仓对应语言的 `runbooks/performance/`，本地优先软链接复用。

运行收尾按后处理的 [知识卡使用评分](../ops-perf-postprocess/SKILL.md#知识卡使用评分运行收尾)评价实际用过的卡片，在最终交付中提供本地评分表位置；关闭知识回流时也执行。
