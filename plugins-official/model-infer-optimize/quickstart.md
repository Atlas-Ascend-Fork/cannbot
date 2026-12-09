# NPU 模型推理优化快速入门

## 概述

`model-infer-optimize` 是 NPU 模型推理端到端优化 plugin，入口按意图分流两条互补流程：

- **基础流程**：`workflows/optimize-workflow.md`，编排 `model-infer-analyzer` / `model-infer-implementer` / `model-infer-reviewer`，从零适配并按固定阶段（并行策略、KVCache/FA、融合算子、量化适配、图模式）优化到可运行 baseline。
- **探索流程**：`workflows/sota-approach-workflow.md`，编排 `model-infer-sota-*` 六个 Subagent，在已有 baseline 之上由 profiling 驱动、多方向发现候选、Plan/round 自循环收敛，按需调用多流、预取 等单点优化。

无 baseline 走基础流程；已有 baseline 按"固定阶段 vs profiling 探索"分流，意图不明时先澄清。

## 一、环境搭建

### 前置条件

- 已安装 CANN Toolkit（建议 ≥ 9.0.0），具体版本配套关系请查阅 [CANN Release Notes](https://www.hiascend.com/cann/document)
- 已配置 NPU 设备（支持 Ascend 910/950 PR 等芯片）

### OpenCode（推荐）

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git
cd cannbot/plugins-official/model-infer-optimize
bash init.sh
```

验证：

```bash
opencode agent list
# 应看到 9 个 agent：model-infer-analyzer / -implementer / -reviewer 及 6 个 model-infer-sota-*（scenario/profiling-instrumenter/profile-analyzer/candidate/implementer/reviewer）
```

### Codex

在 CANNBot 仓库内执行：

```bash
bash plugins-official/model-infer-optimize/init.sh project codex /path/to/target-project
```

安装器生成 `.codex/agents/*.toml` 与 `.codex/hooks.json`；在 Codex `/hooks` 中审阅并信任项目 Hook。

### 其他工具

<details>
<summary>Claude Code</summary>

**Plugin Marketplace**

```text
# 注册 marketplace（首次，GitCode 仓库需完整 URL）
/plugin marketplace add https://gitcode.com/cann/cannbot.git

# 安装插件
/plugin install model-infer-optimize@cannbot
/reload-plugins
```

Marketplace 安装还需在目标项目接入知识库：先读取目标项目已有的 `.cannbot/knowledge.env`，沿用其中的 `CANNBOT_KNOWLEDGE_ROOT` 和 `CANNBOT_KNOWLEDGE_PROFILE`，执行 `bash /path/to/existing-knowledge/install.sh claude /path/to/target-project <existing-profile> --knowledge-root /path/to/existing-knowledge --skip-repository-update`。没有配置时，先克隆 `https://gitcode.com/cann/cannbot-knowledge.git`，用实际检出路径和 `consumer` 模式安装。不要为重装插件更换已有知识库或降级 contributor。

安装后新开会话，或在当前会话执行 `/clear` 触发插件上下文加载。`model-infer-optimize` 是主对话入口，会把 AGENTS.md 注入上下文，并按意图选择基础或探索工作流。

验证：

```bash
claude plugin list
# 应看到 model-infer-optimize@cannbot ✔ enabled
```

**统一安装（同时接入知识库，推荐）**

```bash
git clone --recurse-submodules https://gitcode.com/cann/cannbot.git
cd cannbot/plugins-official/model-infer-optimize
bash init.sh project claude /path/to/target-project
```

</details>

<details>
<summary>TRAE</summary>

仅支持项目级安装。

```bash
git clone --recurse-submodules https://gitcode.com/cann/cannbot.git
cd cannbot/plugins-official/model-infer-optimize
bash init.sh project trae /path/to/target-project
```

安装后自动检测 TRAE 环境，生成 `.trae/`（TRAE IDE）、`.marscode/`（TRAE Plugin）或 `.traecli/`（TRAE CLI）目录，结构与 Claude/OpenCode 基本一致。

</details>

### 验证安装

```bash
# OpenCode
opencode agent list
# 应看到 9 个 agent（3 基础 + 6 个 model-infer-sota-*）

# Claude Code
claude plugin list
# 应看到 model-infer-optimize@cannbot ✔ enabled

# TRAE
ls .trae/      # TRAE IDE
ls .marscode/  # TRAE Plugin（init.sh 自动检测）
ls .traecli/   # TRAE CLI（init.sh 自动检测）
# 应看到 skills/ agents/ cannbot-plugin.json
```

## 二、快速上手

### 启动

```bash
# OpenCode
opencode

# Claude Code
claude
```

> **TRAE 用户**：TRAE 通过 IDE、VS Code 插件或 CLI 启动。安装器会优先使用项目中已存在的 `.traecli/`、`.marscode/`、`.trae/` 或 `.trae-cn/`，都不存在时默认创建 `.trae/`。

### 模型优化示例

在目标 `cann-recipes-infer` 或模型仓中提出需求：

```text
帮我优化 deepseek-r1 模型的 NPU 推理性能
```

primary agent 会按 AGENTS.md 中的强制规则选择基础或探索工作流并按其规则推进。

## 三、安装内容

| 内容 | 说明 |
| --- | --- |
| 原子 skills（13 个） | 来自 `skills/model-infer-*`，覆盖推理优化各专项能力 |
| workflow 文档 | 基础 `optimize-workflow.md` 与探索 `sota-approach-workflow.md` |
| Subagents | `plugins-official/model-infer-optimize/agents/model-infer-*.md` |
| hooks | 角色越界保护、progress.md 读取约束、自验证检查和长任务提醒 |
| 配置入口 | `AGENTS.md` / `CLAUDE.md`，按意图选择对应工作流 |
| 知识库 | 统一安装器保留已有知识库 root/profile；新安装默认 consumer，准备查询 Skill 与索引 |

统一安装将工作流与 Hook 放在目标项目的 `.cannbot/plugins/model-infer-optimize/`，原子技能安装到对应客户端的技能目录。框架命令在实际的 cann-recipes-infer 工作目录执行，独立部署使用目标模型工程。知识库初始化失败时安装记录为 `knowledgeIndex=pending`，按终端给出的 repair 命令修复。

Claude Code 与 Codex 注册本插件的 Python Hook；其余客户端按工作流提示执行角色边界与自验证要求，不提供这些 Hook 的强制拦截。

## 四、核心工作流

```text
阶段 0：模型分析 + 性能基线
    ↓
阶段 1：并行化改造
    ↓
阶段 2：KVCache 静态化 + FA 算子替换
    ↓
阶段 3：融合算子优化
    ↓
阶段 4：量化适配（可选，用户提供 compressed-tensors 量化产物或明确要求量化时）
    ↓
阶段 5：图模式适配
    ↓
阶段 6：优化总结
```

每个阶段遵循：分析 → 方案确认 → 实施 → 验证 → 阶段总结。

## 五、可用技能（原子 skills）

| Skill | 用途 |
| --- | --- |
| `model-infer-migrator` | 框架适配与基线建立 |
| `model-infer-parallel-analysis` | 并行策略分析 |
| `model-infer-parallel-impl` | 并行切分实施 |
| `model-infer-kvcache` | KVCache + FA 优化 |
| `model-infer-fusion` | 融合算子分析与替换 |
| `model-infer-quantization` | compressed-tensors 量化适配、验证和收益评估 |
| `model-infer-graph-mode` | 图模式适配 |
| `model-infer-precision-debug` | NPU 推理精度诊断 |
| `model-infer-runtime-debug` | NPU 运行时错误诊断 |
| `model-infer-multi-stream` | 多流并行优化 |
| `model-infer-prefetch` | 权重预取 |
| `model-infer-profiling` | 按目标场景采集 profiling |
| `model-infer-perf-breakdown` | 性能数据拆解与瓶颈归因 |

端到端优化流程由 `workflows/optimize-workflow.md` 承载，由 primary agent 自动加载，不作为可独立调用的 skill 暴露。

## 六、可用 Agents

| Agent | 职责 |
| --- | --- |
| `model-infer-analyzer` | 模型分析、方案设计、并行策略推荐 |
| `model-infer-implementer` | 代码改造、调试修复、自验证 |
| `model-infer-reviewer` | 精度验证、性能对比、结构化诊断 |

## 七、常见问题

### Q: 如何查看帮助信息？

```bash
bash init.sh --help
```

### Q: 是否支持全局安装？

统一安装器当前只支持项目级安装，避免多个项目共享可变配置。

### Q: 如何更新？

```bash
# OpenCode (init.sh 方式)
cd cannbot/plugins-official/model-infer-optimize && bash init.sh

# Claude Code
/plugin update model-infer-optimize@cannbot

# TRAE
cd cannbot/plugins-official/model-infer-optimize && bash init.sh project trae

```

旧版统一安装升级时，已登记的 SuperKernel 技能会移出发现目录并保留在 `.cannbot/retired-skills/`，其他插件仍使用的技能不移除；未登记的手动安装需自行核对。Marketplace 用户需同时更新 `model-infer-skills@cannbot`。Hook 升级替换本插件旧处理器并保留用户的其他配置。

### Q: 端到端优化和单点优化如何选择？

| 场景 | 推荐方式 |
|------|---------|
| 模型从适配到性能达标的完整链路 | 端到端 plugin（`帮我优化 XX 模型的 NPU 推理性能`）|
| 已部署模型，仅需做 KVCache / FA 替换 | 直接调用 `model-infer-kvcache` skill |
| 已部署模型，仅需做并行策略分析或实施 | 调用 `model-infer-parallel-analysis` / `model-infer-parallel-impl` skill |
| 已部署模型，仅需做融合算子替换 | 直接调用 `model-infer-fusion` skill |
| 已部署模型，仅需接入 compressed-tensors 量化产物 | 直接调用 `model-infer-quantization` skill |
| 已部署模型，仅需做图模式适配 | 直接调用 `model-infer-graph-mode` skill |
| 已部署模型，仅需诊断精度或运行时错误 | 直接调用 `model-infer-precision-debug` / `model-infer-runtime-debug` skill |

> 单点 skill 由 Claude 通过描述匹配自动激活，不会触发 6 阶段端到端工作流。

---

## 总结

1. 端到端优化通过 `workflows/optimize-workflow.md` 编排 6 阶段流程，并在需要时插入可选量化阶段
2. npm 用户使用 `npx`，源码开发者使用薄 `init.sh` 入口，两者共用同一安装实现
3. `opencode` / `claude` 是核心交互指令；TRAE 打开项目后自动加载项目配置
4. 单点优化（KVCache、并行、融合算子、量化等）由 13 个原子 skill 自动激活，不进入端到端流程
5. 所有阶段通过门禁驱动，支持断点续跑与失败恢复

## SuperKernel 自动调优

完整的 SuperKernel 自动调优（候选生成、编译、测量与迭代）使用 graph-autofusion 官方的 [superkernel-auto-tune SKILL.md](https://gitcode.com/cann/graph-autofusion/blob/master/.claude/skills/superkernel-auto-tune/SKILL.md)，按 [skill-reuse-guide.md](https://gitcode.com/cann/graph-autofusion/blob/master/docs/zh/skill-reuse-guide.md) 准备完整仓库及配套 phase skills、脚本和运行环境，再从该 Skill 入口执行。仅阅读链接不等于已安装所需资源；资源不可用时明确缺失。简单开启 SuperKernel 或局部代码调整仍按当前模型实现和图模式文档处理，不自动升级为完整调优任务。
