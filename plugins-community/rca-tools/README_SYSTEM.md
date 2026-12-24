# RCA-Tools 系统设计与实现说明

> 华为昇腾 CANN 问题定位智能助手（RCA = Root Cause Analysis）。
> 本文面向开发者/维护者，基于仓库源码（`workflow/`、`subagents/`、`config/`、`scripts/`）与设计文档（`docs/`）整理，说明系统的实现流程、技术方案与开发验证方式；权威细节以仓库内原文为准。使用部署、输入准备与启动分析见 [README.md](./README.md)。

---

## 1. 项目概述

### 1.1 这是什么

RCA-Tools 是一个以 OpenCode 为载体、由 LLM 多 Agent 协作构成的 **CANN 问题自动定界定位系统**。输入一份问题日志目录，系统自动完成：信息校验 → 问题定界 → 组件级并行分析 → 定位结论汇总 → 一致性校验复核 → 缺陷代码反向验证 → 输出含根因结论、证据链与人工介入建议的定位报告。

适用问题域：Ascend/NPU 训练中断、推理失败、通信超时、算子报错、精度/性能异常、环境故障等 CANN 相关问题的定界与根因定位。

### 1.2 核心能力

| 能力 | 说明 |
|---|---|
| 七步分析流水线 | 信息收集与检查 → 问题定界 → 选择性并行组件分析 → 定位结论汇总 → 一致性校验 → 缺陷代码反向验证 → 报告生成 |
| 四种定位模式 | `full` / `boundary` / `component` / `direct`，按需裁剪流程并保持同一套质量门控 |
| 三源置信度引擎化计算 | 错误链 + 错误码 + 代码变更三源分类档位由分析器判定，数值分数由引擎按 `confidence_config.json` 确定性计算 |
| 领域定界技能召回 | 引擎按 `config/boundary_skills.json` 签名扫描 01 产物，注入 `Boundary_Skill_Gate` 强制加载定界 skill |
| 知识门控 | 引擎按 `config/knowledge_gates.json` 注入裁决条款原文与逐轮普查证据，完成侧核验 `knowledge_refs` 引用 |
| wiki 场景召回与快速路径 | 引擎按 `references/wiki/index.json` 签名确定性召回历史相似场景；满足签名分 + guards + classifier 双确认时走 wiki 快速路径 |
| 失效模式归责 | 分析器按三段核验产出 `failure_mode`，引擎无条件核对归责一致性，并按错误签名注入定向核验门控 |
| 一致性校验与复核 | 引擎确定性计算 `verdict/targets/consensus_component/verify_applicability`，主 Agent 仅 accept/reject 复核 |
| 缺陷代码反向验证 | 双重约束：bug 代码存在于目标组件仓内 + 可推导全部报错现象；并校验 caller/callee 归属与跨时钟域校准 |
| 单值根因裁决 | 引擎按 s2 方向 × s4 located × s6 验证状态五分支选择唯一 `final_component`，报告层强制单值输出 |
| 解释完整性验证 | 定界阶段 C5 正向覆盖 / C6 反向反证；报告阶段三层递进（候选重选 → 置信度查表 → 降级标注） |
| 疑点检测与降级 | 孤儿现象、边界分歧、归责违例、覆盖缺口等直接打 `degraded` 标记，报告层保守输出并给出人工介入建议 |
| 动态工作流引擎 | 流程分支、扇出集合、预算护栏、最终组件选择全部由 `workflow/engine.py` 状态机代码确定性执行 |

### 1.3 当前规模

- **4 个流程 subagent**：`environment-checker` / `problem-classifier` / `code-query-expert` / `report-generator`
- **15 个组件分析器 + 1 个共享基座**：`ge/ops/hccl/runtime/hixl/aicpu/mc2/framework/tools/drv/pypto/af/general/non-cann/total`
- **31 个顶层 skill + `skills/boundary/` 23 个定界 skill**
- **37 个 CANN 组件代码仓映射**
- **85 个 wiki 场景索引**（84 个 stable，2 个启用 fast_path）
- **7 节点动态工作流图**

---

## 2. 系统方案

### 2.1 总体架构

#### 2.1.1 分层架构

