# CANN 问题定位 Agent

华为昇腾 CANN 问题定位智能助手，用于快速定界和定位 CANN 相关问题。

> 本文档面向使用者，涵盖快速部署、输入准备、启动分析与结果查看；系统架构、状态机实现与关键技术细节见 [README_SYSTEM.md](./README_SYSTEM.md)。

---

## 项目简介

本项目是基于 OpenCode 载体的 CANN 问题定位 Agent 系统。输入问题日志后，Agent 自动完成信息校验、问题定界、组件并行分析、定位结论汇总、一致性复核、缺陷代码反向验证，最终产出含根因结论、证据链与人工介入建议的定位报告。

**核心能力：**

- **七步分析流水线**：信息收集与检查 → 问题定界（三段七步）→ 选择性并行组件分析 → 定位结论汇总 → 一致性校验复核 → 缺陷代码反向验证 → 最终报告生成
- **四种定位模式**：`full`（完整流水线）/ `boundary`（仅定界出定界报告）/ `component`（定界 + 指定组件定向定位 + 反向验证）/ `direct`（跳过定界直接定向定位）
- **引擎化确定性计算**：三源置信度、失效模式归责、疑点检测、一致性校验与单值根因裁决均由引擎按配置确定性执行，LLM 仅提供分类档位与分析证据
- **领域定界技能与知识门控**：引擎按签名召回领域定界技能、注入知识门控条款与逐轮普查证据，并确定性召回历史相似场景（含 wiki 快速路径）
- **缺陷代码反向验证**：验证 bug 代码存在于目标组件仓内、可解释全部报错现象、根因归属与目标组件一致
- **动态工作流引擎**：流程分支、扇出集合、循环上限、预算护栏由 `workflow/engine.py` 状态机执行，主 Agent 仅作为节点执行器（详见 `docs/DYNAMIC_WORKFLOW.md`）

---

## 系统概览

主 Agent 负责流程调度，分析判断由 subagent 完成（主 Agent 不分析、不修改、不跳步）：

| 角色 | 配置文件 | 说明 |
|------|---------|------|
| environment-checker | `subagents/environment-checker.md` | 信息收集与检查，产出 `01_info_check.md` |
| problem-classifier | `subagents/problem-classifier.md` | 问题定界分析（三段七步），产出 `boundary_result.json`、`02_classification.md/.json`、`02_BOUNDARY_REPORT.md` |
| 组件分析器（15 个） | `subagents/component-analyzers/` | 按组件分析，产出 `03_{component}_analysis.md`；共享基座 `_base_analyzer.md` |
| code-query-expert | `subagents/code-query-expert.md` | 缺陷代码反向验证，产出 `04_code_query.md` |
| report-generator | `subagents/report-generator.md` | 最终报告生成，产出 `{problem_id}-DEBUG-REPORT.md`（或定界模式的 `{problem_id}-BOUNDARY-REPORT.md`） |

**组件分析器清单**：`ge` / `ops` / `hccl` / `runtime` / `hixl` / `aicpu` / `mc2` / `framework` / `tools` / `drv` / `pypto` / `af` / `general`（无专属分析器组件兜底）/ `non-cann`（非 CANN 问题）/ `total`（整体仲裁）

**定界技能族**（`skills/boundary/`）：

- `domain/`：DRV / PyPTO / RTS 完整拷贝（自包含，不引用原目录）
- `component/`：13 个组件定界 skill（GE/OPS/MC2/HCCL/HIXL/Runtime/DRV/AICPU/AF/PTA/TFA/PyPTO/Tools）
- `category/`：环境 / 用例 / 工具 / 版本 / 其他 五类定界 skill
- `common/`：`callchain-boundary` 通用调用链定界方法论、`noncann-gate` 非 CANN 门控

| 领域技能 | 定界目标 |
|---------|---------|
| drv-test-boundary | 驱动 HAL / 内核 KO / 设备硬件 / 测试代码 / 测试环境 / 测试脚本 六组件归属 |
| pypto-error-troubleshooting | PyPTO 官方错误码定界 + 无错误码堆栈目录定界 |
| rts-rca-execution | 环境 > 用例代码 > 测试工具 > runtime > 其他 五类排除 |

**整体流程图：**

