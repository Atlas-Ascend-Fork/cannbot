# ops-direct-invoke

## 新特性

### 【2026-11-26】

- 新增 [kirin_basic](orchestrations/workflows/kirin/ascendc/kirin_basic.yaml) 入口：Kirin 平台 Ascend C 直调开发含性能分析与门禁迭代，门禁不通过时回滚方案重设计节点重做，按 `max_rollbacks` 限次；配套新增文档模板（方案设计、方案重设计、性能分析报告、性能门禁报告），性能基线与诊断由插件内置 Skill `ops-direct-invoke-kirin-perf-baseline-evaluate`、`ops-direct-invoke-kirin-perf-analysis` 承担。
- Kirin 工程与仓库指南变体更名为 [engineering/kirin-common](skills/custom-skills/engineering/kirin-common/SKILL.md) 与 [repo-guide/kirin-common](skills/custom-skills/repo-guide/kirin-common/SKILL.md)，Kirin 平台安装与工作区准备仍固定链接该变体。

### 【2026-11-13】Flash 前段任务

- 填充 Flash 主图的工作区与环境、需求与规格、性能 Case 和方案设计任务。产物、验收及显式范式降级契约见 [前段说明](../../note/flash-front-stages/README.md)。

### 【2026-10-31】

- 新增 [perf-optimize](orchestrations/workflows/ascend/ascendc/perf-optimize.yaml) 入口，用于已有 Ascend C 算子的性能优化。
- 新增 [op-dev-with-perf](orchestrations/workflows/ascend/ascendc/op-dev-with-perf.yaml) 入口，用于对算子开发有较高性能要求的任务。

### 【2026-10-29】DSL Git 检查点

- 新 DSL 运行在独立代码仓中保存每轮修改，验证证据绑定完整提交 SHA；失败尝试保留，按指定版本恢复并检查代码树一致性。
- 并行 Unit 使用独立 worktree；依赖版本汇合后重新验证，旧依赖证据不能继续放行。
- 默认单节点 DSL op-dev 将 `CODE_DIR` 绑定到本轮 `WORK_DIR`；受管代码目录模板按其 `CODE_DIR` 执行，报告仍在 `WORK_DIR`，已有运行不原地迁移。Git `rollback` 与 harness 返回节点返工分别处理。
- 交付附 Git bundle 和版本清单。调用与恢复方法见 [代码版本协议](docs/code-versions.md)。这是任务契约与脚本校验，不是编辑工具强制拦截。

### 【2026-10-28】

