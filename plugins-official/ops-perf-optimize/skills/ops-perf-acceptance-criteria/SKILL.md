---
name: ops-perf-acceptance-criteria
description: ops-perf-optimize 工作流共用的取证与验收指南。按需查阅采集协议、精度、抖动与净收益、泛化 ratio、调度及搜索判据。
---

# 性能任务共享验证

按当前任务选择参考，复用已核验的口径。原始用例、golden、阈值和源码身份来自冻结 manifest。SDK、API 与设备事实取自可信文档或当前安装。

`backend=cannbot_dsl` 的功能入口与编译门禁遵循 [DSL 共享验证与领域边界](references/cannbot-dsl.md)，编译取证、文档和样例检索按需查阅对应章节。AscendC 专用 TTK/API 要求仅用于实际相关调用路径。

| 当前动作 | 参考 |
|---|---|
| 采集或复用基线、诊断、候选及原工程性能 | [采集协议](references/performance-collection.md)，MC² 使用 `ascendc-mc2-best-practice` |
| 功能与精度判定、定位新增失败 | [精度规则](references/precision-policy.md)，TTK 使用 `ttk-how-run-test` / `ttk-how-diagnose` |
| 比较性能、生成 effect 摘要、防止退化 | [效果策略](references/performance-jitter-policy.md) |
| 计时与复用 | [性能证据](references/profile-evidence.md) |
| `schedule_policy` 下核验调度模型、生成代码与运行证据 | [调度契约](references/async-schedule-contract.md) |
| `search_policy` 下选案、评估与架构重规划 | [搜索决策](references/architecture-search.md) |
| 泛化 ratio 计算与覆盖核验 | [ratio 规则](references/ratio.md) |

修改范围与隔离验证见 `$WORKFLOW_ROOT/workflows/references/` 下的 `source-isolation.md` 和 `validation-cases.md`。工作流脚本位于 `$WORKFLOW_SCRIPTS/`。主 Agent 统一调度设备，核对实际构建、加载与路由，判断功能和计时记录是否适用于交付版本。验收完成后，用最终集成实测说明是否达到用户目标。