```text
步骤1 信息收集与检查（environment-checker）
  → [mode=direct] 跳过步骤2，直接进入定向步骤3
  → 步骤2 问题定界分析（problem-classifier；s2 节点内部三段七步）
  → [mode=boundary] → 步骤7 定界报告（s3~s6 标注"不适用"）
  → [s2 判非CANN且无CANN候选] → 步骤7 报告（s3~s6 标注"不适用"）
  → [wiki 快速路径命中] → 步骤7 报告（s3/s5/s6 标注"不适用"）
  → [其他，进入端到端路径] → 步骤3 选择性并行组件
      → 步骤4 组件并行分析汇总（引擎确定性计算）
      → [mode=component] 跳过步骤5，直接进入步骤6 反向验证
      → 步骤5 一致性校验（引擎算事实 + 主Agent复核）
        → [可验证] → 步骤6 缺陷代码反向验证
          → 步骤7 最终报告生成（统一汇总步骤2/4/5/6 结论）
        → [非CANN/无目标] → 步骤7 报告（步骤6 标注"不适用"）
```

**七步摘要**（各步骤内部实现细节见 [README_SYSTEM.md](./README_SYSTEM.md) §2.2.4）：

1. **信息收集与检查**（`environment-checker`）：校验必选信息，检查日志目录结构，注入默认 `source_path`/`output_path`，盘点代码仓 tip 日期，产出 `01_info_check.md`。问题 ID 或日志路径缺失时终止。
2. **问题定界分析**（`problem-classifier`）：s2 节点内部三段七步——Phase A 信息收集与预处理（用例域 / 现象分类 / 时间线·异常表·调用链）→ Phase B 问题定界（B4.0~B4.4）→ Phase C 结论正确性确认与输出（C5 正向覆盖 / C6 反向反证 / C7 schema 校验与报告生成）。详见 `docs/BOUNDARY_FLOW.md`。
3. **选择性并行组件分析**：扇出集合 = 定界确认组件 ∪ 边界候选/首异常组件 ∪ 用例领域组件 ∪ 错误链种子；按组件启动对应分析器（单条消息并行下发）。
4. **定位结论汇总**：引擎确定性完成置信度重算、失效模式归责核对、非 CANN 确认闸、交叉指认、始作俑者检验与疑点检测。
5. **一致性校验**：引擎用 `rules.consistency_check` 计算 `verdict/targets/consensus_component/verify_applicability`，主 Agent 仅 accept/reject 复核。
6. **缺陷代码反向验证**（`code-query-expert`）：验证 bug 代码在目标组件仓内且可推导全部报错现象，产出 `04_code_query.md`。详见 `docs/LOCALIZATION_FLOW.md`。
7. **最终报告生成**（`report-generator`）：引擎先生成 `06_ROOT_CAUSE_ANALYSIS_REPORT.md` 并确定性选择唯一 `final_component`，report-generator 写 `report.json` 后经 `render_report.py` 渲染最终报告（boundary 模式统一走 `report.json` + `--mode boundary`）。

### 定位模式

| mode | 流程 | 产物 |
|------|------|------|
| `full`（默认） | 完整七步流水线 | `02_BOUNDARY_REPORT.md` + `06_ROOT_CAUSE_ANALYSIS_REPORT.md` + `{problem_id}-DEBUG-REPORT.md` |
| `boundary` | s1 + s2 后直出定界报告，跳过 s3~s6 | `02_BOUNDARY_REPORT.md` + `{problem_id}-BOUNDARY-REPORT.md` |
| `component` | s1 + s2 后定向扇出（s2 建议 ∪ 指定组件），s4 汇总，跳过 s5，保留 s6 反向验证 | `06_ROOT_CAUSE_ANALYSIS_REPORT.md` + `{problem_id}-DEBUG-REPORT.md` |
| `direct` | s1 后跳过 s2，直接对指定组件定向扇出，跳过 s4~s6 | `06_ROOT_CAUSE_ANALYSIS_REPORT.md` + `{problem_id}-DEBUG-REPORT.md` |

---

## 快速部署

### Step 1. 下载项目

1. 从 gitcode 仓库下载源码
2. 项目结构如下：

