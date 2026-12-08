# PyPTO 算子工作流

`pypto-op-orchestrator` 用于在昇腾 NPU 上开发、验证和调优 PyPTO 算子。安装、启动和第一个 ReLU 算子示例见[快速入门](quickstart.md)。

## 适用任务

| 任务 | 你提供的内容 | 交付结果 |
| --- | --- | --- |
| 开发新算子 | 计算规则、输入输出规格、精度要求 | 算子实现、测试用例、参考实现对比结果 |
| 调优已有算子 | 算子源码、已通过的精度测试、目标设备 | 优化后的实现、实测耗时对比和精度回归结果 |

## 工作流模式

根据目标算子使用的编程接口选择模式。

| 模式 | 实现方式 | 使用指南 |
| --- | --- | --- |
| `pro`（默认） | 使用 `pypto_pro.language` 和 `@pl.jit` 编写内核 | [客户端安装和算子示例](quickstart.md) |
| `tensor` | 使用 PyPTO 张量 API 和 `@pypto.frontend.jit` 表达计算 | [OpenCode 环境和算子示例](tensor-mode/quickstart.md) |

Pro 模式使用 Python 3.10+、PyTorch、`torch_npu` 和与目标设备匹配的 CANN、PyPTO 环境。项目指令由 `AGENTS.md` 提供，Claude Code 使用 `CLAUDE.md`，核心 Skill 为 `pypto-pro-kernel`。Tensor 模式使用 OpenCode 1.x。

Pro 支持 Linux 本地执行，也支持从 Linux Bash、Windows PowerShell 或 Windows Git Bash 通过 SSH 连接 Linux 执行机。[环境交接协议](workflows/references/environment-handoff.md)

## 默认工作流的角色分工

主 agent 根据任务决定分工。你明确启用多 agent 模式时，主 agent 负责派工和验收。

| subagent | 职责 | 关键约束 |
|---|---|---|
| `pypto-pro-op-planner` | 梳理需求与验收标准，识别待澄清问题 | 只读分析，不落盘 |
| `pypto-pro-op-coder` | 一次实现或一次有明确依据的修复 | 不在同一会话持续排错 |
| `pypto-pro-op-debugger` | 定位一个失败边界，给证据与修复建议 | 不修改交付候选 |
| `pypto-pro-op-verifier` | 独立检查实际候选 | 只读检查，不改被检查文件 |
| `pypto-pro-op-optimizer` | 一个连贯优化思路的实现 + 正确性 + 性能对比 | 不包揽全部优化 |
| `pypto-pro-op-tool` | 环境准备、探针、编译运行、计时采集、交付整理 | 独立会话准备环境并发布任务级 `.environment`，沿用验收判据和测量协议 |