- 新增 **Kirin 平台 Ascend C 直调算子开发支持**：`ops-direct-invoke` 工作流覆盖 Kirin9030、KirinX90 直调算子的需求对齐、方案设计、实现、功能验收与交付。对齐 [cannbot-skills PR1518](https://gitcode.com/cann/cannbot-skills/pull/1518)：`npu-arch` 新增 Vector 编程模式（MemBase/RegBase/SIMT）与架构支持矩阵，修正 Kirin 端侧平台硬件参数；新增 `ops-kirin-simulator` Skill 提供 Kirin 仿真指南。所选 skills 版本需包含该 PR；统一 init 默认自动更新，指定 SHA 或本地 skills 仓时由调用方选择兼容版本。
- Kirin 工程与测试能力位于 [ops-direct-invoke-engineering](skills/custom-skills/engineering/kirin-common/SKILL.md) Skill：面向 Kirin 直调工程的测试方法论与框架。Kirin 直调工程使用该能力。
- Kirin 环境能力位于 [ops-direct-invoke-env-check](skills/custom-skills/env-check/kirin/ascendc/SKILL.md) Skill：面向 Kirin 平台的启动前环境检查，提供 conda/Python 与 mobile-station CANN 候选，检查 Simulator 支持并记录授权与证据。
- 安装、启动与恢复命令不变，安装与使用统一见 [QUICKSTART.md](QUICKSTART.md)。

### 【2026-10-14】

- DSL 全量精度验证后新增 [review-fix 子图](orchestrations/workflows/ascend/cannbot-dsl/stable/review-fix.yaml)：由 Agent 通过统一 code_versions 管理 Git 基线、候选提交与恢复，review_fix 脚本只读核对基线提交及冻结资产，检视一次，通过检视报告与修复报告逐项记录置信度 ≥80 的有效意见，由验收者核对实际改动，并按实际改动及有效结果复用规则完成必要的全量回归；验收未通过时由 harness 按节点预算重试。本轮功能失败先恢复已验证基线；有预算时返回失败重试，最后一轮可在恢复提交全量复验后验收基线托底，并在交付中明确整改未通过。组装中断可安全重试；回归中断由 Agent 保持候选源码不变并补齐验证，不计作完整功能失败。
- 固定子图随主图组装到本轮目录；性能优化与回集成、文档和交付统一使用修复后通过的版本或恢复的基线。安装、启动与恢复命令不变。

### 【2026-10-13】

- 对齐 [cannbot-skills PR1360](https://gitcode.com/cann/cannbot-skills/merge_requests/1360)：六个 `cannbot-dsl-*` Skill 从公共仓的 `ops/` 安装，名称与工作流入口不变；`ops-design-paradigms` 已由 [PR1359](https://gitcode.com/cann/cannbot-skills/merge_requests/1359) 迁入同一正式目录。
- 方案设计节点显式向设计 Skill 提供规格文件路径、调用与导出契约及范式资料。所选 skills 版本需包含上述迁移；统一 init 默认自动更新，指定 SHA 或本地 skills 仓时由调用方选择兼容版本。

### 【2026-09-30】

- 新增 **CANNBot-DSL 算子开发支持**：按开发语言选择 DSL 工作流，支持设计、动态实现子图生成、开发与验收。
- DSL 的环境节点记录环境证据，在本轮 `cannbot-dsl/docs/` 根目录内定位开发指南与 API 正文，记录实际入口供后续节点使用，不限定语言目录或子目录布局；性能优化与回集成完成后再生成最终版本的文档。
- 提供 `ops-direct-invoke-maintain`，按模块记录工作流设计与维护约定。
- 回归测试随插件分发，修改工作流后运行完整测试；检查自身脚本和 harness 调用衔接，不重复验证框架内部调度。
- 安装与使用统一见 [QUICKSTART.md](QUICKSTART.md)。

## 功能概览

`ops-direct-invoke` 提供直调算子的需求对齐、方案设计、实现、功能验收、代码检视和交付文档流程。插件名称、安装 ID 与入口 Skill 名称均为 `ops-direct-invoke`。

Ascend C 直调支持独立 Tensor API 路线：用户明确要求 Tensor API 时，需求清单记录该路线约束，后续节点加载 ascendc-tensor-api-best-practice；若该路线无法闭合关键约束，输出 unsupported 和证据，交用户决定是否调整路线。用户未指定路线且无其他支持的合适路线时，以 Tensor API 为兜底开发路线。

**调度交给 harness，知识交给 Skill，Workflow 专注于流程。** 主会话通过 `ops-direct-invoke` Skill 承担 PM 职责，对齐需求并规划子 Agent 合作，通过 harness 执行 workflow YAML。每个 task 同时声明执行与验收；运行期派发、并行及同节点重试使用框架原生机制。

安装与首次使用见 [QUICKSTART.md](QUICKSTART.md)。

## 安装详解

普通用户推荐在目标工作区使用 `npx` 安装；开发者推荐克隆源码后运行插件的 `init.sh`。两种方式的最短操作步骤见 [快速开始](QUICKSTART.md)。

### 环境要求

需要 Git（支持 worktree 与 switch）、Node.js 20.11+、Python 3、PyYAML 和已安装并配置好的 Agent CLI。默认后台启动还需要 tmux；工作流运行依赖支持 `procedure` 字段的 workflow-orchestrator，由安装器一并安装。目前工作流验证的客户端为 OpenCode、Codex、Claude Code；统一安装器还提供 TRAE、DSH 安装选项。

### 安装入口与目标目录

`npx @cannbot-plugin/cannbot install ops-direct-invoke --tool opencode` 默认安装到当前目录，也可通过 `--target /absolute/workspace` 指定目标。npm 安装复制包内完整 Skill 资源，不需要克隆源码或下载 cannbot-skills 子模块。

源码安装在插件目录执行：

```bash
bash init.sh [project] [opencode|codex|claude|trae|dsh] [install_path] [--skills <SHA|path>]
```

默认客户端为 opencode；省略 `install_path` 时安装到 cannbot 仓根，而不是当前执行目录。只支持 project 级安装，每次安装一种客户端，多个客户端分别执行。安装时按问卷依次选择平台、芯片型号（可选暂不确定）、工程框架、开发语言和交互偏好，目标目录已有内容时先询问更新现有组件还是清空重装，更新时仍完整提问并以已保存答案作为默认选项，该处理方式作为问卷答案保留在后续页面与结束汇总中；每道问题前的括号显示已完成百分比，安装开始后每个步骤前显示该步骤说明与完成百分比，结束时输出绿色的安装目录与后续使用方法；终端下安装过程分页显示（保留命令之前的终端内容，每步只清理本次安装输出并保留问卷答案，结束时只清可视区域（回滚保留）并汇总命令、答案和使用方法；步骤长日志只保留末尾几行；dsh 客户端会校验 DSH 工作流包版本并在不匹配时提示升级），非终端环境保持线性日志；dsh 客户端安装前确认是否安装 CANNBot DSH 插件（装在当前目录之外的用户全局 DSH 环境，装后需重启，自动化可用 CANNBOT_INSTALL_DSH_PLUGIN=1/0 指定）；菜单根据前置答案过滤不适用选项，选择题可用退格返回上一题。语言可暂不指定，留待具体任务确认；具体工程布局在任务需求对齐时确定。交互偏好分为静默运行、重要节点确认和监督所有细节，自主范围随偏好生成；自动化安装可设置 `CANNBOT_DIRECT_INVOKE_CONFIG=<JSON文件>` 提供已确认选择，源码 init 也支持 `--init-config <JSON文件>`。参数帮助见 `bash init.sh --help`。init 调用的统一 CLI 也可在 cannbot 根目录直接使用：

```bash
node script/bin/cannbot.js install ops-direct-invoke \
  --source "$PWD" --tool codex --target /absolute/workspace
```

### 公共 Skills 来源与版本

源码安装默认自动初始化 `vendor/cannbot-skills`，每次从其 `origin` 获取与 cannbot 当前分支同名分支的最新提交及其嵌套子模块。远端没有同名分支，或 cannbot 处于 detached HEAD 时，使用 `master`。不会自动更新 cannbot 主仓。

| init 参数 | 行为 |
|---|---|
| 不传 `--skills` | 获取 cannbot-skills 同名分支最新提交，不存在则回退 master |
| `--skills <SHA>` | 选择指定提交；缺失提交须使用完整 SHA，本地已有提交可使用 7 位以上短 SHA |
| `--skills /absolute/cannbot-skills` | 直接链接本地 Git 工作树中的 Skills，不联网或更新 vendor 子模块 |

已有路径优先按本地仓识别，必须为含所需 Skills 的 Git 工作树根目录；相对路径以执行命令的目录为基准。本地仓未提交内容会保留，并记录 dirty 标志。显式 `--skills` 跳过默认分支选择。默认或 SHA 模式遇到子模块未提交修改、远端查询或拉取失败、缺少所需 Skill 时停止安装；查询失败不当作分支缺失触发回退。最新依赖与工作流声明不兼容时，可指定兼容 SHA 或本地检出。`--skills` 只适用于声明公共依赖的源码安装，npm 打包安装不接受此参数。

客户端配置目录的 `cannbot-plugin.json`（例如 `.codex/cannbot-plugin.json`）记录 `source.revisions`：主仓 SHA、公共仓实际完整 SHA、选择方式、请求值、dirty 状态及本地来源路径。默认模式记录 `selection: "latest-branch"`，`requested` 为实际选中的分支名（回退时为 `master`）。同一插件重装会更新记录。公共字段定义和跨工作流适用范围见 [统一安装指南](../../script/docs/cannbot-workflows.md#安装方式)。

安装器先在独立依赖目录完整初始化性能插件，再初始化直调，各自保留安装清单。性能插件的角色、入口和知识环境按其自身声明安装，直调不重复维护内部 Skill 清单。Kirin 平台不安装性能插件：性能分析由 kirin 系列 Skill完成，初始化配置与工作流上下文中也不含 `performance_root` / `performance_registry` 等性能插件字段。

源码安装使用软链接，指定 SHA 也只固定本次选择；以后修改或更新共享工作树，会影响之前安装的项目。版本记录不是内容快照，dirty 内容不能仅由 SHA 复现。需要多个项目使用不同版本时，用独立 checkout 并分别指定 `--skills <path>`。更新 vendor 后，主仓可能显示子模块 HEAD 与 gitlink 不一致。

### 工作区资产与定制

PM 入口随 `ops-direct-invoke` Skill 安装，角色与 Skill 路径见安装记录。主工作区保留维护、编排及已选需求和仓库能力；本轮固定所用资源，各 execute/verifier 在独立阶段目录加载原有身份及所需 Skill。源码 Skill 的修改会通过软链接影响后续新运行；已有运行沿用原快照。

子仓可在统一 CLI 命令后添加 `--override-skills /absolute/overrides`，用该目录下的同名实现替换 `ops-direct-invoke-requirement`、`ops-direct-invoke-repo-guide`。入口及调度 Skill 不允许覆盖。此参数用于替换仓库知识，`--skills` 用于选择公共 cannbot-skills 仓，两者用途不同。

### 共享依赖仓与运行快照

性能插件的外部依赖（`cannbot-knowledge`、`asc-devkit`、`cann-samples`）在 `plugin-install.json` 中声明为 `shared`：安装器在 `.cannbot/dependencies/<插件>/.shared/<依赖>/rev-<提交>/` 保留每份不可变检出，依赖路径是指向具体修订的软链；仓库有新提交时新增修订并原子切换软链，旧修订保持不变。正在运行或挂起的任务继续使用准备时钉住的修订。已有真实检出在下次安装时原地迁移为修订，不重新下载。

`workspace.py prepare` 只复制性能插件本体（约 30M），依赖目录以软链进入 `.context`；Skill 与外部链接仍会在冻结副本内实体化，因此验收与身份校验不受影响。修订目录不自动清理，需要回收磁盘时删除 `.shared/<依赖>/` 下不再使用的 `rev-*`。

直调任务准备时会解析已安装的 `asc-devkit` 检出路径，向使用 `ascendc-docs-search` 的阶段提供 `ASC_DEVKIT_DIR`。跳过依赖仓安装时，可在准备任务前将该变量设为包含 `docs/zh/api/` 的本地仓库根目录。

### 任务输入与恢复

任务请求提供已确认的开发语言、目标平台和相关资料。PM 先生成并读取 workflow 引导，再按模板的 `use_when` 选择流程并准备输入；具体方法见 [流程编排入口](skills/orchestrator/SKILL.md#从生成的引导选择模板)。

每轮 YAML、日志和交付记录位于 `.cannbot/<任务名>/workflow<序号>/`。恢复同一轮时沿用原 YAML 和工作目录，通过 harness 公开恢复接口执行；新一轮修复使用新目录，不删除或复制旧调度状态。手动组装与启动参数见 [算子流程入口](skills/orchestrator/SKILL.md)。

## 设计思想与入口

插件的 [ops-direct-invoke Skill](skills/orchestrator/SKILL.md) 是主会话按算子任务加载的 PM 入口，负责需求对齐、流程编排与交付组织。PM 职责作用于承接完整任务的主会话，节点职责由子 Agent 角色和 task 定义。

主会话从用户的原始算子需求进入该 Skill，完成需求与环境对齐后编排工作流。子 Agent 在 Workflow YAML 落盘后由 harness 拉起，按自身角色和节点任务执行，按需读取模板或脚本资源。`agents/` 定义 `ops-direct-invoke-architect`、`ops-direct-invoke-developer`、`ops-direct-invoke-verifier` 角色，在阶段目录按客户端要求加载原有角色配置；原有性能编排身份 `ops-direct-invoke-perf-coordinator` 继续用于其专用任务。CANNBot-DSL 的“环境检查”“需求分析”“黑盒设计”“代码检视”等节点按工作性质分配给这些角色。

每个任务、每轮 Workflow 独立存放 YAML 和运行记录：

```text
.cannbot/任务1/
├── workflow1/
│   ├── workflow1.yaml
│   ├── 需求与交付件
│   └── .workflow/
└── workflow2/
    ├── workflow2.yaml
    ├── 本轮输入与交付件
    └── .workflow/
```

仓库首次环境检查结果存放在 `.cannbot/环境信息.md`，检查日志存放在 `.cannbot/环境检查/`。后续算子开发直接复用已有通过记录，不重复探测环境；每轮复制为 `work_dir/环境信息.md`，运行中只读。

当前 Workflow 目录的绝对路径即 `work_dir`。首轮未满足交付要求时，PM 根据缺口规划下一轮，保留旧 YAML、状态及验收证据。下一轮明确引用或复制有效输入，并重新验收受影响交付件；同一轮中断恢复则沿用原目录和原 YAML。

## 从需求到执行

- 需求对齐：必须加载 [ops-direct-invoke-requirement](skills/custom-skills/requirement/README.md) Skill，按其中的要求执行。
- 初始化已选语言时，主工作区注册对应环境检查入口。需求对齐后由 PM 从本轮 `pm_skills_root` 加载实际组合及其依赖。启动前环境检查由 PM 负责：必须加载 [ops-direct-invoke-env-check](skills/custom-skills/env-check/README.md) Skill，按其中的要求执行。
- 算子开发：必须加载 [ops-direct-invoke](skills/orchestrator/SKILL.md) Skill，按其中的要求执行。
- Workflow 执行：必须加载 [workflow-orchestrator](../../harness/workflow-orchestrator/SKILL.md) Skill，按其中的要求执行。

## 默认流程与角色

需求确认与 PM 环境检查在工作流启动前完成。下图展示开发节点的组织关系；模板的适用场景、使用说明与允许的调整统一以生成引导中的 `use_when` 为准，节点依赖和验收由模板及 task 定义。

```mermaid
flowchart TD
    K[0.0 知识搜集] --> T[1 测试工程开发]
    B[0.1 黑盒测试设计] --> T
    T --> D[2 算子开发]
    D --> W[3 白盒测试设计与用例接入]
    W --> R[4 代码修复]
    R --> U[5 文档准备]
```

开发图中的知识搜集形成可溯源的资料与初版实现参考；测试工程、实现、白盒测试及代码修复各自交付证据并独立验收。节点的具体工作方法与完成标准由 task 维护。

[generate_workflow_guide.py](tools/generate_workflow_guide.py) 扫描模板的 `use_when` 并生成本轮 `workflow-guide.csv`。PM 读取引导后再打开匹配模板，不在入口维护另一份模板清单或节点省略规则。模板声明节点及依赖，组装脚本展开 task、变量和报告引用，harness 执行完整图。

| 角色 | 职责 |
|---|---|
| [主会话 PM](skills/orchestrator/SKILL.md) | 理解用户目标、规划协作与多轮交付；不进入 task 图 |
| [ops-direct-invoke-architect](agents/ops-direct-invoke-architect.md) | 需求、规格、黑盒设计、方案、实现规划与任务拆分 |
| [ops-direct-invoke-developer](agents/ops-direct-invoke-developer.md) | 工作区、环境、代码实现与修复、精度和性能验证、文档及交付 |
| `perf-optimize`（性能插件安装） | 独立性能流程的主执行者，负责其内部派发与完整优化 |
| [ops-direct-invoke-verifier](agents/ops-direct-invoke-verifier.md) | 需求/规格/方案/设计与通用验收，以及代码检视；不重复构建或运行测试 |

节点通过 `executor` / `verifier` 名称引用原有角色，阶段目录的 `AGENTS.md` 链接到对应身份文件。主会话的 PM 入口与运行期子 Agent 派发是两个层次；实际 provider 是否正确加载角色、Skill 和权限仍需真实调用验证。

执行者提供原始构建日志、本阶段测试结果及全量交付证据、源码/测试/构建产物哈希及实际加载路径，使用所选 `ops-direct-invoke-doc-templates` 实现中的测试执行记录模板。验收者核对证据是否真实、完整、对应当前版本并独立检视代码；证据不足则失败，不代跑测试补证据。AscendC 节点按所选实现的验收报告模板生成 `<节点ID>-验收报告.md`，其中记录结论及具体修改意见；DSL 沿用其 task 与原 Skill 的报告格式。共享 acceptance 只列执行者交付件；验收报告由 verifier 在 procedure 中生成并检查，executor 根据回传反馈按需读取详情，不代写或等待它。

性能优化作为独立 task 与开发图组合，接入原工作流所需的输入并交付结果索引；执行由性能插件的 `perf-optimize` Agent 调用 `ops-perf-optimize-workflow`，外层验收者核对最终版本的原有全量用例。

报告保留关键结论和证据路径，每次真实执行的输入/版本清单、原始日志与用例明细只存一份；后续节点引用并核对差异，每个验收者仍独立出具本阶段报告。返工依据 harness 回传的失败摘要，按需读取所引用报告的未解决项，并补充变更证据；版本变化使旧证据失效时重新验证。确定性阻塞未变时只记录条件复核，当前 harness 仍按预算重试，不能凭报告自动跳过重试。

固定绑定采用与当前节点契约兼容的仓库能力：工程骨架由 `ops-direct-invoke-engineering` 承担，仓库测试方法由 `ops-direct-invoke-repo-guide` 承担；Kirin 工程使用已选 kirin-common 实现。PM 按任务需要选择补充 Skill，并核对其完整契约与节点的交互、派发及权限边界兼容。

公共 Skill 的规则由来源仓维护；本插件只调整绑定与流程，不复制或覆盖其规则。已知 Ascend 950 路由组合问题见 [cannbot-skills #688](https://gitcode.com/cann/cannbot-skills/issues/688)。

## 任务、模板与运行接口

必须加载 [ops-direct-invoke](skills/orchestrator/SKILL.md) Skill，按其中的要求执行。

- [任务定义](orchestrations/tasks/)
- [引导生成脚本](tools/generate_workflow_guide.py)
- [文档模板](skills/custom-skills/doc-templates/README.md)
- [组装脚本](tools/assemble_workflow.py)
- [启动脚本](tools/run_workflow.py)

补充 Skill 使用节点的 `variables.executor_skills` / `variables.verifier_skills`，以 `text` 保留加载条件，以 `skills` 显式列出要挂载的名称。组装器将二者分别写入提示词与对应阶段的能力绑定；候选 Skill 挂载后仍按 `text` 中的条件加载。例如：

```yaml
variables:
  executor_skills:
    text: 必须加载 `ascendc-simt-tiling-design` Skill，按其中的要求执行。
    skills:
    - ascendc-simt-tiling-design
```

平台专用项写入可选的 `skills_by_platform`，例如 `ascend: [ascendc-precision-debug]`、`kirin: []`；`skills` 保留各平台共用项。没有补充时继续使用 `无补充 Skill。`；旧的自由文本声明须改为上述结构。普通字符串变量不变，非法声明在组装时拒绝，当前组合无法提供的 Skill 在调度前报错。

## 知识与范围

PM 入口负责跨 Skill 的流程编排，task 的 approach/procedure 声明节点所需能力；仓库知识和领域 Skill 只维护自身职责，不承担 PM 调度或复制其他 Skill 的内部规则。节点输入、产物路径和验收结果由 task 声明；资源目录引用用于定位文件，不代表调用其所属 Skill。公共领域 Skill 来自 vendor，harness 和统一安装器作为公共基础设施使用。

角色、task、脚本、仓库知识及交付模板均由本插件独立维护，安装与运行使用本目录声明的资产及公共依赖。

本仓默认仓库能力按 CANN Bench 的直调工程与评测契约组织；需求、环境、工程、仓库指南与报告模板分别在 custom-skills 中维护。初始化会获取 `cann-bench` 到 `.cannbot/dependencies/ops-direct-invoke/cann-bench/`，实际运行记录所用 commit；已有 checkout 可作为任务输入复用。跨仓定制通过已支持能力的同名 Skill 覆写，不将仓库知识复制进 task。

交付范围与验证要求由所选模板和 task 明确，性能诉求在需求阶段如实记录；超出当前能力的目标先对齐安排，不把未执行的工作写成已验证。引用业务知识时不启用其中遗留的 PM 派发、状态维护或回退指令。

## 维护与验证

修改相关组件前加载 [ops-direct-invoke-maintain](skills/maintain/SKILL.md)，按模块资料维护设计，并检查 README 与 QUICKSTART 一致性。

每次工作流改动后，在应用仓根目录完整运行：

```bash
python3 plugins-official/ops-direct-invoke/tests/test_all.py
```

完整回归需要源码仓中的公共安装器与 DSH 资源，以及 Node.js、Python 3.9+、PyYAML 和 harness，不调用真实模型或 NPU。源码安装可从实际插件资产目录调用同一入口；打包安装中的独立 Python 脚本分类可通过 `--harness-skill /absolute/workflow-orchestrator` 指定依赖。测试在临时目录运行，不需要 tmux，可从任意当前目录启动。

测试验证引导、组装、变量、DSL 设计与子图生成，以及启动参数和全部模板到 harness 的接口冒烟。harness 作为可信依赖，不在插件中重复测试重试、回滚与反馈状态机；也不固定节点数量、Skill 数量、业务顺序或提示词措辞。测试设计与边界见 [测试体系](skills/maintain/reference/tests.md)。测试通过不代表真实 Agent 行为或 NPU 算子验证已通过。

直调的安装、打包、DSH 接入和工作流回归统一放在插件 `tests/`；应用仓 `script/test/` 保留公共安装器验证入口。

## 目录与接口

```text
ops-direct-invoke/
├── README.md                       # 新特性、设计与功能
├── QUICKSTART.md                   # 安装与使用
├── init.sh                         # 统一安装器的薄入口
├── plugin-sources.json             # 公共 Skill 来源与安装方式
├── plugin-install.json             # 插件初始化入口与依赖声明
├── agents/                         # 原有 architect / developer / perf-coordinator / verifier
├── docs/                           # 运行协议
├── orchestrations/
│   ├── tasks/                      # task，先按平台、再按语言组织
│   └── workflows/                  # 编排模板及 use_when，先按平台、再按语言组织
├── skills/
│   ├── orchestrator/               # 主会话 PM 入口
│   ├── maintain/                   # 维护入口、reference 与 golden
│   └── custom-skills/              # requirement / repo-guide / engineering / env-check / doc-templates
├── tools/                          # 初始化、组装、启动、版本与阶段工作区工具
└── tests/                          # 维护回归，共享测试脚本放 helpers/
```


### DSL 性能扩展

用户确认接入后，按选中模板挂接 DSL 性能子图，保留寻优基线、联合迭代、检视修复与最终回归；完整独立性能流程由专用任务通过原公开接口接入，并保留独立验收。优化能力及依赖随本插件安装；不另做摸底，也不复制内部优化策略。功能库存沿用生成测试，候选隔离执行，最终回集成版本通过后再生成文档与交付。详细交接契约由性能任务维护。

知识库增强沿原性能 Skill 的可选契约：已有 cannbot-knowledge 时复用，不可用记录原因，以无知识增强模式继续。既有 AscendC 工作流保持原范围。

## DSL 定制流程

默认 DSL 流程保留同会话建模与单文件设计、单节点逐 Unit TDD、Golden/白盒/TDD 三路并行及独立测试集成。关闭后续实测调优仍保留面向性能的初始设计目标；启动前按需求能力确认是否接入后续优化。精度、设计与测试交接沿用冻结契约，恢复保留原快照和原生重试。

DSL 开发提供两个独立主图：[Stable](orchestrations/workflows/ascend/cannbot-dsl/op-dev.yaml) 与 [Flash](orchestrations/workflows/ascend/cannbot-dsl/op-dev-flash.yaml)。子图及任务分别按 `stable/`、`flash/` 组织。

Flash 包含工作区与环境、需求与规格、性能 case、黑盒、方案、Golden 与白盒、测试集成、实现与自检；可选性能子图包含冻结对照和探索选优。实际运行仍须满足任务声明的环境、工具及验证条件。