```text
rca-tools/
├── AGENTS.md                  # Agent主配置文件（工作流、强制规则、subagent调用模板）
├── README.md                  # 项目使用指南（本文件）
├── README_SYSTEM.md           # 系统设计与实现说明（面向开发者）
├── examples/environment_info_example.md # 环境信息填写模版示例
├── config/                    # 配置文件（analyzer/code_paths/confidence/boundary_skills/knowledge_gates/domain_priors）
├── docs/                      # 项目设计架构文档
├── examples/                  # 使用示例
├── scripts/                   # 工具脚本（运行时脚本 + 离线维护工具，详见 scripts/README.md）
├── skills/                    # 技能目录
│   ├── problem-classification/  # 主定界流程 skill
│   ├── boundary/                # 定界技能族（domain/component/category/common）
│   ├── debug-*/                 # 组件定位知识库
│   └── ...                      # code-query / environment-validation / report-synthesis
├── subagents/                 # Subagent配置目录
│   ├── environment-checker.md
│   ├── problem-classifier.md
│   ├── code-query-expert.md
│   ├── report-generator.md
│   └── component-analyzers/   # 15个组件分析器 + _base_analyzer.md 共享基座
├── templates/                 # 模板目录（信息收集/组件分析/代码验证/最终报告）
├── knowledge/                 # OKF 定界知识库（knowledge/boundary）
├── references/                # 参考资源
│   └── wiki/                  # 已定位问题WIKI（85场景索引，B4.3召回+wiki快速路径）
└── workspace/                 # 工作空间（运行时自动创建；init自动归档旧运行为.bak_{ts}）
    └── {问题ID}/  # 下面的日志可以缺失部分，但是可能会影响分析结果的准确度
        ├─ environment_info.md        # 问题和环境相关信息（必须）
        ├─ execute_log/               # 执行打屏日志（必须；部分来源目录名为 excute_log，等价）
        ├─ ascend_log/                # ascend应用日志目录（功能问题必需）
        │   ├── debug/
        │   ├── run/
        │   └── security/
        ├─ trace_log/                 # trace日志目录（功能问题必需）
        ├─ system_log/                # 通过msnpureport工具获取的系统日志目录（可选）
        ├─ kernel_meta/               # kernel_meta数据目录（可选，算子类问题和自动融合问题需要）
        ├─ extra_info/                # extra_info数据目录，存放exception dump文件、异常算子编译信息（可选）
        ├─ ge_graph/                  # GE Graph日志（可选，GE问题需要）
        ├─ case_code/                 # 测试用例执行源码和配置信息（可选，用例脚本问题需要）
        ├─ application_debug/         # 上层Pytorch等应用框架的debug文件目录（可选）
        └─ analysis_output/           # Agent分析报告（输出结果）
```

**环境依赖**：OpenCode（Agent 载体）、Python 3.7+、git（代码变更检查/Git Log 追溯需要）、rg（ripgrep，代码搜索）。

### Step 2. 配置 CANN 代码仓（二选一）

**方式一：同步脚本自动拉取（默认模式）**

运行 `scripts/sync_cann_repos.py` 可自动将 CANN 各组件代码仓同步到 `references/cann_code/newest/` 目录下（与 `config/code_paths.json` 的 `cann_root_path` 默认值一致），支持首次克隆和后续增量更新（自动检测已有仓库）。

**首次拉取：**

```bash
python scripts/sync_cann_repos.py
```

脚本默认使用浅克隆（`--depth 1`）以节省空间和时间，如需完整历史可指定更大的深度：

```bash
python scripts/sync_cann_repos.py --depth 100
```

仅同步指定仓库（按 `config/code_paths.json` 中 `component_paths` 的名称）：

```bash
python scripts/sync_cann_repos.py --repo ge
```

**后续更新：**

重复执行相同命令即可，脚本会自动检测已有仓库并执行增量更新：

```bash
python scripts/sync_cann_repos.py
```

**常用参数示例：**

```bash
python scripts/sync_cann_repos.py --list
python scripts/sync_cann_repos.py --repo ge --depth 1
python scripts/sync_cann_repos.py --dest /path/to/custom/dir
```

**方式二：统一仓模式**

若本地已克隆 CANN 各组件代码仓（如通过 repo/manifest 工具拉取到同一根目录），直接修改 `config/code_paths.json`：

```json
{
  "cann_root_path": "./references/cann_code/newest",
  "component_paths": {
    "ge": {"path": "./references/cann_code/newest/ge", "is_git_repo": true},
    "runtime": {"path": "./references/cann_code/newest/runtime", "is_git_repo": true}
  }
}
```

统一仓模式下各组件仓库支持 git 操作（代码变更检查、Git Log 追溯），建议保留完整 git 历史。代码仓缺失时分析器自动降级运行（置信度降一档并标注 `code_unavailable`），流程不中断。

---

## 快速启用

### Step 1. 准备输入信息

在文件 `./workspace/{问题ID}/environment_info.md` 中填写问题相关信息（可以参考 `./examples/environment_info_example.md` 模版填写）。

若无 `environment_info.md`，也可在问题描述文件（如 `problem_describe_base_info.md`、`record.md`、`error_digest.txt`）中提供问题现象，Agent 会结合日志目录结构提取信息。

### Step 2. 准备日志目录

建议按如下标准目录结构准备日志信息（如有）：

