---
name: ops-perf-implementation
description: ops-perf-optimize 工作流中主 Agent 按需查阅的实施指南。用于 AscendC / CANNBot-DSL 开发、正式采集、选版、复盘和最终候选全集验收。
---

# 实施验证

主 Agent 沿用本轮诊断上下文、基线和用例，在隔离工作区 `CODE_DIR` 直接开发。基线取证时可以先做隔离试改。正式评估才需要已验收的基线和 `implementation-contract-<scheme_id>.json`。需要恢复时先 `verify`，再用 `workflow_state.py inspect --brief` 和保存点定位原件。

## 修改前

- 按当前授权范围和正式评估时冻结的 scope，遵循 `$WORKFLOW_ROOT/workflows/references/source-isolation.md` 保护公开 API、原约束、支持 dtype 和非目标路径。`exact/forbidden` 要求按冻结路线实现，逐位一致仅在用户或原契约明确要求时适用。
- `backend=cannbot_dsl` 时，使用 DSL 特有 API、编译、调度或性能优化写法前，按需读取 `cannbot-dsl-best-practice` 相关章节，并记录版本和适用边界。沿用原测试及编译入口，按 [DSL 共享契约](../ops-perf-acceptance-criteria/references/cannbot-dsl.md) 核验 API、生成代码和实际加载产物。
- 构建、TTK、采样与 golden 校验遵循 `$WORKFLOW_ROOT/workflows/references/execution-discipline.md`。

## 实施循环

1. **开发。** 按方案落实计算映射、精度路径和流水。复用基线构建与测试入口，可用[离线构建与批量短测](references/fast-screen.md)按依赖增量准备候选。身份不清或构建系统无法判断依赖变化时干净重建，核对实际构建、安装与加载产物。正式测量或后续依赖的版本保存提交。
2. **试测和修正。** 用原 golden 对改动相关的代表 case 冒烟并短测性能。结合结果在同一契约和 scope 内随时补证、修正实现和复测。需要更改引擎、必要补偿或舍入特征、依赖或范围时，保留本轮结果与可信实现，下一轮重新分析和冻结。
3. **验证和正式采集。** 对拟保留候选完成冻结功能子集、变更相关序列测试、构建/加载身份及符合性检查。启用 `schedule_policy` 时核验当前候选的[调度运行证据](../ops-perf-acceptance-criteria/references/async-schedule-contract.md)。主 Agent 按 `ops-perf-acceptance-criteria` 正式采集并分析结果。
4. **选版和复盘。** 按[候选选择与全集验收](references/selection-and-final.md)比较实测效果，分别记录探索起点与最佳合格版本。将实际修改、测试命令与结果、预测偏差和未决项记入 `implementation/roundN/`，引用源码 commit、构建/加载身份与原始证据。主 Agent 登记本轮结果，决定下一步，退出循环时完成最终候选的[功能](../ops-perf-acceptance-criteria/references/precision-policy.md#功能验收记录)和性能全集验收。

## 实现边界

- AscendC kernel 读取 tiling 必须用 `GET_TILING_DATA` 或 `GET_TILING_DATA_WITH_STRUCT`，新结构用 `GET_TILING_DATA_WITH_STRUCT(<结构>, td, tiling)`。禁止用 `reinterpret_cast<const __gm__ <TilingData>*>(tiling)` 或等价的裸指针强转直接解引用。ACLNN 预编译路径传入有效 GM 指针，GE/TBE JIT 动态图可能把字段作为编译期常量注入，裸解引用会触发 AI Core 越界（`error code = 271`）。冻结 GEIR 用例须全部通过。
- 核内按行或按元素并行时，每核工作量超过单核线程数必须用跨步循环覆盖全部合法元素。单次 `if (lane < count)` 会漏算。冒烟同时覆盖工作量等于线程数和多一行/多一元素两种边界，并比较全部输出。

## 按问题使用工具

| 当前问题 | 入口 |
|---|---|
| 功能、数值故障 | [精度规则](../ops-perf-acceptance-criteria/references/precision-policy.md)、原 pytest/checker/golden 或 TTK 标准技能，AscendC 数值故障用 `ascendc-precision-debug` |
| 实现或 API 证据缺口 | 方案已有 `kb_cards`、已启用的 `knowledge-query`、目标 SDK，AscendC 用 `ascendc-docs-search` |
| 同步、资源复用问题 | `ascendc-sync-audit`，结合变更路径的实际测试 |
| 流水、tiling 或优化写法 | `ascendc-perf-optimize`、`ascendc-performance-best-practices` |
| 已启用 compiler-report | 按[执行证据约定](../ops-profiling-report/tools/tool-compiler-report/references/execution-evidence.md)记录已验证的故障根因 |
