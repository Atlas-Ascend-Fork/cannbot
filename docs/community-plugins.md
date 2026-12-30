# 社区插件

社区插件属实验孵化性质：在社区中持续孵化演进，由贡献者看护；经充分使用验证并满足 SIG [准入标准](https://gitcode.com/cann/cannbot-skills/blob/master/docs/CONTRIBUTING.md)后，可申请升级为官方插件。本页是社区插件的清单与介绍；各插件的完整安装与使用步骤见其目录内的 `quickstart.md` 或 `README.md`，贡献入口见 [plugins-community/](../plugins-community/)。

| 插件 | 场景 |
|------|------|
| [`autoresearch`](../plugins-community/autoresearch/) | Triton Ascend / AscendC / AscendC CATLASS 算子自动优化工作区，保留 baseline、plan、edit、eval 与 keep/discard 状态机 |
| [`ascend-mega-kernel-orchestrator`](../plugins-community/ascend-mega-kernel-orchestrator/) | 昇腾融合算子开发编排器。使用 CANNBot DSL 生成融合算子，支持设计评审、交互式流水图、真机计时与独立验收。 |
| [`kernel-target-driven-rsi`](../plugins-community/kernel-target-driven-rsi/) | 使用 CostModel 依次探索数学图、数据流与切分方案，并通过 CANN Bench 验证 Ascend C 算子候选 |
| [`ascendc-port-orchestrator`](../plugins-community/ascendc-port-orchestrator/) | AscendC 算子跨代际移植与反向算子生成 |
| [`ascendc-ops-perf-evolution`](../plugins-community/ascendc-ops-perf-evolution/) | 已有 Ascend C 内核与 ops 仓库算子的多轮性能进化优化 |
| [`openPangu-aoa`](../plugins-community/pangu-aoa/) | openPangu-aoa（Ascend Optimization Agent）：openPangu 亲和的 AscendC 算子生成与调优，含执行技能与策略 RSI 训练闭环 |
| [`catlass-python-generator`](../plugins-community/catlass-python-generator/) | CATLASS Python DSL 算子设计、开发、基准测试、优化与知识沉淀（门禁引导工作流） |
| [`collaborative-agent-kernel-evolution` (CAKE2)](../plugins-community/collaborative-agent-kernel-evolution/) | AscendC 算子生成、评估与进化式性能优化 |
| [`model-train-precision-diagnose`](../plugins-community/model-train-precision-diagnose/) | PyTorch on Ascend NPU 训练精度异常诊断 |
| [`model-recommend-infer-optimize`](../plugins-community/model-recommend-infer-optimize/) | 推荐 / 搜索 / 排序 / 视觉编码类模型的整网推理优化（条目 0-14 + 双门禁持续优化循环，内置 GE_SESSION_DEMO 框架） |
| [`tilelang2ascendc-ops-generator`](../plugins-community/tilelang2ascendc-ops-generator/) | Ascend C 算子自动生成（双路径设计表达 + AscendC 转译） |
| [`triton-auto-evolve`](../plugins-community/triton-auto-evolve/) | Triton-Ascend 算子多轮自动优化 |
| [`triton-optimizer`](../plugins-community/triton-optimizer/) | Triton Ascend NPU 算子优化与 PyTorch 算子转换 |
| [`shmem-ops-generator`](../plugins-community/shmem-ops-generator/) | Ascend SHMEM 通信与通算融合算子开发、正确性验证、性能评测与优化 |
| [`ops-qa-suite`](../plugins-community/ops-qa-suite/) | Ascend C 算子仓库 QA 检测（文档质量、UT、CMake、列表一致性、断链、Issue、错误码治理） |

## openPangu-aoa

openPangu-aoa（**openPangu + AOA / Ascend Optimization Agent**）提供核心框架：

- **`ascendc-op-develop`**：执行技能入口与核心脚本，覆盖算子分析、PMU 诊断、流水/同步检查、验收与结果绑定。
- **`pangu-rsi`**：训练方法入口与单算子策略卡 RSI 控制器。

知识正文、策略卡、示例、契约探针、工作流 references、成本模型数据和测试夹具需由内容包提供；敏感配置与凭据不分发。安装与范围说明见 [quickstart.md](../plugins-community/pangu-aoa/quickstart.md) 与 [README.md](../plugins-community/pangu-aoa/README.md)。

```bash
npx @cannbot-plugin/cannbot@latest install pangu-aoa --tool claude --target /path/to/ascendc-project
```

## ascendc-port-orchestrator

面向 AscendC 算子的移植编排插件，提供三个入口：

- **跨代际移植**（`ascendc-cross-gen-port`）：把已有算子移植到不同代际目标架构（如 Ascend910C/V220 → Ascend950PR/V300，或 → Atlas 300I Duo / Ascend310P3）。目标架构用自然语言指定，来源架构由代码分析自动识别。
- **轻量迁移**（`ascendc-cross-gen-migration`）：无 golden 输入或希望基于已有算子修改后快速迁移时使用，全程免交互自动推进。
- **正向→反向生成**（`ascendc-backward-gen`）：由可微 PyTorch 正向规格生成并验证 AscendC 反向（梯度）算子。

安装见 [quickstart.md](../plugins-community/ascendc-port-orchestrator/quickstart.md)。

## ascendc-ops-perf-evolution

面向已有 Ascend C 内核或 ops 仓库算子的性能优化，支持基线评估、多轮变体生成与评测、最佳方案验证及进化优化报告输出。安装与使用见 [quickstart.md](../plugins-community/ascendc-ops-perf-evolution/quickstart.md)。

## collaborative-agent-kernel-evolution (CAKE2)

从算子描述生成并评估 AscendC 实现，支持多轮进化式性能优化。该社区插件在 Claude Code marketplace 中以 `cake` 名称提供；安装与环境要求见[插件 README](../plugins-community/collaborative-agent-kernel-evolution/README.md)。

## model-train-precision-diagnose

定位 PyTorch on Ascend NPU 训练过程中的精度异常：先确认复现条件与运行环境，再缩小问题范围、定位首个差异或异常，最后由独立 Reviewer 复核证据闭环，输出 Node / Rank / Step / Module / API / Tensor 级证据。

### 适用症状

| 症状 | 是否依赖外部标杆 |
| --- | --- |
| 正向 Loss、Logits 或激活出现有限值偏差 | 是 |
| 正向基本一致，反向梯度或 GradNorm 出现有限值偏差 | 是 |
| 前向、反向、Optimizer 或 Scaler 出现 NaN / Inf / Overflow | 否 |
| 固定输入、权重、Seed 与确定性设置后，两次运行仍不一致 | 否 |

### 不适用

推理精度、OOM、性能优化、非 PyTorch 训练、Checkpoint 续训轨迹对齐。

### 安装

```bash
npx @cannbot-plugin/cannbot@latest install model-train-precision-diagnose \
  --tool opencode --target /path/to/training-project
```

源码安装与各客户端（OpenCode / Codex / Claude Code / TRAE / DSH）参数见 [quickstart.md](../plugins-community/model-train-precision-diagnose/quickstart.md)。

## catlass-python-generator

CATLASS Python DSL 算子开发工作流：设计 → 开发 → 全量测试与融合 → 优化 → 交付，由只读门禁 `gate.py` 按 `ITERATIONS.md` 中的真实执行记录逐阶段把关。7 个 Skill 由 cannbot-skills 仓 `community/ops/catlass-python-*` 维护，静态知识由 cannbot-knowledge 仓 `knowledge/ops/catlass-dsl/` 原位供给，项目经验写入 `.catlass-python/knowledge/learned/`。

安装：

```bash
bash plugins-community/catlass-python-generator/init.sh project codex /path/to/workspace
```

各客户端参数、依赖布局与使用方式见 [quickstart.md](../plugins-community/catlass-python-generator/quickstart.md)。

## tilelang2ascendc-ops-generator

Ascend C 算子自动生成：双路径（ops-direct-invoke / TileLang）设计表达与 AscendC 转译优化，端到端完成算子开发。简单算子（Index / Gather / Scatter 等）走 ops-direct-invoke 工作流（Architect 设计 → Developer 实现 → Reviewer 审查）；复杂算子（Attention / MatMul / Norm / Sort 等）走 TileLang 设计表达 → AscendC 转译，内置 7 Phase 端到端工作流（含知识演进闭环）。

前置条件：Python ≥ 3.8、PyTorch ≥ 2.0、tilelang-ascend、CANN Toolkit（建议 ≥ 9.0.0）及可用 NPU 设备（Ascend 910 / 950 PR 等）。

安装（在算子工程根执行；`<tool>` 可取 `claude`、`opencode`、`codex`、`dsh`、`trae` 等）：

```bash
bash <cannbot>/plugins-community/tilelang2ascendc-ops-generator/init.sh project <tool>
```

各客户端安装参数与使用方式见 [quickstart.md](../plugins-community/tilelang2ascendc-ops-generator/quickstart.md)。

## triton-auto-evolve

Triton-Ascend 算子多智能体优化：主 Agent 多轮调度，每轮在隔离上下文中执行完整的优化流程（Phase 0-8），最终统一判定停止并输出全局最优结果。

安装（当前面向 Claude Code）：

```bash
cd plugins-community/triton-auto-evolve && bash init.sh project claude
```

使用方式与配置见 [README.md](../plugins-community/triton-auto-evolve/README.md)。

## triton-optimizer

Triton Ascend NPU 算子优化与转换工作流：优化入口 `triton-npu-optimize` 按 canonical baseline + 多轮 round 迭代，经过正确性与性能门禁推进；转换入口 `triton-npu-convert` 以 spec-first 方式将 PyTorch 算子转换为 Triton Ascend NPU 实现并完成验证。16 个 Skills 自包含于插件内，附带 workflow 状态 hooks（`.helix/`，仅 Claude Code 生效）。

安装（hooks 当前面向 Claude Code）：

```bash
cd plugins-community/triton-optimizer && bash init.sh project claude
```

各客户端安装参数与使用方式见 [quickstart.md](../plugins-community/triton-optimizer/quickstart.md)。

## model-recommend-infer-optimize

推荐 / 搜索 / 排序 / 视觉编码类模型的整网推理优化工作流。主 agent 按条目 0-14 推进：环境基线与依赖台账 → 模型结构与显存分析 → 单卡基线 → 并发与限核策略 → 精度基线门禁 → 性能分析与四项专项（三表 + bound 判定）→ 分层优化（GE 图模式、既有算子与图适配含 FA 族、多线程与图并行、访存、融合规划、Kernel 生成、自定义算子）→ 回归验收；随后进入一轮一动作的持续优化循环，每轮都要同时过精度与性能双门禁，并落 `perf_ledger.json` / `loop_state.json` 双台账。

- **Skill 位置**：18 个原子 Skill 维护在 `cannbot-skills` 仓 `community/model/`（`model-recommend-*`），由 `plugin-sources.json` 引用；插件内只保留编排资产（primary agent、4 个 subagent、workflow、hooks、templates、tests）与内置 `framework/GE_SESSION_DEMO`（Apache-2.0）。
- **执行基座**：onnx 路径走内置 GE_SESSION_DEMO（`compile.sh` 产出 `GEsession_test_acl`）；pytorch / HuggingFace 路径用模型自身脚本 + `torch_npu`，当前为**实验性**，条目 1/2/3/5 需自备等价脚本。
- **前置防护**：hooks 只挂 `Edit|Write|MultiEdit`，用于 onnx 原图零改动、状态文件 primary 独占写、只读角色越界拦截；这是前置防护而非沙箱，Bash 写入不受控。

安装（项目级会自动把执行框架复制到工程根）：

```bash
git submodule update --init --recursive --depth 1 vendor/cannbot-skills
cd plugins-community/model-recommend-infer-optimize && bash init.sh project opencode    # 或 claude / codex / trae / dsh ...
```

各客户端安装参数、框架落位与常见问题见 [quickstart.md](../plugins-community/model-recommend-infer-optimize/quickstart.md)。

## ops-qa-suite

Ascend C 算子仓库（ops-math / ops-nn / ops-transformer / ops-cv）QA 检测套装：文档质量（31 项）、UT 缺失分析与全量执行、CMake 配置（9 种）、op_list / op_api_list 一致性、Examples 缺失与测试、Markdown 断链检查与修复、GitCode Issue 自动生成，以及错误码开发 / 只读审计 / 授权整改（基于 `cann-error-code-standard` 基准）。11 个内置 Skill 随 `.opencode` 覆盖层（commands / scripts / templates / config）整体安装，`gitcode-toolkit` 等 3 个共享 Skill 由 cannbot-skills 仓维护并经 `plugin-sources.json` 引用。

本插件以**目标项目为运行单元**（覆盖层与 reports 输出均在项目内），仅支持 project 级安装：

```bash
git submodule update --init vendor/cannbot-skills
cd plugins-community/ops-qa-suite && bash init.sh project opencode /absolute/path/to/target-project
```

扫描命令、报告口径与能力矩阵见[插件 README](../plugins-community/ops-qa-suite/README.md)。

## autoresearch

自包含的算子内核迭代优化工作区，提供 Claude Code / OpenCode 的 `/autoresearch` 入口、hooks、诊断 Agent、KernelVerifier、批处理及本地/远端 worker。运行时按原有项目根目录布局安装，状态机与评测流程保持不变。

```bash
bash plugins-community/autoresearch/init.sh project claude /path/to/project
cd /path/to/project
python -m pip install -e .
```

使用 OpenCode 时将 `claude` 改为 `opencode`；仅启动 HTTP worker 才需 `.[worker]`。源码安装不需要初始化 Skills 子模块。该工作流依赖两个客户端专属适配器，不提供其他客户端或全局安装。安装与复用现有工作区的细节见 [quickstart.md](../plugins-community/autoresearch/quickstart.md)。
