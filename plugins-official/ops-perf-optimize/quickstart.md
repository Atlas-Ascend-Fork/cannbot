# AscendC / CANNBot-DSL 性能调优快速入门

使用 `ops-perf-optimize-workflow` 调优具体的 AscendC 算子或 CANNBot-DSL 程序，迭代完成测量基线、分析瓶颈、修改实现，并用原功能用例和性能用例验证交付版本。你可以让它连续完成调优，也可以在分析或试改后暂停，审阅结果再继续。

本文面向使用者，说明如何安装、发起任务、查看进展和理解结果。执行入口见 [ops-perf-optimize-workflow](skills/ops-perf-optimize-workflow/SKILL.md)。

支持两种使用方式：**自动化调优**由工作流按已确认目标连续推进；**交互式调优**由用户通过多轮对话查看证据、选择方向、调整约束并决定何时继续。两者共用已安装的 Skills。

## 1. 安装

**安装时target目录必须是agent-cli的运行目录**。安装脚本会把 Skills、`AGENTS.md` 和 `.cannbot/` 资产写入target目录，同时完成知识库、理论建模工具Opmodel、参考仓库等资产的初始化，因此如果target和后续agent-cli运行目录不是同一目录，可能会导致相关资产无法被cli访问，导致效果不及预期。

### npx 安装（推荐）

```bash
npx @cannbot-plugin/cannbot@latest install ops-perf-optimize --tool opencode --target /path/to/your/tuning-project
```

`--tool` 可选 `opencode`、`claude` 或 `codex`。

### 源码安装

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git
bash /path/to/cannbot/plugins-official/ops-perf-optimize/init.sh project opencode /path/to/your/tuning-project
```

`--tool` 可选 `opencode`、`claude` 或 `codex`。

### 验证安装

统一安装器输出类似 `Installed ops-perf-optimize@4.1.0 for <tool>`的信息、skills/agents 数量及 quickstart 路径即表示插件安装完成。也可在目标项目确认 `.agents/skills/`（opencode/codex）或 `.claude/skills/`（claude）下的 25 个插件 Skill、`.opencode/agents/perf-optimize.md`（claude/codex 为对应 agents 目录）中的主 Agent，以及 `.cannbot/plugins/ops-perf-optimize/` 下的 hooks 资产与 `quickstart.md`；工作流定义和脚本随 `ops-perf-optimize-workflow` Skill 的 `workflows/`、`scripts/` 目录安装。完成知识仓 consumer 安装后，另有两个知识消费 Skill 及 `.cannbot/knowledge.env`。

## 2. 发起任务

| 使用方式 | 适用场景 | 如何发起 |
|---|---|---|
| 自动化调优 | 目标和约束明确，希望连续完成调优与交付 | 提供完整请求或已确认的 `optimization-request.json` |
| 交互式调优 | 希望先理解原理、审阅瓶颈，再逐步选择和验证方案 | 每次说明本步任务、约束和暂停点，参考本节末的多轮对话示例 |

### 使用方式一：自动化调优

直接用自然语言描述即可。建议明确写出代码、目标 SoC、用例、功能模式、优化目标、Python、CANN 和输出目录。输入确认后，工作流按用户目标和实测反馈连续推进；出现需要人工决策的缺口时仍会报告。

#### 提示词范例

##### 性能用例 + 现有功能用例

```text
算子基线代码目录：/path/to/xlog1py_register/。
目标 SoC：Ascend950；工程其他代际必须保留原路径。
性能用例：/path/to/performance.csv。
功能用例：/path/to/functional.csv。
优化目标：所有case达成mte2或者vec中的一条占比大于85%。
Python：/path/to/venv/bin/python；CANN 环境继承当前环境。
中间文件输出到 /path/to/output。
```

##### 性能用例 + 自动生成功能用例

```text
优化 /path/to/operator。
目标 SoC：Ascend950；工程其他代际必须保留原路径。
性能用例是 /path/to/performance.csv。
功能用例由工作流自动生成。
优化目标是所有用例mfu > 85%。
Python 使用 /path/to/venv/bin/python，CANN 环境继承当前环境。
中间文件输出到 /path/to/output。
```

### 使用方式二：交互式调优

按以下三步推进，将路径和目标 SoC 替换为实际配置。

#### Step 1：性能分析与方案生成

```text
对 /path/to/operator/，先只采集性能并分析瓶颈、输出方案，完成后暂停，等我选择再实施。
使用 ops-profiling-report 采集，结合 ascendc-perf-optimize 和 ascendc-performance-best-practices 分析。
目标 SoC：Ascend950；用例：/path/to/cases.csv；Python：/path/to/venv/bin/python。
CANN：source /path/to/Ascend/cann/bin/setenv.bash；输出到 /path/to/output/。
```

**Step 1 完成后，用户可以自主审视方案，并与 Agent 对话修改方案；确认要实施的方案后，再进入 Step 2。**

#### Step 2：按照生成的方案进行优化

```text
请对 /path/to/operator/ 做性能优化，采用审阅修改后确认的 <方案编号>。
沿用已确认的环境、用例、约束和输出目录，实施方案并验证精度与性能。
输出候选的逐 case 性能对比和精度结果，完成后暂停，等我确认再做全量验收与回集成。
```

#### Step 3：全量验收与原工程回集成

```text
使用上一步保留的可信实现，完成全量精度与性能验收，并回集成到 /path/to/operator/。
验证原工程调用方式，输出最终逐 case 性能对比、代码位置、验证报告和复现命令。
```
