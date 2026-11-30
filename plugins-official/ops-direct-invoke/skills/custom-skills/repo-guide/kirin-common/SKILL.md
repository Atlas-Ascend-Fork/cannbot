---
name: ops-direct-invoke-repo-guide
description: 提供 Kirin AscendC 直调工程的编码、测试与交付约定；设计用例、核对精度或检视候选时使用。
---

# Kirin 仓库指南

本变体支持 Kirin 平台。目标仓通常没有既有算子约定，约定以下述直调工程为准：不使用 CANN Bench 的任务结构与 `kernel_eval` 评测器，也不把其工程规则强加给其他仓。工程骨架、构建与执行入口由已选 `ops-direct-invoke-engineering` 的 Kirin 变体提供。

## 仓库编码规则

算子计算必须来自本工程提交的真实 Ascend C kernel，并在 Kirin Simulator 或目标设备上实际执行。读取 [编码检查表](references/red-lines.md)，按实际代码和证据检视；不要把静态规则套到测试 golden 上，也不把 add 样例结构当作所有算子都适用的算法方案。

违规项给出位置、影响和修正要求。规则只定义代码与交付质量，不持有调度状态、不指定流程回退。

## 仓库测试开发

本工程测试用例由 `scripts/cases.yaml` 唯一定义，复用 gen_data/verify_result/run_tests 三件套与统一执行入口，不另建一套数据生成/精度比对框架。已有用例与工程可复用，全部需求范围内的用例统一验收。

| 工作 | 参考 |
|------|------|
| 用例格式、编排入口与证据边界 | [测试框架](references/test-framework.md) |
| 按规格设计黑盒覆盖与补充用例 | [黑盒设计](references/blackbox-design.md) |
| 将源码分支用例写入现有用例集 | [白盒设计](references/whitebox-design.md) |
| 精度校验口径、阈值纪律 | [精度口径](references/precision.md) |

任务决定执行代表用例还是全量回归；局部验证通过不能代替正式全量交付。golden、阈值、校验器与已生成用例保持只读，禁止篡改 golden、放宽阈值或删测掩盖算子错误。