```text
┌──────────────────────────────────────────────────────────┐
│  L1 主 Agent（薄驱动，opencode 载体，AGENTS.md 定义）        │
│  参数提取 → engine init → 循环{下发tasks → complete回传}     │
│  → 步骤5 review 复核 → 呈现报告。三不原则：不分析/不越权/不改结果 │
└──────────────────────┬───────────────────────────────────┘
                       │ Decision JSON（dispatch/wait/review/finish/abort/error）
┌──────────────────────┴───────────────────────────────────┐
│  L2 工作流引擎（workflow/，纯 Python 状态机）                │
│  ├─ engine.py    节点推进 · 结果校验 · 上下文文件生成 · 复核   │
│  ├─ rules.py     确定性纯函数：扇出/门控/聚合/疑点/一致性/    │
│  │               置信度计算/最终组件选择/校验                 │
│  ├─ state.py     状态持久化(原子写) + 预算/死循环/降级护栏      │
│  └─ templates.py subagent prompt 模板 + JSON Schema 契约     │
└──────────────────────┬───────────────────────────────────┘
                       │ subagent 调度（prompt 由引擎生成，含gates）
┌──────────────────────┴───────────────────────────────────┐
│  L3 Subagent 层（subagents/*.md，LLM 执行体）                │
│  流程控制：environment-checker / problem-classifier /       │
│           code-query-expert / report-generator             │
│  组件分析：ge/ops/hccl/runtime/hixl/aicpu/mc2/af/framework  │
│           /drv/pypto/tools + general兜底 + non-cann + total │
│           （共享基座 _base_analyzer.md）                     │
└──────────────────────┬───────────────────────────────────┘
                       │ 加载（最小可见性）
┌──────────────────────┴───────────────────────────────────┐
│  L4 数据层                                                 │
│  skills/（31 个顶层 skill + boundary 23 个定界 skill）        │
│  config/（analyzer/code_paths/confidence/boundary_skills/   │
│           knowledge_gates/domain_priors + boundary_strategies）│
│  + knowledge/boundary（OKF 知识）                           │
│  + CANN 代码仓（code_paths.json 映射）+ references/wiki     │
│  + templates/（输出模板）                                    │
└──────────────────────────────────────────────────────────┘
```

#### 2.1.2 关键设计原则

| 主体 | 原则 |
|---|---|
| 主 Agent | **纯调度不分析**：不知道 skills、不判断流程走向、不修改 subagent 结论、不读中间产物全文（Token 优化） |
| 引擎 | **确定性执行**：所有分支判定（定界/汇总/门控/一致性/最终组件）是代码纯函数，不依赖 LLM 指令遵循；"静态骨架 + 动态子图"——7 节点骨架固定，扇出/参与者在运行期计算 |
| Subagent | **IO 对齐**（输入输出与引擎 Schema 严格对齐）、**禁止裸分析**（必须先加载 skill）、最小 skill 可见性、每个分析器必有兜底 skill |
| 全局 | 证据驱动（结论必须引用证据链）、按需启动（定界后仅分析相关组件）、传播关系只增不减、中间产物必须落盘 |

#### 2.1.3 目录结构

```text
rca-tools/
├── AGENTS.md                 # 主 Agent 配置：触发条件、参数提取、驱动循环、强制规则
├── README.md                 # 项目使用指南（面向使用者）
├── README_SYSTEM.md          # 本文件：系统设计与实现说明（面向开发者）
├── workflow/                 # 动态工作流引擎
│   ├── engine.py             # 状态机 CLI：init/next/complete/review/status
│   ├── graph.json            # 7 节点图定义 + guards 护栏参数
│   ├── rules.py              # 确定性路由/聚合/校验纯函数
│   ├── state.py              # 状态持久化、预算与死循环护栏
│   └── templates.py          # subagent prompt 生成 + 4类 JSON Schema 契约
├── config/                   # 用户可配置项
│   ├── code_paths.json       # 代码仓根路径、组件→仓库映射、子路径归属规则、搜索规则
│   ├── analyzer_config.json  # 组件→分析器映射、组件名归一、错误码映射、失效模式归责规则
│   ├── confidence_config.json# 三源置信度权重、等级阈值、代码变更检查参数、交叉指认阈值
│   ├── boundary_skills.json  # 领域/类别定界技能签名库（s2 派发前召回）
│   ├── knowledge_gates.json  # s2 Knowledge_Gate 门控配置
│   ├── domain_priors.json    # 领域先验表（s4 聚合确认闸）
│   └── boundary_strategies/_index.json # problem_class 合法值索引
├── subagents/                # 4 流程 subagent + 15 组件分析器 + 1 共享基座
├── skills/                   # 技能知识库（SKILL.md + references/ + scripts/；含 boundary 定界技能族）
├── knowledge/boundary/       # OKF 定界知识库（common/components/mappings/signals/scenarios）
├── templates/                # 5 个标准化输出模板
├── scripts/                  # 工具脚本（运行时脚本 + 离线维护工具，详见 scripts/README.md）
├── references/               # wiki/（已定位问题WIKI）、cann_code/（代码仓，可外部指向）
├── docs/                     # ARCHITECTURE / DYNAMIC_WORKFLOW / DEVELOPMENT 等
├── tests/                    # 引擎单元测试 test_workflow_engine.py
└── workspace/{问题ID}/       # 运行时工作空间：用户日志 + analysis_output/ 分析产出
```

### 2.2 工作流程

#### 2.2.1 驱动模型：Decision 循环

主 Agent 与引擎通过 **Decision JSON** 交互，这是整个系统唯一的执行协议：

```text
用户问题 → 主Agent提取参数(problem_id, log_path, ..., mode/component)
  │
  ├─ python workflow/engine.py init ...        ← 返回首个 Decision
  └─ 循环执行 Decision：
       dispatch → 按 task.prompt 并行/串行下发 subagent，
                  返回 JSON 块原样落盘 _results/{task_id}.json，
                  再 engine complete 逐个回传
       wait     → 等待剩余任务结果（禁止空转）
       review   → 步骤5 一致性复核：读取 facts_file 后调用 review accept/reject
       finish   → 读取报告并向用户展示要点，结束
       abort    → 呈现原因，结束
       error    → 呈现原因；result 解析失败则修复 JSON 后重试 complete
```

