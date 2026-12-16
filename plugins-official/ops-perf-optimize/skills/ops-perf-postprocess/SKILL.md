---
name: ops-perf-postprocess
description: 用于将验收后的性能优化 demo 回集成原工程，保护非目标芯片族并对两个全集检查退化及原代码回路由。触发：仅由 ops-perf-optimize 工作流按阶段派发时使用。
---

# 后处理

从派发信封读取 `WORKFLOW_ROOT`、`WORKFLOW_SCRIPTS`、`REQUEST`、`RUN_MANIFEST`、`WORKFLOW_STATE`、`CODE_DIR`、`TARGET_SOCS` 和输入/输出路径；manifest/state 必须已初始化并通过身份核验。只执行当前阶段，返回状态、产物绝对路径、源码/二进制 SHA、门禁与未决项，不以对话替代产物。输入缺失、证据身份不一致、阶段前置未满足或缺少写入范围时返回主 Agent，不猜测环境或权限。

信封中的路径均为解析后的绝对路径；调用工作流脚本（`scripts/` 目录下）必须直接使用这些绝对路径，不要把 `$WORKFLOW_ROOT`/`$WORKFLOW_SCRIPTS` 当作环境变量。工作目录内对普通文件的常规相对路径操作不受此限制。

## 语言路由

从已确认的 request（freeze 前）或 manifest.configuration 读取 `backend`，缺省为 `ascendc`。先加载本阶段 Skill 和 `ops-perf-acceptance-criteria` 的共享验证契约，其余技能按本阶段任务调用，使用前完整读取。

- `ascendc`：执行下文的 AscendC 步骤，保留原有 TTK、工程工具及排障要求。
- `cannbot_dsl`：执行下文的 DSL 步骤；共享验证与领域边界见 `ops-perf-acceptance-criteria` 的 [cannbot-dsl.md](../ops-perf-acceptance-criteria/references/cannbot-dsl.md)，功能验证使用原 pytest/checker/golden。原工程包含 Native/AOT、C++ 扩展或注册入口时保留相应工程检查；生成 AscendC 中间代码本身不要求改造为 C++ 注册工程。

