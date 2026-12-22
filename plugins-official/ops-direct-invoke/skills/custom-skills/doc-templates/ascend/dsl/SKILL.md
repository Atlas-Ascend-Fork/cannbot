---
name: ops-direct-invoke-doc-templates
description: 说明 Ascend CANNBot-DSL 节点的报告与证据记录约定，沿用各任务和原 Skill 的产物格式。
---

# DSL 报告与证据

- 按任务约定分别记录执行结果与验收结论，报告文件名包含完整节点 ID。引用原 Skill 的产物和证据路径，不重复建表。
- 核对最终源码的完整 SHA、实际入口、构建及加载版本、冻结用例与逐例结果。区分编译模式（JIT/AOT）与环境能力（full/compile_only）。
- 标明实测范围，区分通过、失败、跳过与未执行。多轮寻优复用原生记录，按交接清单核对最终版本和结束原因。