引擎在最后一个任务 complete 后自动推进节点并返回下一个 Decision；subagent 的 prompt（含组件专属指令、签名触发门控、Schema 契约、输出路径）全部由引擎 `templates.py` 生成，主 Agent 无需拼装任何上下文。

#### 2.2.2 状态机图定义（workflow/graph.json）

| 节点 | 类型 | 说明 |
|---|---|---|
| s1_check | subagent | 步骤1 信息收集与检查；fail → abort |
| s2_classify | subagent | 步骤2 定界分析（三段七步）；结果校验 + 缺省字段修复 + 门控/召回 |
| s3_fanout | dynamic_fanout | 步骤3 选择性并行组件分析（集合运行期计算） |
| s4_locate | aggregate | 步骤4 组件分析汇总 + 定位结论（引擎确定性计算，含置信度重算与疑点检测） |
| s5_consistency | review | 步骤5 一致性校验（引擎算事实 + 主Agent accept/reject 复核） |
| s6_verify | subagent | 步骤6 缺陷代码反向验证（mode=verify，目标=共识组件；可跳过并标注不适用） |
| s7_report | subagent | 步骤7 最终报告生成；完成 → finish |

主要边：

- `s1 → s2`（pass）/ `ABORT`（fail）；`mode=direct` 时 s1 完成后直接进入 `s3`
- `s2 → s3`（端到端默认）；`s2 → s7`（`mode=boundary`、非CANN且无候选、wiki 快速路径）
- `s3 → s4`（全部完成）；`mode=direct` 时 `s3 → s7`
- `s4 → s5`（full）；`mode=component` 时 `s4 → s6`
- `s5 → s6`（applicable 且有目标，含降级派生目标）/ `s7`（非CANN或无目标）
- `s6 → s7`；`s7 → FINISH`

#### 2.2.3 端到端流程图

```mermaid
graph TD
    A[用户提交问题ID+日志路径+模式] --> B[引擎 init]
    B --> S1[s1 信息收集与检查<br/>environment-checker]
    S1 -->|必选信息缺失| AB[abort]
    S1 -->|mode=direct| S3
    S1 -->|pass| S2[s2 问题定界分析<br/>problem-classifier 三段七步]
    S2 -->|mode=boundary| S7
    S2 -->|非CANN且无CANN候选| S7
    S2 -->|wiki快速路径命中| S7
    S2 -->|mode=component: 定向扇出| S3
    S2 -->|full: 端到端默认| S3[s3 选择性并行组件分析<br/>动态扇出 + 门控注入]
    S3 --> S4[s4 定位汇总<br/>置信度重算→失效模式核对→非CANN确认闸→交叉指认→疑点检测]
    S4 -->|mode=component| S6[s6 缺陷代码反向验证<br/>code-query-expert mode=verify]
    S4 -->|full| S5[s5 一致性校验<br/>引擎算事实 + 主Agent复核]
    S5 -->|可验证且有目标| S6
    S5 -->|非CANN / 无目标| S7[s7 最终报告生成<br/>report-generator]
    S6 --> S7
    S7 --> FIN[finish 输出报告]
```

#### 2.2.4 各节点详解

**s1 信息收集与检查（environment-checker）**

校验 problem_id / log_path 必填项，检查日志目录结构完整性（缺失仅告警不终止），注入默认 source_path / output_path，盘点代码仓 tip 日期写入 `code_snapshot`，按模板汇总为 `01_info_check.md`。必选缺失 → abort。

**s2 问题定界分析（problem-classifier，三段七步）**

s2 节点内部执行三段七步：

1. **Phase A 信息收集与预处理**
   - A1 用例域识别：`whole_network/ops/runtime/hccl/pta/ge/drv/hixl/tools/pypto/unknown`，明确用例域 ≠ 根因
   - A2 现象分类：7 类 `functional/performance/precision/crash/card_drop/hang/os_panic`
   - A3 全卡时间线 + 异常表 + 调用链：调用 `evidence_hub.py` 六通道证据盘点、`repo_change_scanner.py` 变更面扫描，产出 `key_events[]` 与 `call_chain`
2. **Phase B 问题定界**
   - B4.0 加载通用定界知识
   - B4.1 失败面锚定 + 首异常链：`first_anomaly` / `eruption_component`
   - B4.2 类别定界：逐一核验环境/用例/工具/版本/其他五类 skill
   - B4.3 调用链组件角色：判 `produce/report/propagate/unknown`，加载领域/组件定界 skill
   - B4.4 单一确定性结论：先执行 `noncann-gate` 门控，commit `boundary_component` + `boundary_side` + candidates + confidence
3. **Phase C 结论正确性确认与输出**
   - C5 正向覆盖：主结论 ⇒ 每个 `key_event`
   - C6 反向反证：排除其他组件/非CANN类别/更早起点/传播层误判
   - C7 输出：`boundary_result.json` → `boundary_schema.py` 校验 → `boundary_to_classification.py` 生成 `02_classification.md/.json` → `boundary_report.py` 生成 `02_BOUNDARY_REPORT.md`