启用 schedule_policy 时，两条路径都先读取 [调度契约的回集成要求](../ops-perf-acceptance-criteria/references/async-schedule-contract.md#回集成身份与全集门禁)，准备实际集成 root、全集 scope 和 source/build/load 链，再执行原验收；最终提交带 integration 链的 schedule runtime conformance gate。

两条路径均执行冻结输入、源码隔离、精度、性能与阶段交接门禁；DSL 按其共享验证契约补齐编译及实际加载证据。语言选择只决定具体工具和执行步骤，不授予跳过验收的权限。客户端若自动预加载声明技能，仍按上述适用范围执行。

## 知识回流（按启动时的用户选择）

读取冻结的 `manifest.configuration.experience_policy`。`id=disabled` 时跳过本节，在现有 `VERIFY_REPORT.md` 记录用户选择不回流；开启时按下述逐轮追溯整理经验。旧请求缺字段时沿用已有授权，不自动补新策略。

**先核对来源与轮次。** 根据用户指定范围及 request/manifest/state 确认任务和 run 根目录；回顾多个任务时分别列出，不以一个现成蒸馏文件代表全部来源。逐轮读取 `analysis.md`、实施契约、`selection.json`、本轮/累计 effect 及其原始证据，沿最终保留实现追溯早期晋升轮次；诊断轮、未完成轮和缺失材料分别注明。精确移植或复用已有实现时，沿契约引用补读其来源改法与已有实验，不把“移植”当作没有优化方法。

**从 case 效果提炼方法。** 先定位有实测提升的轮次与 case，再整理失败、诊断和未验证路线；最终目标未达、后续回退或某方案未保留，都不能抹去先前有效提升或局部收益。将实际方法、适用分支、case/shape、比较双方身份、耗时/差值或加速比、统计口径、采用状态与证据对应起来。候选效果与最终保留效果、本轮增量与原始基线累计效果分别说明；仅有组合实验时记录组合收益，不给单项改法分摊加速比。

复用既有记录，提炼适用条件、具体改法与新增成本、实测结论、失败边界、采用/避免/重试条件及复核方法。相同机制可合并多轮证据，已有卡优先更新或补充案例；未单独建卡的方法注明已有卡覆盖、证据不足或其他具体去向，不用卡片数量代替经验覆盖。知识回流不新增独立评审或质量门禁，不改变原精度、性能和回集成验收。

先抽象“问题或机制—具体方法—适用边界”，据此确定通用标题和文件名；去掉来源算子名后仍应能理解并检索该方法。具体算子、方向和轮次作为案例来源保留在正文及检索别名中，不直接沿用任务名或旧材料标题。检索交接先用不带来源算子名的短查询核对方法入口，再用来源名查询核对案例入口；阅读全文确认命中的方法与适用边界，区分实测成功、失败和未验证结论。

1. **定位并复用。** 从派发的 `KB_ROOT` 或工程 `.cannbot/knowledge.env` 定位知识仓，读取目标仓的 AGENTS、Registry、Profile 和已有 Ingest 入口；语料使用用户指定的语料仓或独立目录。先查同平台、同语言、同问题的卡片并阅读全文，再决定更新、合并或新建，沿用接收仓的工具和格式。
2. **集中存放语料。** 一个优化任务使用一个独立语料目录。已有语料仓时直接写入其 `ops-perf-optimize-corpus/<task-id>/`（已有目录约定优先）；未指定时使用 `$OUTPUT_DIR/integration/corpus-data/<task-id>/`。其中 `before_code/`、`after_code/`、`trajectory/`、`optimization_records/` 分别组织冻结基线源码、最终验收源码、真实可见的优化会话及各轮原始记录。保留失败和未采用方案，缺失材料据实列明。
3. **优先软链接。** 本地整理直接引用现有文件；需要目录视图时用相对软链接连接到稳定的原件，复用已有链接，不重复复制源码、日志、会话或整棵 run 目录。优化前后代码按冻结 commit/tree 定位，避免链接到仍会变化的工作树。只有脱敏、归档或接收仓需要独立文件时才生成必要副本，并登记原件与副本的身份、变换和对应关系。
4. **经验直接回流到本地知识库。** 本轮已回流经验统一使用 Runbook，按冻结 backend 写入下表中的 `runbooks/performance/`，不另投 `optimizations/`。遵循目标仓 Runbook Profile 和已有 Ingest/轨迹摄入流程，记录触发条件、检查与探针、原始观测、采用/避免/重试条件及验证信号，区分观察、推断与未验证结论。语料保留在独立目录，卡片引用语料来源；同一正文只维护一份，不在语料目录或插件中另存卡片副本。

   | backend | 本地知识库经验卡路径 |
   |---|---|
   | `ascendc` | `knowledge/ops/ascendc/runbooks/performance/<slug>.md` |
   | `cannbot_dsl` | `knowledge/ops/cannbotdsl/runbooks/performance/<slug>.md` |

5. **完成本地入库与检索交接。** 用户启用知识回流后执行上述本地经验沉淀，复用知识仓 Ingest 的查重、逐层导航、日志、Lint 和索引维护流程，再用目标平台、语言、`--type runbooks` 及卡片实际 `--status` 查询核验可召回。写入 Markdown 或导航链接不等于进入 Query 索引；索引更新属于本次回流的维护动作，分析阶段的 Query 仍保持只读。状态与平台按实际证据填写；draft 不冒充 stable，平台尚未定位的草稿不声称可被目标平台查询召回，报告中登记状态及待补证条件。知识仓缺失、不可写或维护失败时，在 `VERIFY_REPORT.md` 保留具体缺口和目标路径，不另建一套卡片目录。

本地回流不自动发布；用户已授权外部投稿时，先交付语料并核验可获取的固定提交，再由知识卡引用该提交，复用已有合格提交与授权。Git 提交软链接只保存链接本身，对外归档按接收仓机制提供所需实际载荷并核验，避免发布后指向作者本机。

语料清单沿用接收仓格式，记录实际相对路径、字节和 SHA；导出会话只包含本任务可见的用户/助手内容与工具调用，排除隐藏推理、凭据和任务外内容，脱敏副本单列变换。复用既有记录核对代码身份、逐 case 结果和采样口径，归档不触发重新上板。回流规则直接维护在本步骤，不依赖某个语料或知识卡 PR 的实例。

在现有 `VERIFY_REPORT.md` 记录“来源任务/轮次—实际方法—受影响 case 与效果证据—采用状态—知识卡或未入库原因”的对应关系，以及语料目录、知识卡路径、来源提交、已执行验证、缺项及交付状态；逐 case 明细引用原 effect，不另复制采样。投稿、合并和默认检索可见按实际情况分别说明。遇到路径、链接或导出异常，修复生成入口或原始映射后重用现有流程。

## 知识卡使用评分（运行收尾）

本次优化、验收与回集成结果明确后，交付后处理终稿前，汇总各轮 `knowledge-decision.json` 的实际 `adopted` 卡片及其他阶段有明确采用记录的引用，按 `(path, card_sha256)` 合并同一版本的多次使用，在现有 `integration/VERIFY_REPORT.md` 写入使用评分表：卡片 Concept path、`card_sha256`、使用轮次/阶段与用途、1–5 整数分、评分理由及对应分析/实施/验证证据。仅命中、阅读或未采用的候选不计入使用评分；原始决策文件和 Query receipt 保持原样。

| 分数 | 本次实际作用 |
|---|---|
| 5 | 非常有用，显著帮助关键决策、实施、定位或排除错误方向 |
| 4 | 明显有用，对任务推进有实质帮助 |
| 3 | 有一定帮助，部分信息被有效采用 |
| 2 | 帮助较小，实际贡献有限 |
| 1 | 实际用过，但对本次任务基本没有作用 |

依据实际贡献说明分数，不按加速比或任务是否达标机械换算；失败候选中的有效诊断和避错也属于贡献。未使用知识卡时写明“本次未使用知识卡”；采用记录或结果不足时列明无法评价的卡片与缺项，不补造分数。评分独立于 `experience_policy`，关闭知识回流仍评价实际用过的卡片；反馈保存在本地报告，不回写知识卡正文、状态或 Query 索引，不增加验收门禁。

评分随 `VERIFY_REPORT.md` 在原后处理保存点归档，主 Agent 在最终交付中给出评分表位置。已登记的报告如需补评分，按原状态/证据更新流程重新登记其 SHA，保留历史记录。

## 代码检视（选中时）

启用 `CODE_REVIEW_SKILL` 时，按 `CONDITIONAL_SKILLS` 的绝对路径读取并执行该 Skill。AscendC 用本地文件检视模式，DSL 按修改的源码和 diff 检视。以集成前的版本与最终集成版本为准，只检视本次改动。将所用 Skill、版本范围、检视发现或无发现结论写入 `$OUTPUT_DIR/integration/code-review.md`，随阶段产物登记。若最终无代码差异，记录版本范围和空 diff 结论。

## AscendC 执行与交付

1. 读取 [postprocessing.md](references/postprocessing.md)，核对最终保留 commit（final 标签）的全集证据、workspace-manifest、兼容矩阵和冻结集合。
2. 按 [merge-protocol.md](references/merge-protocol.md) 执行合并交付：先用 `git_workspace.py merge-check` 判定条件①（fast-forward 等价）/条件②（并发变更）；条件①免两套全集重测（树哈希等价 + 原工程重建产物 SHA 比对 + 按冻结回归验收子集的回归验证 + 证据复用清单），条件②全量复验。发现原工程并发改动先返回冲突证据。计划提交主 Agent 冻结后实施，注册/直调均保持原入口。
3. 加载 共享源码隔离路由（`$WORKFLOW_ROOT/workflows/references/source-isolation.md`）与 `ops-perf-acceptance-criteria` 的精度、性能采集与抖动路由；按基线 `source-compatibility.md` 中的 NpuArch 归族，在目标设备上验证并记录实际型号；审阅同族泛化，不得新增具体型号专属门禁，回写 diff 中不得写死核数/UB/L2 等硬件参数（同族资源差异以实际平台查询处理）。
4. 执行原工程前后功能全集、性能全集精度与逐 case 性能检查；冻结的预期报错行按参考文档检查前后错误语义，不编造 kernel 耗时。冻结策略要求回路由时按真实输入谓词回原代码，新身份完整复验。无优化时仍交付有覆盖证据的 no-op。
5. 目标算子工程存在冻结 GEIR 用例时执行 GEIR 回归门禁：先失效 `$HOME/atc_data/kernel_cache/` 下该算子的旧缓存（GE atc kernel cache 不按 kernel 源码哈希，重建后可能静默复用旧 kernel），再用冻结用例与原 golden 重跑 `src-static`/`src-dyn`/`bin-static`/`bin-dyn` 四组合并全部通过；ACLNN 功能回归通过不能替代 GEIR 回归。命令与证据要求见 [postprocessing.md](references/postprocessing.md)。
6. 仅用户要求 CANN-Bench 时读取 `$WORKFLOW_ROOT/workflows/cannbench-a5-baseline-collection.md`。
7. 交付安全/精度 gates、目标 SoC 的 `postprocess-performance-<soc>.json`、回路由证据和 `VERIFY_REPORT.md`。两个全集均须通过后处理门禁。快进合并时，复用已有全集结果须提交 `merge-equivalence.json`，证明合入版本与已验收版本等价。最终报告引用集成后的真实身份。阶段产物写入 `$OUTPUT_DIR/integration/`。

## DSL 执行与交付

1. 合并前核对与合并交付：核对最终全集证据与 workspace-manifest；按 merge-protocol 把工作分支（final 标签）合并回原工程目标分支，fast-forward 等价/并发变更分路与 AscendC 同构（树哈希 + blob 一致性机器证明替代逐文件移植）；发现原工程并发改动先返回冲突证据，用户工作树脏改动归用户。计划提交主 Agent 冻结后实施，保持原 Python 入口与公开契约。
2. 回到原 Python 调用链一次验收：功能用例就是性能用例，同一冻结集合先按原 pytest/checker/golden 判精度，再按统一采集协议做 before/after 性能对比，不另造额外验证集，整体越快越好。
3. 交付目标 SoC 的 `postprocess-performance-<soc>.json`、回路由证据、stage=integration 的 `dsl-compile-evidence.json` 与 `VERIFY_REPORT.md`。冻结集合的功能和性能检查均须通过后处理门禁。快进合并时，复用已有全集结果须提交 `merge-equivalence.json`，证明合入版本与已验收版本等价。最终报告引用集成后的真实身份。启用 schedule_policy 时按调度契约提交带 integration 链的 runtime conformance gate。细则见 [DSL 回集成](references/dsl-integration.md)。阶段产物写入 `$OUTPUT_DIR/integration/`。

需要调用工具时使用 `$WORKFLOW_SCRIPTS/`；写进度或提交保存点时按需读取 `$WORKFLOW_ROOT/workflows/references/state-reporting.md`。保持现有 phase/round/gen 键，代码与证据身份不变时复用已有结果。阶段内不加载主编排 Skill `ops-perf-optimize-workflow` 或其他阶段 Skill；工程机械能力与共享验证能力按上述路由调用。
