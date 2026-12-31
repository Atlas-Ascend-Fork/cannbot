# 后处理

`ROLE: integration` 由一次性子代理完成。加载 `ops-perf-postprocess`，在主 Agent 确认的范围内集成已验收版本并复核交付。注册与直调输入均适用。

## 输入

- 读取冻结 manifest、工作区登记、原工程入口和兼容性记录。`INPUT_ARTIFACTS` 提供 final 标签及 commit、最终全集验收、修改范围与路由依据。功能与性能全集、逐 case 目标和条件策略沿用清单。
- DSL 另核对原领域文件、测试入口、环境和实际编译加载证据。泛化模式核对 ratio 和涉及用例。调度策略启用时读取[回集成要求](../../../ops-perf-acceptance-criteria/references/async-schedule-contract.md#回集成身份与全集门禁)并核验实际集成身份。
- 如启用 `code_review_skill`，主 Agent 提供清单选定的检视 Skill 绝对路径、集成前版本和相关文件。只在启用知识回流时沿用已确认的来源目录、逐轮记录及用卡依据。

## 验收与交付

按[合并协议](../../../ops-perf-postprocess/references/merge-protocol.md)检查目标工程。保持公开 API、约束、dtype 和非目标路径不变。原工程存在并发修改或需要扩大回写范围时交回主 Agent 处理。快进等价时用 `merge-equivalence.json` 证明树、构建、冒烟和可复用证据，其他情况按协议重新冻结并全量复验。

在 `integration/` 保存 `integration-safety-gate.json`、实际构建加载证据、两个全集的精度与性能验收、逐 SoC 的 `postprocess-performance-<soc>.json` 和 `VERIFY_REPORT.md`。兼容矩阵写入报告或引用已有 `SOC_COMPATIBILITY_MATRIX.md`。按适用条件补回路由复验、GEIR 清缓存四组合、DSL 编译证据、调度检查、`code-review.md` 和经验回流记录。无改动也应有相同身份的验收依据。

返回功能测试、性能测量和实际交付各自对应的版本及证据路径，注明复用范围和未决问题。主 Agent 审阅差异，按最终集成实测判断达标情况并登记终态。