引擎派发前注入三类确定性信息：

- **Boundary_Skill_Gate**：扫描 01 产物文本，按 `config/boundary_skills.json` 命中领域/类别定界技能
- **Knowledge_Gate**：按 `config/knowledge_gates.json` 注入裁决条款原文与 `round_census.py` 逐轮普查证据
- **Wiki_Scenario_Recall**：按 `references/wiki/index.json` 签名匹配历史场景（关键词+错误码计分，保留 top8 + eligible/recall_boost 场景）

s2 完成侧引擎校验：

- `validate_classification_result`：必填字段告警；`knowledge_refs` 未逐条引用注入 gate、`run/` trace 目录支撑零 ERROR 断言、非 CANN 缺五类裁决记录等为 blocking（重试耗尽 abort）
- 缺失 `source_path`/`output_path` 由引擎补全；若 `02_BOUNDARY_REPORT.md` 未生成，引擎调用 `boundary_report.py` 确定性补生成
- 计算签名门控 `detect_gates`（bidirectional / evidence_sources / cross_node_time）
- 计算扇出集合 `compute_fanout`；追加日志报错链种子 `error_chain_components`
- 分支判断：`mode=boundary` → s7；`mode=component` → 定向扇出；非CANN且无CANN候选 → s7；wiki 快速路径 → s7

**s3 选择性并行组件分析（dynamic_fanout）**

- 扇出候选并集：`component_analyzer_pairs` ∪ `boundary_decision.boundary_component/candidate_components` ∪ `first_anomaly.component` ∪ `case_domain` 映射组件；归一化去重并剔除 `Non-CANN` 类非代码组件
- 追加日志报错链种子（`rules.error_chain_components`）
- 组件→分析器解析：`resolve_analyzer` 优先任务显式指定（校验白名单）→ `component_analyzer_mapping` → `general-analyzer` 兜底；候选为空 → `general-analyzer`
- `mode=component`：扇出 = s2 建议 ∪ 用户指定组件（用户指定组件排首）
- `mode=direct`：扇出 = 用户指定组件单任务
- **所有任务单条消息并行下发**；每个任务 prompt 注入签名门控块与 wiki 召回场景

组件分析器内部流水线（`_base_analyzer.md` 共享基座）：

```text
阶段0 代码仓版本解析（code_date → checkout_code_by_date.py，失败回退最新并标注）
阶段1 接收问题信息（提取 first_error / 置信度源 / 问题背景）
阶段2 代码变更检查（code_change_checker.py，基准=首报错时间戳，按地理位置分级）
阶段3 三源置信度档位判定（chain*0.4 + code*0.4 + change*0.2 由引擎算分）
阶段3.5 非CANN前置排除 + failure_mode 三段核验 + 故障首发三条款 + 定向门控核验
阶段4 加载并执行 SKILL（知识库定位；调用链反查≤3层，rg timeout 30s -m 10）
阶段5 Git Log 检查（matched=true 时 git blame/log，检查是否已修复）
阶段6 matched 最终确认（前置排除初始判定 与 SKILL 结论的覆盖关系裁决）
阶段7 格式化输出 03_{component}_analysis.md + ANALYSIS_RESULT JSON
```

引擎回传校验：

- `ANALYSIS_RESULT` 缺失重试（`node_result_max_retries`），耗尽后以 `status=failed` 占位继续（失败即信号）
- `graceful_reject` 判非 CANN 未引契约原文 → 引擎打回并附补引指令；重试耗尽接受结果但打 `_contract_unverified`，聚合层不得据此确认 Non_CANN
- 所有任务完成后：`mode=direct` → s7；否则进入 s4 汇总

**s4 定位结论汇总（引擎 `aggregate_locate` + 疑点检测）**

1. **置信度重算**：`confidence_sources` 分类档 → `rules.compute_confidence_score` 确定性分数；LLM 自报值存 `_llm_reported_score`
2. **失效模式核对**：`exception_attribution_check`（graceful_reject→非CANN；crash/corruption、non_spec_error_code、omission_defect→组件归责）+ `self_suspicion_check`（自判非CANN却怀疑自身组件 → 规则F）
3. **Non_CANN 确认闸**：
   - 排除票质量分级（结构化 severance / graceful_reject / 足量证据才计票）
   - 区分全案视角票（non-cann/total/general）与组件自排除票
   - 残差条件：所有已分析代码组件均为有效自排除票
   - 任一 `cann_matched`、未命中 cann_issue 票、blame 指向 CANN 组件、规则F违例 → 阻止 Non_CANN 确认
   - 候选空间穷尽性（COV）：未排查候选 → 撤销 Non_CANN 定案并记 COV 违例
   - s2 挂起态（origin=unknown 或 confidence=low）→ 禁止确定性 Non_CANN，按 `domain_priors.json` 给候选或保持未定