```text
 {问题ID}
  ├─ environment_info.md          # 问题和环境相关信息（必须）
  ├─ execute_log/                 # 执行打屏日志（必须）
  ├─ ascend_log/                  # ascend应用日志目录（功能问题必需）
  │   ├─ debug/
  │   ├─ run/
  │   └─ security/
  ├─ trace_log/                   # trace日志目录（功能问题必需）
  ├─ system_log/                  # 通过msnpureport工具获取的系统日志目录（可选）
  ├─ kernel_meta/                 # kernel_meta数据目录（可选，算子类问题和自动融合问题需要）
  ├─ extra_info/                  # extra_info数据目录，存放exception dump文件、异常算子编译信息（可选）
  ├─ ge_graph/                    # GE Graph日志（可选，GE问题需要）
  ├─ case_code/                   # 测试用例执行源码和配置信息（可选，用例脚本问题需要）
  └─ application_debug/           # 上层Pytorch等应用框架的debug文件目录（可选）
```

### Step 3. 启用问题分析

在 agent 仓库目录下启动 opencode，并在 shell 终端窗口输入需要定位的问题：

```bash
cd rca-tools
opencode
```

输入 prompt：

```text
帮我分析{case_name}这个功能问题
```

触发词：Ascend/NPU/CANN、报错/错误日志/根因分析/定位/定界、训练中断/推理失败/通信超时/算子报错等。**problem_id 与 log_path 缺失时 Agent 会向你询问。**

支持的可选参数（在 prompt 中一并给出即可）：

| 参数 | 说明 | 默认 |
|------|------|------|
| source_path | CANN 代码仓路径 | config/code_paths.json 的 cann_root_path |
| output_path | 分析报告输出路径 | 日志目录下 analysis_output/ |
| description | 问题描述 | 空 |
| source_component | 来源 CI 组件（从 problem_describe_base_info.md 的「来源CI组件为」行提取） | 空 |
| code_date | 代码仓日期（用于代码变更检查与版本 checkout） | 最新代码 |
| chip_type / npu_card_count | 芯片类型 / NPU 卡数 | 空 |
| mode | 定位模式：full / boundary / component / direct | full |
| component | mode=component/direct 时的目标组件（如 HCCL/DRV/OPS） | 空 |

运行中可用 `python workflow/engine.py status --problem-id {id}` 查看当前节点、预算消耗与路由快照。

### Step 4. 查看分析报告

所有报告数据保存在工作空间的 `analysis_output/` 目录下：

```text
workspace/{问题ID}/
├── ... (用户日志目录)
└── analysis_output/              # Agent分析产出
    ├── 01_info_check.md           # 步骤1输出：问题原始信息集合
    ├── boundary_evidence/         # 步骤2证据中台产物（evidence_inventory/event_timeline/repo_changes）
    ├── boundary_result.json       # 步骤2输出：定界机器契约
    ├── 02_classification.md/.json # 步骤2输出：定界结果（定位流程输入）
    ├── 02_BOUNDARY_REPORT.md      # 步骤2输出：问题定界报告
    ├── 03_{component}_analysis.md # 步骤3输出：各组件分析结果（如 03_ge_analysis.md）
    ├── 04_code_query.md           # 步骤6输出：缺陷代码反向验证结果（条件产生）
    ├── 06_ROOT_CAUSE_ANALYSIS_REPORT.md # 步骤7前：根因分析报告（非 boundary 模式）
    ├── report.json                # 步骤7：最终报告事实源
    ├── workflow_state.json        # 状态机全量状态 + history 轨迹
    ├── {问题ID}-DEBUG-REPORT.md   # 最终报告（定位模式；强烈建议提单时贴到问题单）
    └── {问题ID}-BOUNDARY-REPORT.md # 最终报告（boundary 模式）
```

最终报告包含：定界结论（`boundary_component`，唯一单值）、是否 CANN 问题（`is_cann_issue`）、根因分析（含日志/代码证据引用）、传播链、现象解释（`explanation_completeness` / `unexplained_phenomena`）、置信度与 `llm_verdict`，以及人工介入建议（`human_intervention_needed`，疑点标记/未解释现象时强制给出）。

---

## 配置说明

