# AscendC / CANNBot-DSL 性能调优快速入门

使用 `ops-perf-optimize-workflow` 调优具体的 AscendC 算子或 CANNBot-DSL 程序，迭代完成测量基线、分析瓶颈、修改实现，并用原功能用例和性能用例验证交付版本。你可以让它连续完成调优，也可以在分析或试改后暂停，审阅结果再继续。

本文面向使用者，说明如何安装、发起任务、查看进展和理解结果。执行入口见 [ops-perf-optimize-workflow](skills/ops-perf-optimize-workflow/SKILL.md)。

支持两种使用方式：**自动化调优**由工作流按已确认目标连续推进；**交互式调优**由用户通过多轮对话查看证据、选择方向、调整约束并决定何时继续。两者共用已安装的 Skills。

主 Agent 在同一上下文中分析瓶颈、开发、采集候选性能并选版。基线评估和后处理通常各委派一次。独立实验和范围明确的局部编码可按需交给子代理，主 Agent 根据任务选择模型和思考强度，收回代码后自己验证。客户端不支持子代理时可以直接完成同一流程。

基线采集期间即可分析和准备隔离实验，正式选版前需完成基线验收。实验可以并行准备、异步返回，设备上的计时互斥。支持[按 ID 登记实验](skills/ops-perf-optimize-workflow/workflows/references/state-reporting.md#并行实验)和[批量短测](skills/ops-perf-implementation/references/fast-screen.md)。主 Agent 根据短测筛选方向，再逐个正式验证。恢复时先执行 `workflow_state.py verify`，再用 `inspect --brief` 查看进度。失效的探索附件会告警，正式验收依据失效须补证。工作流可直接复用已核验的[结构化记录](skills/ops-perf-optimize-workflow/workflows/references/state-reporting.md#四阶段保存点)，交付时查看 `VERIFY_REPORT.md`。

工作流完成后，查看报告中的交付版本、功能与性能实测和目标差距。优化目标暂未达到时，也可以交付已验收的最佳版本。主 Agent 会说明停止原因、哪些结论适用于交付版本，以及哪些尚未确认。

## 1. 安装

**安装时target目录必须是agent-cli的运行目录**。安装脚本会把 Skills、`AGENTS.md` 和 `.cannbot/` 资产写入target目录，同时完成知识库、理论建模工具Opmodel、参考仓库等资产的初始化，因此如果target和后续agent-cli运行目录不是同一目录，可能会导致相关资产无法被cli访问，导致效果不及预期。

### npx 安装（推荐）

```bash
npx @cannbot-plugin/cannbot@latest install ops-perf-optimize --tool opencode --target /path/to/your/tuning-project
```

`--tool` 可选 `opencode`、`claude`、`codex`、`dsh`、`pi` 或 `hermes`。

### 源码安装

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git
bash /path/to/cannbot/plugins-official/ops-perf-optimize/init.sh project opencode /path/to/your/tuning-project
```

客户端参数可选 `opencode`、`claude`、`codex`、`dsh`、`pi` 或 `hermes`。

### 同一项目的多个测试目录

安装前可在项目根执行 `export CANNBOT_PROJECT_ROOT="$PWD"`，将各测试目录作为独立 target。安装器按仓库和实际提交版本复用项目 `.cannbot/dependencies/ops-perf-optimize/.shared/` 下的只读依赖。知识库启用索引时仅复用 Git 对象，索引、资源和工作文件留在各 target 内。已有自定义知识库按原配置使用。不设置该变量时沿用每个 target 独立安装。

### 验证安装

在安装目标目录启动客户端，说“用 `ops-perf-install-check` 检查工作流安装”。

Skill 的输出参考如下。

> **OpenCode 工作流安装完整**
>
> - 找到了安装清单中的全部 Skills。
> - `AGENTS.md` 和 `perf-optimize` Agent 入口都已就位。
> - 知识库可用，索引中有 12,233 张卡片。
> - OpModel 可用，版本为 `0.3.4.dev2`。

## 2. 发起任务

| 使用方式 | 适用场景 | 如何发起 |
|---|---|---|
| 自动化调优 | 目标和约束明确，希望连续完成调优与交付 | 提供完整请求或已确认的 `optimization-request.json` |
| 交互式调优 | 希望先理解原理、审阅瓶颈，再逐步选择和验证方案 | 每次说明本步任务、约束和暂停点，参考本节末的多轮对话示例 |

### 使用方式一：自动化调优

直接用自然语言描述即可。建议明确写出代码、目标 SoC、用例、功能模式、优化目标、Python、CANN 和输出目录。输入确认后，工作流按用户目标和实测反馈连续推进；出现需要人工决策的缺口时仍会报告。

启动时可选择是否知识回流：保存本轮经验供后续调优使用，预计额外耗时约半小时；选择不需要则跳过，其他优化与验收照常。

开启后按后处理的[知识回流步骤](skills/ops-perf-postprocess/SKILL.md#知识回流按启动时的用户选择)整理：语料放在独立任务目录，本地优先用软链接复用原件；经验卡写到本地知识仓对应语言的 `runbooks/performance/`，经知识仓维护流程更新索引并验证召回。外部投稿沿用用户已有授权。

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