4. **定位选择优先级**：有 `matched=true` 组件时优先 s2 定界锚点/首异常组件，再取引擎分数最高者；否则统计 `suspected_root_cause` 交叉指认（≥2 票）
5. **始作俑者检验与边界对账**：`origin_coverage_check` 检孤儿现象 → `o_violation`；`_digest_unmatched` 检 ERROR 签名未认领；`boundary_divergence` 检定界/定位方向分歧 → `b_divergence`
6. **疑点检测**：`classify_reflexion` 计算 `cause`（F/A/D/B/C/E/consistent/none/unresolved），**仅用于疑点检测与降级标记，不派发补充任务**；命中非 consistent/none 时 `mark_degraded`
7. **落盘**：结果写入 `s4_locate.result`，含 `located/cross_accused/f_violations/o_violation/orphan_phenomena/b_divergence/s2_boundary/anomaly/nonc_blocked_reason` 等
8. **分支**：`mode=component` 跳过 s5，直接以定向扇出组件为 targets 进入 s6；否则计算一致性校验并打开 s5 复核

**s5 一致性校验（引擎 `consistency_check` + 主Agent 复核）**

统计交叉指认（`skill_matched_component` / `blamed_component` / `suspected_root_cause` 指向，≥阈值记入 `cross_accused`），指向集合 `P = matched=true 自认组件 ∪ cross_accused`：

| verdict | targets / verify_applicability | 后续 |
|---|---|---|
| consistent | verify / [唯一指向组件]；applicable | s6 |
| inconsistent | verify / matched 自认组件集合（无则 cross_accused）；applicable | s6 |
| non_cann | 空；not_applicable_non_cann（且无 o/f/nonc_blocked 未决） | s7 |
| no_consensus | 空；not_applicable_no_consensus | s7（或引擎派生降级验证目标后进 s6） |

- `|P|==0` 且 located 存在 → consistent；否则若 s2 boundary 为 CANN 组件 → consistent + `applicable_degraded_fallback`
- 引擎落盘 `_results/consistency_facts.json`，返回 `action=review`
- 主 Agent 调用 `review --accept accept|reject --reason ...`：
  - accept → 按 `verify_applicability` 路由
  - reject → 目标扩为 `targets ∪ matched ∪ located` 并 `mark_degraded`，仍进 s6（不改 verdict）
  - 复核超时（`review_max_rounds`）→ 自动 accept
- 无 targets 或验证不适用（非 non_cann）时，引擎按 s4 located → s2 first_anomaly → s2 boundary → confidence_ranking Top 派生降级验证目标，标记 `applicable_degraded_fallback` 并 degraded

**s6 缺陷代码反向验证（code-query-expert）**

- 统一 `mode=verify`，目标 = s5 targets 或 component 模式定向扇出组件
- 验证约束：
  1. bug 代码存在于目标组件仓内（注意共享仓归属需按专属标识/子路径规则判定）
  2. 从 bug 代码可推导出**全部**报错现象（逐条 `phenomenon_coverage`）
  3. 根因归属（caller 配置/调度缺陷→caller；callee 实现 bug→callee）与目标组件一致
  4. 拦截类错误执行输入合规性双向核验（契约比对 + 输入溯源）
  5. 跨 host/device/rank 时间判断必须先做事件配对/时钟校准
- 搜索受限（每次 rg 30s、单文件上限、单组件次数上限、总量截断）；结果写 `04_code_query.md`，`verified=false` 作为未收敛疑点由报告呈现

**s7 最终报告生成（report-generator）**

1. 引擎生成 `_results/report_inputs.json`：`routing`（定界/定位/一致性/验证/降级/疑点/置信度排序/最终组件）+ `conclusions.{step2_boundary, step4_locate, step5_consistency, step6_verify}` + `artifacts`
2. 非 boundary 模式先调用 `scripts/root_cause_report.py` 确定性生成 `06_ROOT_CAUSE_ANALYSIS_REPORT.md`（唯一 `boundary_component`）
3. `rules.select_final_component` 五分支选择唯一 `final_component`：
   - S2=CANN + S6 verified → 目标 CANN 组件
   - S2=CANN + 其余未验证态 → Non_CANN
   - S2=Non_CANN + S6 verified 且 S4 同组件 CANN → 目标 CANN 组件
   - S2=Non_CANN + 其余 → Non_CANN
   - S2=CANN + S6 defect_located_partial + S5 同组件共识 → 目标 CANN 组件（降级保留）
4. 报告生成器执行解释完整性验证三层递进：候选重选 → 置信度查表（引擎分数，最高分≥0.4 且 ≥noncann_score+0.05 才允许 Non-CANN→组件切换）→ 降级标注+人工介入建议
5. 报告生成器写 `report.json`（report_mode=full/boundary），调用 `scripts/render_report.py` 渲染 `{problem_id}-DEBUG-REPORT.md`；`mode=boundary` 以 `--mode boundary` 渲染 `{problem_id}-BOUNDARY-REPORT.md`
6. 引擎完成侧门禁：
   - `Single_Final_Component_Gate`：报告 `boundary_component` 必须等于引擎单值（不一致重试，重试后强制覆盖）
   - `Unique_Final_Conclusion_Gate`：禁止并列/多值/`multi_root`
   - `Boundary_Anchor_Consistency`：修订 s2 锚点必须 `llm_verdict=revised` 且提供理由
   - `Hard_NonCANN_Gate` 激活时强制 `llm_verdict=unresolvable` + `human_intervention_needed=true`
   - 文件层兜底改写报告结论展示字段为唯一单值；finish 时快照 `_results/*.json` 到状态文件目录

