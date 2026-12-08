# CATLASS 算子六阶段开发工作流：快速开始

基于 CATLASS 完成算子的接口定义、标杆构建、方案设计、代码实现、测试验收和性能调优。

通过 CANNBot 安装 `catlass-op-generator`。安装器从 cannbot-skills 的 `ops/` 接入六阶段 Skills 和共享的 `npu-arch` Skill，并从 cannbot-knowledge 提供 CATLASS 技术知识；项目中不生成私有知识副本。

三个仓库的衔接是：本仓 [工作流入口](AGENTS.md) 确定当前阶段，cannbot-skills 中对应 Skill 规定执行步骤和产物，cannbot-knowledge 提供技术依据。读取知识后回到当前阶段继续执行；设计、开发、验证和调优共用下文的设计总入口及各模板文档。

## 环境要求

- Git、Node.js ≥20；使用 npm 方式时还需 npm/npx。
- 对应客户端：OpenCode、Codex、Claude Code、TRAE 或 DSH。
- 使用工作流初始化和校验脚本时需要 Python 3，建议 3.10 或更高版本。
- 算子编译、运行另需目标架构的 CANN、CATLASS 及设备环境。安装 Skills 和知识库不代表这些运行环境已就绪。

## 源码安装（当前可用）

使用官方主仓最新 `master`，安装器自动初始化共享 Skills submodule 并下载知识库：

```bash
git clone --branch master https://gitcode.com/cann/cannbot.git /path/to/cannbot
bash /path/to/cannbot/plugins-official/catlass-op-generator/init.sh \
  project codex /path/to/workspace
```

`/path/to/workspace` 是开发项目，不是插件源码目录。安装后进入该项目启动 `codex`。
客户端参数可以替换为 `opencode`、`claude`、`trae` 或 `dsh`。不提供目标路径时默认安装到 cannbot 仓根，建议明确目标路径。

## npx 安装

```bash
npx @cannbot-plugin/cannbot@latest install catlass-op-generator \
  --tool codex --target /path/to/workspace
```

npx 默认拉取官方主仓最新源码及共享 Skills，再安装插件并下载知识库。

## 自动安装的依赖

| 仓库 | 分支 | 资源 |
|---|---|---|
| `https://gitcode.com/cann/cannbot-skills.git` | 默认匹配主仓分支，不存在时使用 `master` | `plugin-sources.json` 声明的六阶段 Skills 和 `npu-arch` |
| `https://gitcode.com/cann/cannbot-knowledge.git` | `master` | CATLASS 阶段指南、官方实现参考目录和算子知识 |

```text
<workspace>/
├── .agents/skills/catlass-op-interface # 接口确认
├── .agents/skills/catlass-op-reference # 标杆生成
├── .agents/skills/catlass-op-design   # 方案设计
├── .agents/skills/catlass-op-develop  # 实现
├── .agents/skills/catlass-op-test      # 精度与性能验收
├── .agents/skills/catlass-op-perf-tune # 瓶颈分析与优化决策
├── .agents/skills/npu-arch             # 目标 SoC 架构查询 Skill
├── .cannbot/plugins/catlass-op-generator/state_updates.md # 共用状态脚本参数
└── .cannbot/dependencies/catlass-op-generator/
    └── cannbot-knowledge/              # 技术知识库
```

Claude Code 使用 `.claude/skills/`；其他客户端使用其对应 Skill 目录。
项目配置目录下的 `cannbot-plugin.json` 记录知识库依赖路径及七个已安装 Skill 的路径。
源码入口把 Skills 链接到主仓的 `vendor/cannbot-skills/ops/`；npx 安装复制到客户端 Skill 目录，并为 Codex 生成包含七个 Skill 的原生插件。

六阶段 Skills、`npu-arch` 和知识库均为完整工作流所必需。安装后按下文检查入口与知识文件是否可读。
必需知识库不可用或缺少上述入口时，安装器返回失败；依赖检查通过前，不替换当前已安装的 Skills 和知识内容。
源码安装的 `--skills <SHA|path>` 可选择共享 Skills 版本，不改变知识库下载位置。

各阶段自行定位并完整读取所需资料，设计阶段维护标准家族与知识文件的映射及架构筛选规则。
不要求另行执行知识仓的 `install.sh`、建立通用检索索引或下载全部外部文档归档。
需要使用其他知识仓时，在启动任务中明确指定根目录，或设置 `CANNBOT_KNOWLEDGE_ROOT`；两者都指向知识**仓根目录**，不是其 `knowledge/` 子目录，不改变安装器下载依赖的位置。