| 配置文件 | 说明 | 常见调整场景 |
|---------|------|------------|
| `config/code_paths.json` | 代码仓路径、组件→仓库映射（37 仓）、仓内子路径归属规则、搜索规则 | 换代码仓位置 / 新增组件仓 |
| `config/analyzer_config.json` | 组件→分析器映射、组件名归一、错误码映射、失效模式归责规则、分析器 skill/兜底配置、problem_category 枚举 | 新增分析器 / 调整组件归一 |
| `config/confidence_config.json` | 三源置信度权重与分值映射（引擎侧分数计算依据，可离线重校准）、代码变更检查参数、交叉指认阈值 | 调灵敏度 / 调一致性阈值 |
| `config/boundary_skills.json` | 领域/类别定界技能签名库（引擎级召回依据；签名新增只改此文件，无需改 prompt） | 新增领域定界技能召回 |
| `config/knowledge_gates.json` | s2 Knowledge_Gate 门控配置（裁决条款注入、round_census 触发与注入预算） | 调整必读裁决依据 |
| `config/domain_priors.json` | 领域先验表（失败信号→组件候选，s4 聚合确认闸使用） | 补充有实证的领域先验 |
| `config/boundary_strategies/_index.json` | `problem_class` 合法值索引（`boundary_schema.py` 枚举校验来源） | 新增问题类 |
| `workflow/graph.json` | 动态工作流图定义与护栏参数（含 `consistency_review_required` 复核开关） | 调预算 / 调复核轮次 |

### 动态工作流模式（当前默认）

控制流由 `workflow/engine.py` 状态机驱动：主 Agent 只做参数提取、任务下发、结果回传、报告呈现，所有分支判定（定界/定位汇总/疑点检测/一致性校验/置信度计算/领域技能召回/wiki 召回/最终组件选择）在引擎代码或配置中确定性执行，并内置全局预算、死循环检测与降级直达报告的护栏。

```bash
python workflow/engine.py init     --problem-id X --log-path D:\logs\X [--mode full|boundary|component|direct] [--component HCCL]
python workflow/engine.py next     --problem-id X
python workflow/engine.py status   --problem-id X
python workflow/engine.py complete --problem-id X --node N --task T --result-file r.json
python workflow/engine.py review   --problem-id X --accept accept --reason "认可引擎一致性判定"
```

- 状态机轨迹：`{output_path}/workflow_state.json`（finish 时 `_results/` 快照至同目录留档）
- 架构说明：`docs/DYNAMIC_WORKFLOW.md`；引擎 CLI 自动化集成：见 [README_SYSTEM.md](./README_SYSTEM.md) §3.1
- 引擎单元测试：`python -m unittest tests.test_workflow_engine -v`

---

## 使用注意事项

1. **状态唯一**：同一 problem_id 已有 running 状态时不可重复 init，先用 status 查看（必要时删除旧 `workflow_state.json` 重跑；非 running 旧运行会被自动归档为 `.bak_{ts}`）；
2. **必填信息**：problem_id / log_path 缺失引擎直接 abort；日志目录建议按“快速启用 Step 2”结构组织，功能问题务必提供 ascend_log 与 trace_log；
3. **代码仓就位**：无代码仓也能跑完流程（分析器降级），但定位精度与代码证据链会下降，建议按“快速部署 Step 2”配置并保留 git 历史；
4. **模式选择**：`mode=boundary` 只出定界报告；`mode=component/direct` 必须提供 `--component`，会跳过部分交叉核验并在报告「模式与局限」小节声明；
5. **人工介入**：报告含 `human_intervention_needed=true` 或 `unexplained_phenomena` 非空时，说明存在系统无法解释的现象，需人工补采证据（报告会给出需补采清单）；
6. **结果可信度**：置信度/解释完整性/`llm_verdict`/硬门控标记共同刻画结论可靠程度；`degraded=true` 或硬门控激活时结论为保守输出，建议重点复核。

---

## 文档索引

| 文档 | 内容 |
|---|---|
| `README.md` | 项目使用指南（本文件） |
| `README_SYSTEM.md` | 系统设计与实现说明：分层架构、状态机、节点内部实现、关键技术专题、开发与验证 |
| `docs/BOUNDARY_FLOW.md` | 定界流程（s2 内部三段七步）详解 |
| `docs/LOCALIZATION_FLOW.md` | 定位流程（步骤3~7 角色划分）详解 |
| `docs/DYNAMIC_WORKFLOW.md` | 动态工作流架构：动机、引擎设计、护栏、已知限制 |
| `docs/DYNAMIC_WORKFLOW_IMPL.md` | 引擎源码级实现逻辑详解 |
| `docs/ARCHITECTURE.md` | 设计原则、七步工作流、置信度体系 |
| `docs/PROOF_MECHANISMS.md` | 日志反向推导证明与代码证明机制 |
| `docs/SOLUTION_AND_PRINCIPLES.md` | 系统方案与七大技术理念 |
| `docs/DEVELOPMENT.md` | 开发规范：主Agent/Subagent/Skill 三层开发约束、一致性检查清单 |
| `docs/DIRECTORY_STRUCTURE.md` | 目录结构说明 |
| `scripts/README.md` | 工具脚本清单与用途 |