#### 2.2.5 产物清单

```text
workspace/{问题ID}/analysis_output/
├── 01_info_check.md                       # s1 问题原始信息集合
├── boundary_evidence/                     # s2 证据中台产物
│   ├── evidence_inventory.json
│   ├── event_timeline.json
│   └── repo_changes.json
├── boundary_result.json                   # s2 定界机器契约
├── 02_classification.md / .json           # s2 定界结果（定位流程输入）
├── 02_BOUNDARY_REPORT.md                  # s2 问题定界报告
├── 03_{component}_analysis.md             # s3 各组件分析
├── 04_code_query.md                       # s6 代码反向验证（条件产生）
├── 06_ROOT_CAUSE_ANALYSIS_REPORT.md       # 根因分析报告（非 boundary 模式）
├── report.json                            # 最终报告事实源（定位模式）
├── {问题ID}-DEBUG-REPORT.md               # 最终定位报告
├── {问题ID}-BOUNDARY-REPORT.md            # 定界报告（boundary 模式）
├── workflow_state.json                    # 状态机全量状态 + history 轨迹
└── _results/                              # 各任务结构化 JSON + 引擎生成的上下文文件
    ├── consistency_facts.json             # s5 复核事实包
    ├── first_round_conclusions.json       # s6 输入（首轮结论+现象/关键事件）
    ├── report_inputs.json                 # s7 输入（routing+conclusions+artifacts）
    └── {task_id}.json                     # 主Agent落盘的 subagent 返回
```

最终报告核心字段：`boundary_component`（定界组件，唯一单值）、`is_cann_issue`、根因分析（含日志/代码证据引用）、传播链、`explanation_completeness`、`unexplained_phenomena`、`llm_verdict`、`human_intervention_needed`。

#### 2.2.6 引擎运行行为（init 归档与判死）

- **旧运行归档**：`engine.py init` 遇已存在的非 running 旧 state 时，将整个 `analysis_output` 目录归档为 `analysis_output.bak_{ts}` 后新建，防止旧 state 被静默覆盖、防止旧产物残留导致假成功
- **running 判死放行**：遇 `phase=running` 的旧 state 时，若 `started_at` 距今超过 `max_wall_time_sec`（被外部强杀遗留的死状态）→ 归档后放行新 init；未超时视为真并发，拒绝
- **状态落盘与留档**：`workflow_state.json` 原子写；finish 时 `_results/*.json` 快照到状态文件同目录留档（不兼容旧版本节点编号 state）

#### 2.2.7 主 Agent 职责边界与强制规则

**职责边界**：① 仅调度，不分析 ② 不修改 subagent 结论 ③ 不自行跳过任何步骤 ④ 步骤 3 必须遵循步骤 2 的定界结果 ⑤ 调用链上组件全部分析，不做置信度排除

**强制规则（摘选）**：禁止猜测根因（结论必须引用证据链）；任何步骤失败都必须生成含错误状态的输出文件后继续；步骤 3 所有分析器并行启动；传播关系仅可增加待分析组件不可减少；中间产物必须落盘后再进入下一步。

### 2.3 关键技术

#### 2.3.1 动态工作流引擎（静态骨架 + 动态子图）

控制流不依赖 AGENTS.md 的自然语言约束，而由代码状态机执行：

- **确定性路由**：扇出计算、s4 汇总、疑点检测、一致性校验、置信度计算、最终组件选择全部是 `rules.py` 纯函数，可单测（`tests/test_workflow_engine.py`）
- **Decision JSON 协议**：主 Agent 只见 `dispatch/wait/review/finish/abort/error` 六种动作，无法越权
- **上下文自动生成**：`consistency_facts.json` / `first_round_conclusions.json` / `report_inputs.json` 由引擎聚合生成，subagent prompt 内直接给路径
- **结果契约与自愈**：四类 Schema（ANALYSIS/CLASSIFICATION/CODE_QUERY/REPORT_RESULT）强制返回；解析失败按 `node_result_max_retries` 重试，重试耗尽时关键节点（s1/s2/s7）abort、s6 按验证失败处理、分析器标记 failed 继续
- **状态持久化**：`workflow_state.json` 原子写（tmp + replace），内置全量 history（seq/ts/node/event/signature）可追溯

#### 2.3.2 wiki 场景召回与快速路径

- **确定性召回**：`detect_wiki_scenarios` 读取 `references/wiki/index.json`（status=stable 场景），将 01 产物文本 + 日志签名文本与场景 `symptoms.keywords` / `symptoms.error_codes` 做大小写不敏感匹配（错误码权重 3、关键词权重 1），返回 top8 + eligible/recall_boost 场景（最多 12 条）
- **召回用途**：注入 s2 B4.3 核对与 s3 分析器 prompt，作为历史相似场景/历史根因组件参考（仅增不减，不参与置信度聚合）
- **快速路径**：场景 `fast_path.enabled=true` 时评估 `score ≥ min_score` 且 guards 关键词未命中 → eligible；还需 classifier 返回 `quick_verdict_hit=true`、`is_cann_issue=false`、`matched_rule` 含场景 id → 引擎仲裁命中后跳过 s3/s5/s6 直达 s7，报告强制输出该场景结论并标注跳过组件分析声明