## 安装验证

确认上图的七个 Skill 均有可读的 `SKILL.md`，安装后的工作流入口能读取 `state_updates.md`，再按[启动入口](AGENTS.md#启动与恢复)确定本次使用的知识仓根目录。
安装器通过 `plugin-install.json` 检查以下必需文件；使用自定义知识仓时也核对这些文件可读：

- `knowledge/ops/catlass/index.md`
- `knowledge/ops/catlass/guides/reference/precision_policy.md`
- `knowledge/ops/catlass/guides/design/stage_design_atlas_a2_a3.md`
- `knowledge/ops/catlass/guides/design/stage_design_ascend950.md`

文件存在不代表适用性已经验证。进入各阶段后按对应 Skill 完整读取所需正文，核对目标架构、状态和版本；
设计阶段的家族知识缺口按该阶段规则处理，不以其他架构卡片兜底。

## 开始开发

启动时先提供服务器及连接命令（或明确本地执行）、允许写入的工作目录，以及目标芯片与产品型号、CANN/CATLASS 和构建测试环境。Agent 直接沿用已明确提供的信息和配置，对缺项或冲突集中弹窗询问（工具不可用时文字询问），目标芯片确认后才进入 01。先只读检查环境，再初始化或恢复工作流，构建产物、日志、缓存和临时文件均留在允许的工作目录。

环境确认后，确定算子的数学语义，再使用 `catlass-op-interface` 初始化工程。工程位于 `operators/`：

```bash
bash <installed-catlass-op-interface>/scripts/init_operator_project.sh my_operator --target-architecture atlas_a2_a3
bash <installed-catlass-op-interface>/scripts/init_operator_project.sh my_attention --target-architecture ascend950 --algorithm-family flash_attention
```

不指定家族时使用 `general`；interface 验收前冻结公开接口与家族，并按启动时已确认的目标产品写入架构。更换目标产品需保留原工程，按新目标重新启动工作流。

初始化后先完成算子共享的 interface、reference，再由算子级 design 确认模板划分、支持范围和唯一选择规则。
02 标杆及 03 模板划分、模板设计由 Agent 完成语义核对、取得真实证据并通过程序校验后自动验收，继续下一阶段，无需逐次等待批准；结构校验不能替代语义核对。01 接口与主 case 的确认、超契约变更及失败重试上限仍按入口规则处理。
随后每个模板独立推进 design → implementation → validation；需要调优时进入该模板的 optimization，按候选影响返回设计或直接开发。
T01 可以在调优，T02 同时仍在开发，不要求所有模板同步进入下一阶段；独立推进不强制并行执行。

一个 `docs/workflow.json` 同时记录算子进度和各模板阶段。恢复时先确认作用域与模板 ID，再读取对应 Skill；
模板状态变化只推进该分支。第一个模板进入开发时按 04 的架构路由核对语言候选，沿用无冲突且支持目标架构的用户指定或项目已有语言约定；无约定且路由中只有一个支持目标架构的候选时自动选择，多个候选且无约定时才询问。工具链缺失或编译失败先修复执行条件，不缩减候选或静默改选。其它模板复用该选择；各模板仅在开发阶段加载语言知识。

各阶段失败按入口的[失败与重试](AGENTS.md#失败与重试)处理：区分执行条件与产物错误，同一问题首次失败后最多自动修复重试 2 轮，仍未解决则询问用户；跨阶段或恢复任务不清零。

设计先比较分支的 Stage 与依赖、任务划分、数据与空间、流水与同步；四项都能共用时合并，
任一项存在结构性差异时划分为不同模板。总入口验收后，各模板独立完成六章设计；后续需重新划分时返回算子级 design，
只重做受影响范围，保留未受影响模板的设计、实现、状态和有效证据，用例及目标随输入范围继承。
重划分先暂停模板调度，草案另存，验收后才替换生效入口；未验收草案可以撤销并恢复原任务。性能候选引起的重划分保留原实现与逐输入对照，各新模板分别决定取舍，不因划分验收就接受候选。回退不符合当前划分时，只重划受影响范围，接续原回退任务，其它模板保留各自选择。产物如下：

```text
operators/<name>/docs/
├── workflow.json                 # v2：当前阶段、任务和证据引用
├── api.md                        # 最终接口，沿用既有路径
├── design.md                     # 最终设计总览，沿用既有路径
├── reference/reference.md        # 标杆运行记录
├── design/T01.md                 # 模板六章设计
├── implementation/T01/
│   ├── current.md                # 逐 Stage 开发与快速验证工作稿
│   └── I01.md                    # 准出时生成的不可变开发快照
├── validation/
│   ├── T01/current.md            # 当前模板验收工作稿
│   ├── T01/V01.md                # 模板正式验收快照
│   ├── operator/current.md       # 整体验收工作稿
│   └── operator/V01.md           # 整体验收快照
└── optimization/T01/
    ├── candidates.md             # 当前候选池
    ├── current.md                # 当前实验与决策工作稿
    └── R01.md                    # 准出时生成的不可变调优快照
```

新旧工程统一使用 `schema_version=2`。已有文档及证据引用原址保留，无需迁移；工作稿由阶段和作用域确定，准出快照由统一脚本归档并通过已有证据字段绑定。快照编号只用于新归档分配，不作为恢复入口。

唯一 CPU 标杆和精度策略仍位于共享 `reference/`，不按模板复制。只有一个模板时也保留相同结构。
设计保持语言无关；开发和验证使用 `T01/S0` 等标识，检查正式入口实际命中当前模板。

模板修改后先运行受影响范围的完整精度验收，再验证全部性能必测项；恢复 baseline 后全部绑定及完整 V1/V2 证据有效时，04 直接交 06 关闭回退；有变化或缺证时才交 05 补验。
候选失败需放弃时携失败证据返回本模板 06；实际仍是有效 baseline 则直接淘汰并继续，有改动才回退。失败版本不参与性能分析。
首次进入 06，以 05 刚验收且 V1 通过、V2 完整的当前版本建立 baseline，允许性能未达标。补证指定对象、版本、缺失项目及原轮次，由 05 按已验收源码和配置准备构建并补验，再返回原任务；需要改实现才交 04，恢复操作的实现错误留在 04 修复。
无待决任务的新正式版本验收后，可由 06 更新基线；同一绑定的矛盾结果先复测。基线自身有缺陷时直接交所属阶段修复，以新版本完整验证后重建基线，不延续旧比较。
同一优化思路由各模板分别登记候选、验证和决定保留/回退；公共代码须隔离各自采用的版本，无法隔离不同选择时不得合入公共修改。性能目标在对应模板首次设计验收时冻结，
变更目标需用户确认。
06 决策闭合后可按统一模板完成校验直接关闭该模板；未达标且无可执行候选时，询问用户是否停止优化。停止仍保留未达标状态，等用户明确恢复，不能记为验收通过。

全部有效模板闭环后，算子级 05 的 G1 复用或按已验收源码及配置生成统一交付构建，再验收选择器、切换边界、公共 Host/workspace 和所有目标。仅构建不回到 04；需要改实现或构建配置时才按影响范围返回 04。
首次或交付构建变化完整执行 G1–G4；同一构建恢复且证据有效时，只补缺口。完整证据通过后算子才完成，不能拼接历史分支结果代替整体测试。
修改独立模板只重开该分支，共享修改重开受影响模板；影响范围无法确认时扩大复验。
任何交付相关变化使原整体验收失效；恢复完成工程仍核对实际版本与依赖，绑定未变时只复核记录。
完成证据失效时，一次撤销完成结论并按根因返回所属阶段，仅证据或记录缺失回到 05。标杆修正验收后按影响返回 03、04 或 05，保留未受影响进度；尚有未完成划分任务时先恢复该任务。

分支调度见[模板分支与整体收口](AGENTS.md#模板分支与整体收口)，具体跳转见各阶段 Skill 的准出路由。

启动客户端后可使用以下提示词，将路径和架构替换为实际值：

```text
请使用 catlass-op-generator 开发 CATLASS 算子。
执行位置及连接命令：<明确本地执行或提供实际连接命令>。
允许写入的工作目录：<实际工作目录>。
目标芯片及产品型号、CANN 版本及环境激活方式：<实际配置>。
CATLASS 源码：/path/to/workspace/catlass。
需求和 PyTorch 标杆：<实际文件路径>。
先检查环境、读取已安装的 Skill 和知识，确认接口与数学语义，再按六阶段推进。
```
