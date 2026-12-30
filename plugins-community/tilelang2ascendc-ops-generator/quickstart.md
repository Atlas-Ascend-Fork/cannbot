# CANNBot Ascend C 算子自动生成快速入门指南

## 概述

Ascend C 算子自动生成模式适用于**从 PyTorch Model 自动生成 Ascend C Kernel**场景，支持双路径：简单算子走 ops-direct-invoke 工作流（Architect 设计 → Developer 实现 → Reviewer 审查），复杂算子走 TileLang 设计表达 → AscendC 转译优化，端到端完成算子开发。

### 工作流

```
Phase 0: 参数确认 + 算子分类  (解析输入，判定简单/复杂路径)
Phase 1: 环境准备 + 工程初始化  (复制算子文件 + 初始化 kernel 工程)
Phase 2: Case 精简           (tilelang2ascend-case-simplifier)
Phase 3: 设计表达            (分支)
  ├─ 简单算子: 架构设计 + 设计串讲 (ops-direct-invoke: DESIGN.md + PLAN.md + WALKTHROUGH.md)
  └─ 复杂算子: TileLang 设计  (tilelang2ascend-tilelang-designer + 退化检测 + 迭代
                               + 强制性能迭代，产出 perf_tuning/)
Phase 4: AscendC 生成与验证   (分支)
  ├─ 简单算子: 开发实现 + 代码审查 + 修复循环 (ops-direct-invoke: 渐进式开发 + REVIEW.md + 最多3轮修复)
  └─ 复杂算子: 转译          (tilelang2ascend-translator + 退化检测 + 迭代)
Phase 5: 性能分析            (ops-profiling --quick 模式，只做测量与归档)
Phase 6: 全量验证
Phase 7: Trace 记录 + 知识演进  (tilelang2ascend-trace-recorder: trace.md →
                                经 tilelang2ascendc-knowledge 的 record 写入项目暂存库
                                .tilelang2ascendc/knowledge/learned/，供后续任务与
                                固定知识 cannbot-knowledge 一起检索)
```

### 算子分类路由

| 路径 | 算子类型 | Skill 链 |
|------|---------|---------|
| 简单算子 | Index, IndexPut, Gather, Scatter, Nonzero, RepeatInterleave, EmbeddingDenseBackward | ops-direct-invoke（Architect → Developer → Reviewer） |
| 复杂算子 | Attention, MatMul 变体, Convolution, Norm 变体, Sort, TopK, 多输入融合 | tilelang2ascend-tilelang-designer → tilelang2ascend-translator |

## 一、环境搭建

### 前置条件