#### 2.3.3 三源置信度引擎化计算

`score = error_chain_confidence × 0.4 + error_code_confidence × 0.4 + code_change_confidence × 0.2`（引擎按 `confidence_config.json` 权重与分值映射计算，分类档位由分析器给出）

| 来源 | 提供方 | 分值枚举 |
|---|---|---|
| 错误链置信度 | problem-classifier（错误链角色） | root_cause / propagation / keyword_scan / none |
| 错误码置信度 | problem-classifier（错误码映射） | exact_match / prefix_match / fuzzy_match / no_match |
| 代码变更置信度 | 组件分析器阶段2（git 变更按报错位置地理分级） | change_at_error_location / change_in_same_module / change_in_same_repo / no_change |

等级映射：≥0.6 → high，≥0.3 → medium，<0.3 → low。档位先经 `normalize_confidence_level` 归一；未知识别档位按 0 分贡献。权重与阈值均可在 `confidence_config.json` 调整。

#### 2.3.4 疑点检测规则表（仅检测不派发）

`classify_reflexion` 按优先级 **F > A > D > B > C > E** 计算疑点原因 `cause`，用于 s4 降级标记与报告层保守输出，**不派发补充任务**：

| 规则 | 触发条件 |
|---|---|
| F | 失效模式归责违例 / 自相矛盾 / 调用链下钻发现未排查组件 / 候选空间穷尽性 COV 违例 / 跨节点时钟门控缺失校准 |
| A | 定位指向或定界组件未分析 |
| D | 调用链证据指向未分析组件 |
| B | 定界根因未命中且与定位不一致 |
| C | 多分析器冲突指向不同组件 |
| E | 非CANN 判定但存在 CANN matched 组件 |

`cause ∉ {consistent, none}` → `mark_degraded`（`degrade_reason` 带 `cause=...`），由 s7 报告层 `Degraded_Resolution_Gate` 消费。

#### 2.3.5 失效模式归责与定向门控

- **失效模式四分类**（分析器阶段 3.5 三段核验：检测 → 职责响应 → 实际响应）：`graceful_reject`（按规格拒绝，应归 non_cann）/ `crash_or_corruption`（core/挂死/内存破坏/静默数据错误，应归 cann_issue）/ `non_spec_error_code`（拦截但错误码不规范）/ `omission_defect`（检测已实现但响应缺失的缺失型缺陷）
- **引擎无条件核对**：`exception_attribution_check` + `self_suspicion_check`；违例记规则 F，进入 s4 疑点与 degraded 标记
- **签名触发定向门控**（保持分析器 prompt 精简，按需注入）：
  - 拒绝类签名 → **Bidirectional_Verification_Gate**：提供方契约比对 + 调用方输入溯源双向核验
  - crash/core 类签名 → **Phenomenon_Evidence_Source_Gate**：定性前核对证据源清单（core 文件/dmesg/打屏/退出码/core_pattern 等）
  - 多节点 + 时间戳生命周期论断 → **Cross_Node_Time_Gate**：跨节点时间比较前必须事件配对/时钟校准并落盘
  - 套件构造 + 文档化限制 → **support_matrix_gap_rule**：降级为支持矩阵缺口候选，禁止高置信非CANN定案
- **日志-代码双向闭环**：日志→代码（上报点≠产生点）+ 代码→日志（归责假设须正向推导出可观察日志痕迹）

#### 2.3.6 一致性校验、缺陷代码反向验证与最终组件选择

- **一致性校验**：`P = matched=true 自认组件 ∪ cross_accused`，按 |P| 与 Non_CANN 短路条件输出 `consistent/inconsistent/non_cann/no_consensus`
- **复核协议**：主 Agent 只 accept/reject；reject 扩大 s6 目标并 degraded，不改变 verdict；无目标时引擎派生降级验证目标
- **缺陷代码反向验证**：bug 代码在目标仓内 + 可推导全部报错现象 + caller/callee 归属一致 + 拦截类双向核验 + 跨时钟域校准，全部成立才 `verified=true`
- **五分支最终组件选择**：`select_final_component` 以 S2 方向 × S4 located × S6 目标状态（`classify_s6_status`：verified / defect_located_partial / defect_absent_negated / search_failed / no_target）确定性产出唯一 `final_component`；报告层强制单值并做 `Single_Final_Component_Gate` / `Unique_Final_Conclusion_Gate` 校验

#### 2.3.7 解释完整性验证（双层防线）

- **定界层**（s2 内部 C5/C6）：现象清单逐条解释 + 正向覆盖（gap 门禁）与反向反证（排除替代假设）
- **引擎层**（s4）：`origin_coverage_check` 孤儿现象检查 + `boundary_divergence` 边界对账 + `_digest_unmatched` ERROR 签名未认领检查
- **报告层**（s7 三层递进）：候选重选 → 置信度查表（引擎分数）→ 降级标注 + 人工介入建议，保证输出结论对全部报错现象可解释或明确标注解释不了什么

#### 2.3.8 确定性护栏与降级语义

| 护栏（graph.json guards） | 默认值 | 触发行为 |
|---|---|---|
| max_transitions | 80 | 降级直达 s7 |
| max_wall_time_sec | 7200 | 降级直达 s7 |
| loop_signature_repeat_limit | 3 | 相同调度签名连续 ≥3 次 → 降级直达 s7 |
| node_result_max_retries | 2 | 关键节点重试耗尽 → abort；s6 → 按验证失败；分析器 → 标记 failed 继续 |
| consistency_review_required | true | s5 走主 Agent 复核 |
| review_max_rounds | 2 | 复核超时自动 accept 引擎判定 |

**降级语义**："能到 s7 必到 s7"——只要拿到分类结果即可生成报告，等价于受控的全局重规划；连分类都拿不到才 abort。s4 疑点检测、s7 硬门控、最终组件选择失败等均转为 `degraded` 标记 + 报告层保守输出。

#### 2.3.9 LLM 工程配套技术

- **兜底 skill 机制**：每个分析器必配一个兜底 skill（如 ge-analyzer→debug-ge），专属 skill 未命中时兜底，禁止裸分析
- **组件名归一**（`component_name_merge_rules`，28 条）：AscendC/MoE/FA/TBE/TE 等别名归一到标准组件名，消除跨 subagent 指称漂移
- **仓库子目录归属规则**：多组件共享仓库（如 ops-transformer 的 mc2/ 归 MC2、moe/ 归 OPS）按 `repo_path_attribution_rules` 判定归属，禁止仅凭仓库名归责
- **搜索资源约束**：所有 grep/rg 统一 timeout 30s + 单文件匹配上限 + 单组件次数上限，防 Token 爆炸与死循环
- **历史案例召回**：`references/wiki/` 已定位问题 WIKI，定界阶段用于扩展怀疑组件召回（仅增不减）与快速路径；`knowledge/boundary/` OKF 知识提供组件架构/传播/混淆对/错误码映射
- **知识门控**：`Knowledge_Gate` 将裁决条款原文注入 s2 prompt，并在完成侧核验 `knowledge_refs`；`Boundary_Skill_Gate` 强制加载领域定界技能
- **Token 优化**：主 Agent 禁读 01-04 中间产物全文，仅从 Decision 与结构化 JSON 获取信息

---

## 3. 开发与验证

> 环境要求、代码仓部署、输入准备、启动分析与结果查看见 [README.md](./README.md)；配置项参考见 [README.md](./README.md) 的「配置说明」小节。
> 代码仓缺失时分析器自动降级运行（置信度降一档并标注 `code_unavailable`），流程不中断；统一仓模式建议保留完整 git 历史，代码变更检查与 Git Log 追溯才可用。

### 3.1 引擎 CLI 直接驱动（自动化集成）

不经过 opencode，也可以直接用引擎 CLI 驱动整个流程（适合批量评测/CI 集成）：

```bash
# 1. 初始化（返回首个 Decision JSON）
python workflow/engine.py init --problem-id X --log-path /data/logs/X \
    [--source-path p] [--output-path p] [--description d] \
    [--source-component c] [--code-date d] [--chip-type c] \
    [--npu-card-count n] [--mode full|boundary|component|direct] [--component 组件]

# 2. 查询当前 Decision / 进度
python workflow/engine.py next   --problem-id X
python workflow/engine.py status --problem-id X

# 3. 回传节点结果（result-file 为 subagent 返回的 JSON 块落盘文件）
python workflow/engine.py complete --problem-id X --node s3_fanout \
    --task "GE:ge-analyzer" --result-file res.json

# 4. 步骤5 一致性复核
python workflow/engine.py review --problem-id X --accept accept --reason "认可引擎一致性判定"

# 可选：--workspace / --state 显式指定状态文件位置
```

Decision 中的 `tasks[].prompt` 已含 subagent 配置路径、输入参数与 Return Schema，直接作为 subagent 任务下发；`parallel=true` 时所有任务应并行启动。同一 problem_id 存在 running 状态时禁止重复 init。

### 3.2 测试与验证

```bash
python -m unittest tests.test_workflow_engine -v   # 引擎状态机单元测试
```

---

## 4. 延伸阅读（文档索引）

| 文档 | 内容 |
|---|---|
| `README.md` | 项目使用指南：部署、输入准备、启动分析、模式与结果查看 |
| `README_SYSTEM.md` | 本文件：系统设计与实现说明 |
| `docs/DYNAMIC_WORKFLOW.md` | 动态工作流架构：动机、引擎设计、护栏、已知限制 |
| `docs/DYNAMIC_WORKFLOW_IMPL.md` | 引擎源码级实现逻辑详解 |
| `docs/ARCHITECTURE.md` | 设计原则、七步工作流、置信度体系 |
| `docs/DEVELOPMENT.md` | 开发规范：主Agent/Subagent/Skill 三层开发约束、一致性检查清单 |
| `docs/DIRECTORY_STRUCTURE.md` | 目录结构说明 |
| `scripts/README.md` | 工具脚本清单与用途 |