- 已安装 Python 3.8 或更高版本
- 已安装 PyTorch 2.0 或更高版本
- 已安装 TileLang-Ascend 编译器
- 已安装 CANN Toolkit（建议 ≥ 9.0.0），具体版本配套关系请查阅 [CANN Release Notes](https://www.hiascend.com/cann/document)
- 已配置 NPU 设备（支持 Ascend 910/950 PR 等芯片）
- 已安装 OpenCode、Claude Code、Codex、DeepSeek Harness（DSH）、TRAE、Cursor、Copilot、CodeArts 等受支持的 AI 编程工具

### 安装 TileLang-Ascend 编译器

```bash
git clone https://github.com/tile-ai/tilelang-ascend.git
cd tilelang-ascend
git checkout ce41146309e43fdd2d8f492f33bc469ed2a2b6e2
prs=(
  1573  # atomic-add
  1754  # active dimensions
  1755  # scope-kill
  1756  # 2D subregion copy
  1757  # FloorDiv/FloorMod
  1758  # BF16 scalar cast
  1759  # im2col
  1761  # 多维 scalar offset
  1774  # copy alignment
)
for pr in "${prs[@]}"; do
  git fetch origin "refs/pull/${pr}/merge"
  git cherry-pick -m 1 FETCH_HEAD
done
git submodule update --init --depth 1 3rdparty/catlass 3rdparty/pto-isa 3rdparty/shmem
git submodule update --init --depth 1 --recursive 3rdparty/tvm
bash install_ascend.sh
source set_env.sh
python -c 'import tilelang, torch, torch_npu; print(tilelang.__file__)'
```

### 安装

安装器支持 8 个工具、两级安装范围。**目标目录可省略，默认当前工作目录**；也可用位置参数或 `--target` 显式指定。

| 工具 | `tool` 参数 | 项目级 | 全局级 | 项目级安装位置 |
| --- | --- | --- | --- | --- |
| OpenCode | `opencode` | ✅ | ✅ | `.opencode/{skills,agents,hooks}/` |
| Claude Code | `claude` | ✅ | ✅ | `.claude/{skills,agents,hooks}/` |
| Codex | `codex` | ✅ | ✅ | `.agents/skills/` + `.codex/agents/` |
| DSH | `dsh` | ✅ | ✅ | `.dsh/{skills,agents}/` + 项目根 `asc-devkit/` 软链 |
| TRAE | `trae` | ✅ | ❌ | `.trae/{skills,agents}/` |
| Cursor | `cursor` | ✅ | ✅ | `.cursor/{skills,agents,hooks}/` |
| Copilot | `copilot` | ✅ | ✅ | `.github/{skills,agents,hooks}/` |
| CodeArts | `codearts` | ✅ | ✅ | `.codeartsdoer/{skills,agents,hooks}/` |

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot

# 缺省：装到当前目录（在算子工程根执行）
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project dsh

# 显式指定目标目录：位置参数或 --target 均可
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project codex /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project codex --target /path/to/your/operator-project
```

> 本插件共 21 个 Skill：20 个来自子模块 `vendor/cannbot-skills`，1 个
> （`tilelang2ascendc-knowledge`）为插件本地。普通 `git clone` 即可，`init.sh` 会自动执行
> `git submodule update --init --recursive vendor/cannbot-skills`；离线或 CI 场景仍可使用
> `git clone --recurse-submodules ...` 获得完全可复现的 checkout。
>
> 安装时会默认把 `cannbot-knowledge` clone 到 `<cannbot>/vendor/cannbot-knowledge`，
> 并调用知识仓安装器构建索引、写入项目 `.cannbot/knowledge.env`。知识不可用时安装继续，
> 只标记为 degraded；需要严格失败时加 `--strict-knowledge`。
>
> 项目级安装把 skill / agent / 配置写入目标目录；全局级写入各工具的用户配置根（见下表），此时目标目录参数会被忽略。
> 安装结束会逐个校验依赖 Skill 是否可达（缺失或断链会报错并以非零码退出），全部通过才返回 0。
> 安装器只替换自己创建的条目：目标目录里同名的用户软链、真实文件/目录会被保留并告警，不会被删除。
> Claude 的 `settings.json` 只合并本插件的 hook，其余设置原样保留；首次改动前备份为 `settings.json.bak.<时间戳>`。
> 工程已有的 `CLAUDE.md` / `AGENTS.md` 同样保留，编排协议改写到工具配置目录下（如 `.claude/CLAUDE.md`）。其中只有 Claude Code 会加载 `.claude/CLAUDE.md`；AGENTS.md 类工具只读工程根，安装器会提示「编排协议未生效」并给出合并命令。
> 全局级遇到已有的用户指令文件（如 `~/.claude/CLAUDE.md`、`~/.codex/AGENTS.md`）时按受管块合并，只替换本插件的那一段；首次改动前同样留有 `.bak.<时间戳>` 备份。早期版本整份写入的副本（以插件 frontmatter 开头）替换前也先备份；指令文件是软链时内容写进它指向的真实文件。
> Codex / DSH 的项目根默认取最近的 `.git` 祖先（可用 `CANNBOT_PROJECT_ROOT` 覆盖）；显式传入目标目录时以参数为准。

全局级安装位置：

| 工具 | 全局根 |
| --- | --- |
| OpenCode | `~/.config/opencode` |
| Claude Code | `~/.claude` |
| Codex | `~/.agents/skills/` + `~/.codex/` |
| DSH | `$DSH_HOME`（默认 `~/.dsh`） |
| Cursor | `~/.cursor` |
| Copilot | `~/.copilot` |
| CodeArts | `~/.codeartsdoer` |

### 知识库（固定 + 暂存）

安装器区分两套知识，读取和写入边界不同：

| 知识 | 默认位置 | 权限 | 写入方式 |
|---|---|---|---|
| 固定知识 | `<cannbot>/vendor/cannbot-knowledge` | 只读 | 只通过人工 PR 更新，安装器不写 |
| 插件暂存知识 | `<plugin>/knowledge` → `<config>/knowledge` | 内置只读 | 随插件版本发布 |
| 项目暂存副本 | `<project>/.tilelang2ascendc/knowledge/` | 只写 `learned/` | Phase 7 经 `tilelang2ascendc-knowledge` 记录 |

安装选项：

| 选项 | 作用 |
|---|---|
| `--knowledge-root <path>` | 使用已有知识仓，或在该路径 clone 新 checkout |
| `--no-knowledge` | 跳过固定知识安装，仅保留插件暂存知识 |
| `--knowledge-update` | 显式 `git pull --ff-only` 更新已存在的知识仓（默认不更新） |
| `--knowledge-platform <id>` | 写入 `.cannbot/knowledge.env` 的默认平台；必须是知识仓注册值（如 `a2`、`a3`、`950`），Ascend 910B 对应 `a2` |
| `--strict-knowledge` | 固定/暂存知识不可用时以退出码 2 失败 |

固定知识的检索 Skill 由知识仓安装器以 **consumer** 模式安装
（`knowledge-query` + `ascendc-api-knowledge-query`）。需要向知识仓贡献时，在
`vendor/cannbot-knowledge` 中单独执行 `bash install.sh <tool> <project> contributor`。
插件安装器不会自动写入 `cannbot-knowledge`。

#### Claude Code

本插件目前没有登记在仓库的 Plugin Marketplace 里，请用 `init.sh` 安装：

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project claude   # 项目级
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh global claude    # 全局级
```

#### 其他工具

<details>
<summary>OpenCode</summary>

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project opencode                  # 项目级（默认，当前目录）
bash init.sh project opencode /path/to/proj    # 项目级，指定目录
bash init.sh global opencode                   # 全局级
```

</details>

<details>
<summary>Codex</summary>

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project codex
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh global codex    # 全局级
```

安装后在项目根生成 `.agents/skills/`（Skill 索引）与 `.codex/`（`agents/*.toml` 自定义 Agent 和 `AGENTS.md`）——Codex 的技能根与配置根是分开的；全局级分别落在 `~/.agents/skills/` 与 `~/.codex/`。

> 项目级安装**不会覆盖**工程已有的 `AGENTS.md`（所有工具一致）：Codex 只读工程根，写到 `.codex/AGENTS.md` 的编排协议**不会生效**。安装器会给出合并命令 `cat .codex/AGENTS.md >> AGENTS.md`（追加的是按本工程渲染好的副本），也可改用 `global` 级安装。

</details>

<details>
<summary>DeepSeek Harness（DSH）</summary>

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project dsh
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh global dsh     # 全局级
```

安装后在项目根生成 `.dsh/`（项目级）或 `$DSH_HOME/`（全局级，默认 `~/.dsh`），包含 `skills/`、`agents/` 和 `AGENTS.md`。
项目级还会在项目根创建指向 asc-devkit 的软链 `asc-devkit/`（同 OpenCode）：`AGENTS.md` 与 Skill 都按项目根的相对路径 `asc-devkit/docs/…` 引用官方文档。

> 同 Codex：项目级不会覆盖已有的 `AGENTS.md`（此时插件编排协议不加载，需要手动合并）。DSH 没有命名 Agent 注册机制，`.dsh/agents/` 下的文件是角色定义参考，子 Agent 由 prompt 驱动。
>
> `global dsh` 会以受管块方式写入 `$DSH_HOME/AGENTS.md`：保留文件里已有的用户内容与 `dsh/install.sh` 的派发协议块，重复安装不会重复追加。

</details>

<details>
<summary>TRAE</summary>

仅支持项目级安装。

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project trae
```

> 仅支持 Trae CLI；如使用 Trae IDE，需要在对话框手动创建智能体。

</details>

<details>
<summary>Cursor</summary>

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project cursor                    # 项目级
bash init.sh project cursor /path/to/proj      # 项目级，指定目录
bash init.sh global cursor                     # 全局级
```

安装后在目标目录生成 `.cursor/` 目录（项目级）或 `~/.cursor/` 目录（全局级），包含 skills/、agents/ 和 AGENTS.md。

</details>

<details>
<summary>Copilot</summary>

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project copilot                   # 项目级
bash init.sh project copilot /path/to/proj     # 项目级，指定目录
bash init.sh global copilot                    # 全局级
```

安装后在目标目录生成 `.github/` 目录（项目级）或 `~/.copilot/` 目录（全局级），包含 skills/、agents/ 和 AGENTS.md。

</details>

<details>
<summary>CodeArts</summary>

```bash
git clone https://gitcode.com/cann/cannbot.git ~/cannbot
cd /path/to/your/operator-project
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/init.sh project codearts                  # 项目级
bash init.sh project codearts /path/to/proj    # 项目级，指定目录
bash init.sh global codearts                   # 全局级
```

安装后在目标目录生成 `.codeartsdoer/` 目录（项目级）或 `~/.codeartsdoer/` 目录（全局级），包含 skills/、agents/ 和 AGENTS.md。

</details>

#### DeepSeek Harness（DSH）附加说明

DSH 的使用分两部分，第二部分可选：

1. **默认安装面**：`bash init.sh project dsh`（或指定目录）即可。Skill 落在 DSH 原生根 `<项目根>/.dsh/skills/`，角色定义落在 `<项目根>/.dsh/agents/`，`AGENTS.md` 由 DSH 原生加载。项目级安装不会修改 `$DSH_HOME` 下的任何配置。
2. **可选：DSH 派发协议适配器**。DSH 没有命名 Agent 注册机制，Orchestrator 需要按"读取角色定义正文 → 连同任务输入作为子代理 prompt"的方式派发。如需把这段协议写入 DSH 用户级指令：

```bash
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/dsh/install.sh --dsh-home "${DSH_HOME:-$HOME/.dsh}"
```

   该脚本只在 `$DSH_HOME/AGENTS.md` 写入一个受管标记块——**只有 DSH 读取该文件**，不影响 Claude Code / Codex / OpenCode / TRAE；执行幂等，可随时卸载：

```bash
bash ~/cannbot/plugins-community/tilelang2ascendc-ops-generator/dsh/uninstall.sh --dsh-home "${DSH_HOME:-$HOME/.dsh}"
```

   DSH 的指令文件是用户级的（DSH 未提供项目级配置通道），因此该受管块对本机所有 DSH 会话生效；块内自带"仅当项目根存在 `.dsh/agents/` 时适用"的限定。详见 [dsh/README.md](dsh/README.md)。

   若之后重装 `global dsh`，安装器会保留该受管块，无需手动重装适配器。

#### Codex / DSH 适配边界

| 部件 | OpenCode / Claude / TRAE / Cursor / Copilot / CodeArts | Codex | DSH |
| --- | --- | --- | --- |
| Skill 索引与路由 | 原生目录 + 逐项符号链接 | ✅ `.agents/skills/` | ✅ `.dsh/skills/` |
| Agent | 原生 subagent 注册 | ✅ `.codex/agents/*.toml` 自定义 Agent | ⚠️ 仅角色定义参考（子 Agent prompt 驱动） |
| Hook（文档门禁 / 精度门禁） | Claude settings.json / OpenCode plugin（TRAE / Cursor / Copilot / CodeArts 未适配） | ❌ 未适配 | ❌ 未适配（DSH 无项目级 hook 机制） |
| 主配置 AGENTS.md | 目标目录 / 配置根 | ✅ 项目根 / `~/.codex` | ✅ 项目根 / `$DSH_HOME` |
| 编排协议加载位置（项目级） | Claude：工程根 `CLAUDE.md` 与 `.claude/CLAUDE.md` 都加载；其余工具同 Codex | ⚠️ 只读工程根 `AGENTS.md`：工程已有该文件时，写到 `.codex/AGENTS.md` 的协议不生效，需按安装器提示手动合并 | ⚠️ 同 Codex（`.dsh/AGENTS.md` 不被读取） |
| asc-devkit 本地文档软链 | 项目根 / 配置根（全局级） | ✅ 项目根 | ✅ 项目根 |

Codex / DSH / TRAE / Cursor / Copilot / CodeArts 下的文档门禁与精度门禁未适配为 hook，改由 `AGENTS.md`、Agent 定义与 `SKILL.md` 的 prompt 约束承担；7 Phase 工作流、Skill 调用、Agent 调度与评测脚本执行不受影响。

Claude 的 `settings.json` 只合并不覆盖：与本插件 hook 命令完全一致的旧条目换成安装器版本（包括清单里已经没有的事件），其余内容保留，写前备份。改过参数的旧条目视为用户内容，不会被替换，会与新条目并存（同一个门禁脚本会触发两遍），安装时会给出提示；`settings.json` 是软链时写进它指向的文件。

「编排协议加载位置」按各宿主官方文档核对（OpenCode Instructions、Codex AGENTS.md、Cursor Rules、GitHub Copilot 自定义指令）：它们只读工程根起向上的 `AGENTS.md`，不读 `.<tool>/AGENTS.md`；TRAE / CodeArts 未找到读取该位置的说明，按不加载处理。

## 二、快速上手

### 使用方式

#### 场景一：单算子生成
在交互界面中输入算子开发需求：

```
生成ascendC算子，npu=0，算子描述文件为 /path/to/op/model.py，输出到 /path/to/output/op_name/
```

CANNBot 会自动调度 tilelang2ascendc-kernel-generator 按 7 Phase 流程执行：
1. 解析参数、判定算子类型（简单/复杂）
2. 准备环境、初始化 kernel 工程
3. 精简测试用例（≤ 10 个代表性 case）
4. 设计表达（简单算子走 ops-direct-invoke 架构设计 + 设计串讲，复杂算子做 TileLang 设计）
5. AscendC 生成与验证（简单算子走开发实现 + 代码审查 + 修复循环，复杂算子走转译 + 迭代验证）
6. 性能分析（对比 reference 和 ascendc）
7. 全量用例验证 + 生成 trace.md 并完成知识演进（项目暂存库 learned/ 更新，固定知识库只读）

#### 场景二：批量性能测试

适用于对多个已生成算子进行批量性能对比测试，支持单 NPU 串行或多 NPU 并行执行。

**操作步骤**：

1. 确保每个算子目录下已有 `model.py`、`model_new_ascendc.py` 和测试用例文件
2. 执行批量测试脚本：

```bash
# <skills-root> 按工具取：.claude/skills（Claude）、.opencode/skills（OpenCode）、
# .agents/skills（Codex）、.dsh/skills（DSH）等
bash <skills-root>/ops-profiling/scripts/msprof_profile_run.sh --batch \
    --base-dir /path/to/output_performance \
    --max-jobs 7 \
    --device-start 1
```

**参数说明**：
- `--base-dir`: 包含多个算子输出子目录的根目录（必填）
- `--max-jobs`: 最大并发数（默认 7）
- `--device-start`: 起始 NPU 设备 ID（默认 1）
- `--warm-up`: 预热次数（默认 3）

### 产出物示例

```
{output_dir}/
├── model.py                  # 算子描述文件（只读）
├── <op_name>.json            # 原始测试用例文件（备份保留）
├── <op_name>.json.bak        # 原始 .json 备份
├── docs/
│   ├── DESIGN.md             # 架构设计文档（简单算子路径）
│   ├── PLAN.md               # 开发计划（简单算子路径）
│   ├── WALKTHROUGH.md        # 设计串讲记录（简单算子路径）
│   └── REVIEW.md             # 代码审查报告（简单算子路径）
├── design/
│   ├── block_level/          # Block-level 设计（复杂算子路径）
│   └── tile_level/           # Tile-level 设计（复杂算子路径）
├── kernel/                   # AscendC kernel 实现
├── model_new_tilelang.py     # TileLang 实现（复杂算子路径）
├── model_new_ascendc.py      # AscendC 实现
├── performance.json          # 性能数据
└── trace.md                  # 执行记录
```

## 三、可用技能

| Skill | 用途 | 适用路径 |
|-------|------|---------|
| `tilelang2ascend-case-simplifier` | 测试用例精简 | 所有 |
| Agent 定义内置的 3-S / 4-S 步骤 | 简单算子架构设计、开发实现、代码审查 | 简单算子 |
| `tilelang2ascendc-knowledge` | 暂存知识的检索与 Phase 7 写回 | Phase 3/4/7 |
| `tilelang2ascend-tilelang-designer` | TileLang kernel 设计表达 | 复杂算子 |
| `tilelang2ascend-translator` | TileLang→AscendC 转译 | 复杂算子 |
| `tilelang2ascend-operator-project-init` | Kernel 工程初始化 | 所有 |
| `ops-profiling` | 性能测试分析（--quick 模式） | 所有 |
| `tilelang2ascend-trace-recorder` | 执行记录生成 | 所有 |

## 四、常见问题

### Q: 如何查看帮助信息？

```bash
bash init.sh --help
```

### Q: 支持全局安装吗？

支持。OpenCode / Claude Code / Codex / DSH / Cursor / Copilot / CodeArts 均支持 `global` 级安装，写入各自用户配置根；TRAE 仅支持项目级。global 与项目级可共存，项目级优先。

### Q: 目标目录可以省略吗？

可以。省略时安装到当前工作目录；也可用位置参数（`init.sh project codex /path/to/proj`）或 `--target` 指定。全局级安装忽略目标目录。

### Q: 简单算子和复杂算子有什么区别？

简单算子（Index, Gather, Scatter 等）走 ops-direct-invoke 工作流：Architect 架构设计 → Developer 渐进式开发 → Reviewer 代码审查（100分制评分 + 修复循环）。复杂算子（Attention, MatMul, Norm, Sort 等）需要先做 TileLang 设计表达，再转译为 AscendC 代码。

### Q: TileLang 验证失败了怎么办？

TileLang 功能验证默认必须执行并通过。只有对照实验证明属于 TileLang 编译器/框架底层不支持时才允许跳过，并要在 trace.md 记录证据。TileLang 包不完整、远端评测环境连不上、NPU 设备无权限属于环境问题，流程会停止并报告，不会自行跳过。

### Q: AscendC 验证迭代上限是多少？

A 类（编译/运行错误）最多 5 次，D 类（精度不匹配）最多 12 次（D-1 阶段 7 次 + D-2 阶段 5 次）。超过上限后停止并报告当前状态。简单算子的代码审查修复循环最多 3 轮。

---

## 总结

1. 从 PyTorch Model 出发，支持双路径（简单/复杂）端到端完成算子开发
2. 使用 `init.sh` 脚本一键安装，支持 OpenCode / Claude Code / Codex / DSH / TRAE / Cursor / Copilot / CodeArts 八个工具，项目级与全局级（TRAE 仅项目级）
3. 7 Phase 工作流（含 Phase 7 知识演进闭环），自动算子分类路由，退化检测，迭代修复
4. 产出物包含设计文档/设计表达、kernel 代码、性能报告、trace 记录和演进知识库条目
