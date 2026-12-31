# 性能优化编排契约

本文件是阶段顺序、分工、恢复和完成条件的唯一工作流真源。技术细节按需查对应 Skill，功能、精度和性能判据共用[验收标准](../../ops-perf-acceptance-criteria/SKILL.md)。

## 1. 谁持有上下文

**主 Agent 负责整条优化思路。** 连续保留当前瓶颈、已排除假设、源码改动、实测差距和下一步。阶段名是保存点。按下表使用操作指南，分析、实施和下一轮之间直接继续。

| 保存点 | 默认执行者 | 操作指南 |
|---|---|---|
| `baseline` | 一次性子代理 | [ops-perf-baseline-evaluate](../../ops-perf-baseline-evaluate/SKILL.md) |
| `analysis` | 主 Agent | [ops-perf-analysis](../../ops-perf-analysis/SKILL.md) |
| `implementation` | 主 Agent | [ops-perf-implementation](../../ops-perf-implementation/SKILL.md) |
| `integration` | 一次性子代理 | [ops-perf-postprocess](../../ops-perf-postprocess/SKILL.md) |

基线和后处理各有独立输入与完整交付物，通常各派一个通用 subagent，交付后结束。主循环中，若几句背景和少数文件就能定义独立问题，且分开处理能节省关键时间或避免支线挤占核心上下文，可随时按[委派指南](../workflows/task-prompts.md)派实验或编码任务。需要多次同步判断、依赖大量隐含背景或自己做更便宜时，直接处理。没有独立任务就不派。客户端不支持子代理或用户指定单代理时由主 Agent 就地完成，沿用相同验收标准。

主 Agent 统一管理授权、设备、方案与源码范围、版本选择、状态和终态。所有执行者遵守[共享机执行纪律](../workflows/references/execution-discipline.md)。同一设备的采集排他执行，独立构建或静态分析可并行。子任务互不覆盖源码、产物或日志，不写共享状态。诊断观测可用于决定下一步，不能代替正式采样。

### 运行目录

- `optimization-request.json` 保存已确认意图。`run-manifest.json` 冻结请求、源码、环境、用例和 SHA。`workflow-state.json` 保存进度、证据身份与决策。`性能调优报告.md` 由脚本持续生成。
- `baseline/` 保存工作区、环境、目标与原版证据。`analysis/roundN/` 保存诊断和方案。`implementation/roundN/` 保存实现、验证与选择。小实验在所属轮次下各用独立目录。
- `source-evidence/` 只归档工作区源码证据。`implementation/` 保存最终候选全集验收与 final 标签，`integration/` 保存合并、回归与交付证据。

## 2. 请求和基线

按[启动配置](request-intake.md)确定 `backend`、`tuning_mode`、目标、库存和授权。`backend` 默认为 `ascendc`，不按后缀猜测。`cannbot_dsl` 冻结 `dsl.repo_root`、原 `entrypoint`、`execution_mode=jit|aot` 和 `workload_scope=network_cases`。DSL 默认 standard，只有用户明确要求才启用 generalization。保留网络 case 的长度、索引或页表分布、mask、量化和 metadata 配置。沿用原 pytest/checker/golden、真实工程入口和适用的 TTK、Native/AOT 或扩展检查。

基线代理接收已确认请求，完成预检、[工作区准备](../workflows/references/harness-git.md)、用例冻结、原版构建、功能基线和对标采集。环境有 fail 时禁止 freeze，warn 有理由可继续。仅需生成库存时才生成。超过调优子集上限时由主 Agent 按已有授权确认或请用户决定，禁止静默重选。对标设备不同不自动切换模式。

首次 freeze 前允许 manifest/state 待建。冻结后由主 Agent 初始化状态，后续获准的 attach/confirm 串行执行并用 `sync-manifest` 同步。未声明的身份变化按 `stale_inputs` 处理。恢复时先检查已有 manifest 和保存点，避免重新建基线。

原版实测前先用 `execution-identity.json` 核对源码、构建和实际加载产物同源。身份探针只证明加载关系。核对基线 commit/tree、功能与兼容性证据、工作区登记、预检及精确覆盖性能全集 × TARGET_SOCS 的目标证据。DSL 在基线、最终实施、集成三个出口另核验 `dsl-compile-evidence.json`。参考仓不作候选导入后备，实际加载不能靠同名 kernel 或退出码推断。

## 3. 主 Agent 的工作循环

### 诊断与试验

基线取证时可先读源码和分析已有测量。授权、隔离范围和必要输入明确后可先做实验与局部试改。正式评估前核验基线，再按冻结目标、上一轮选择和未决问题判断。在同一上下文复用已核验信息，缺细节时按路径读原件。结合[分析标准](../../ops-perf-analysis/references/analysis-execution.md#分析标准)选择知识库、最佳实践、优化方法和理论建模。MC²、AscendC 静态性能检视及 API 检索仅用于适用的 AscendC 路线。预测辅助决策，正式选版依据实测。

先确定哪项观测能区分当前猜想。可自己做或让 `probe` 在专用副本做独立对照。对返回结果核对版本、变量、样本和可比性，记录支持、反驳或仍未知的依据。关键负载特征变化时只作定性参考。试验不占独立方案轮次，不允许把正式样本改记为试验。

允许多条试验同时在途，主 Agent 收到一项结果即可更新判断。用 [experiment](../workflows/references/state-reporting.md#并行实验) 按 ID 记录父版本、变更、条件与证据。探索只需授权文件或目录，复用工作区和可核验的构建缓存。并发写入用独立副本，短测可在同一候选进程内批量执行，禁止混入正式结果。单次探索无需 Git 提交、行号冻结、完整实施契约或阶段报告。

以下轮次均指正式评估。计算映射、精度路径、收益依据、目标差距和未决方向在实施契约或 `analysis/roundN/analysis.md` 中记录一次。复用已有逐例数据，可按瓶颈归组。DSL 按[净收益评估](../../ops-perf-analysis/references/dsl-analysis.md)核对完整调用成本。`needs_probe` 先取证，`deferred` 保留重试条件，`ready_for_implementation` 才冻结实施方案。原短程序可在接口和依赖范围内整体重排。

### 开发与正式采集

将实验转为正式候选时，回到可信父版本，核对原授权与拟应用的变更，先登记 `implementation-contract-<scheme_id>.json` 及[源码隔离范围](../workflows/references/source-isolation.md)的 SHA。每轮最多一个正式方案，`exact/forbidden` 约束实现路线。自己修改，或将边界明确的局部实现交给 `patch`。在同一契约内可反复调试修正。需要改方向、依赖或范围时先保存本轮结果，下一轮重新分析冻结。

**补丁返回后主 Agent 接手。** 核对父提交、实际 diff、范围和必需特性，在受控工作区应用并确认候选身份。主 Agent 负责候选构建与加载核验、功能和精度验证、正式性能采集、结果分析及下一轮决策。遇到冲突、过期基线或不完整交付，先处理差异，不能将代理自检当作验收。

各阶段以 `inspect.performance_standard` 和[统一采集协议](../../ops-perf-acceptance-criteria/references/performance-collection.md)为准，通过 `ops-profiling-report` 采集。按同协议比较完整调用，编译和初始化另列。身份和协议一致时复用，测量边界无法覆盖时保留 pending。按[效果判定](../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)复核波动，正式计划注册后不得择优重采。

仅当请求启用 `schedule_policy` 时执行[调度契约](../../ops-perf-acceptance-criteria/references/async-schedule-contract.md)。分析时核对独立程序、资源约束与候选模型，实施时核对生成代码和运行证据。同步或所有权关键未知先取证。集成改变路由、编译选路或身份时重新核验。

### 选版和下一步

主 Agent 有待试方案时在分析保存点登记[候选清单](../../ops-perf-acceptance-criteria/references/architecture-search.md#候选前沿与搜索执行frontier)，没有新方向时沿用已有清单。按[选择与验收](../../ops-perf-implementation/references/selection-and-final.md)记录 `selection.json`、效果、失败归因和重试条件。未实施用 `no_candidate`，预筛淘汰用 `screened`。诊断、局部加速或未实测的拼接代码不能晋升。

区分下轮探索起点 `inspect.search.anchor` 和最快合格全集版本 `inspect.best_performance`。原版参与选择，没有可信净收益时保留原版。正确但未改善的实现可以继续探索。已取得净收益的候选即使未达最终目标也可保留。

新请求默认启用 `architecture_search_v1`。按[搜索决策](../../ops-perf-acceptance-criteria/references/architecture-search.md)登记父提交与树、已接受依赖及机制证据。`inspect.search.next_action` 供参考。主 Agent 可根据实测调整方向、重规划或收尾。编译、精度、无效采集或待确认结果不计无收益。重规划不重置轮次。

## 4. 循环与退出

### 标准模式

按用户约定执行 `fixed_rounds`（默认 5 轮）或 `target`（可设 `max_rounds`）。遵守明确的预算、继续条件和暂停点，不自设轮数上限。用户留有裁量空间时，主 Agent 根据可比实测、剩余收益和验证成本决定是否继续。目标未达也可完成验收并交付最佳可信版本，说明停止原因和剩余差距。

- `case_convergence` 和 [逐例账本命令](../workflows/references/state-reporting.md)用于选例和恢复。未决项、未试方向或缺少逐例裁决不阻止收尾。无需穷举或补齐证明。
- 预算用完记 `budget_exhausted`。可比实测支持当前方向收益有限时可用 `no_material_improvement`。仅在有可信[上限依据](../../ops-perf-analysis/references/analysis-execution.md#效率与理论上限)时使用 `ceiling_bound`。零方案或短期停滞不能证明已达硬件上限。

### 泛化模式

基线准备默认 1000 条性能和功能合一用例及精确覆盖的竞品证据。主 Agent 先测当前全集，按[选例方法](../../ops-perf-analysis/references/generalization-selection.md)从 `ratio < 1.0` 中确定性选择最多 30 条。按[比值规则](../../ops-perf-acceptance-criteria/references/ratio.md)以几何平均 ≥ 1.0 且最小值 ≥ 0.6 判定，再按比值、有效性能和复杂度选版。

内层最多 3 轮。达到门限、无不达标用例或到上限时由主 Agent 执行外层全集验证，未达标且仍有预算则继续分析。外层最多 2 次，恢复不清零。保留涉及和未涉及路由的核验，最终标明 ACHIEVED 或 NOT_FULLY_ACHIEVED。

## 5. 异常与边界

- 公开 API、原约束、dtype/format、用例、golden 和阈值不变。按目标 NpuArch 族泛化，记录实际测试型号，未测型号不得记为已验证。原工程在后处理前只读，受控 Git 工作区操作除外。
- 基线或加载身份不一致时修正构建和加载路径，该身份上的运行结论失效。采集缺失则补证。校验器与冻结用例语义冲突时修正映射或工具并重验原门禁，不得放宽标准。
- 已证实 `known_baseline_failure` 且未恶化时可 `conditional_pass`。新增或恶化失败、符合性失败或崩溃只修复或淘汰当前候选，其他候选和当前基线继续。未证实的失败不得归为基线问题。
- 精度诊断固定持续执行。精度诊断没有自动停止预算，不设总时长、轮次、Agent turn 或 token 上限。命令级防挂死 watchdog 只用于单条命令。性能探索停止不截断未完成的精度诊断，用户明确取消整个任务时立即终止。
- 外部资源阻断时记录 blocker、证据和恢复点。仅在记录具体故障和恢复尝试且仍无法推进后使用 `workflow_error`。目标未达或方向未知不属于工作流故障。

## 6. 状态、恢复与报告

启用本地知识库（用户要求、`CANNBOT_KNOWLEDGE_ROOT` 或项目 `.cannbot/knowledge.env`）时，首次查询前从项目运行 `knowledge-query` 的 `discover --json`，指定仓根时传 `--knowledge-root`。复用返回的绝对路径 `KB_ROOT`，按需传给相关任务。未启用或用户关闭时省略。不可用记 `kb_unavailable` 并继续。

主 Agent 按[状态与报告](../workflows/references/state-reporting.md)串行操作 `workflow_state.py`。分析和实施可提前登记 `in_progress`，用 `progress` 记录进展。各阶段按序验收后才标记 `complete`，开始集成前必须完成前三阶段。保留 `phase.baseline/analysis/implementation/integration` 和原 round/gen 键。`phase.analysis` 记录首次方案分析，`phase.implementation` 在最终全集验收后完成。独立实验和补丁沿用本轮进度与证据，不增设阶段或独立状态文件。

中断或压缩后先 `verify`，再查 `inspect --brief`，按需用 `inspect --stage <键>` 及原件补齐当前假设、版本、未决项和下一步。核实归属和真实完成度，文件存在、保存的 SHA 未变或子代理结束都不足以证明通过。仅有基线副本时不能视为已实施。子任务空返回先核对现有产物与运行中工作，优先续接或直接补缺，不重复已验收构建和采集。

用户调整目标或暂停时先登记决策。等待用户答复或外部阻塞时暂停派发，收到答复或确认阻塞解除后以 `decision --decision` 记录依据再恢复。只停止探索且仍需交付时保留最后可信版本继续验收。取消整个任务则停止派发、清理相关进程并释放设备，仅保存可信结果和恢复点，不追加验收或回写。

## 7. 交付与完成

主 Agent 对最终保留 commit（final 标签）完成功能和性能全集验收。保留基线或到达上限时也要验收。随后按已审核的原工程范围委派后处理。快进等价需 `merge-equivalence.json` 及复用清单。并发变更先处理冲突、重新冻结范围并全量复验，不覆盖用户修改。回路由形成新身份时重新验证。

复核 `VERIFY_REPORT.md`、安全和实际加载证据、每个目标 SoC 的 `postprocess-performance-<soc>.json`。两个全集无新增或恶化的精度失败，性能过逐例门禁，变更路由和 no-op 有最终身份证据。冻结 GEIR 用例时核验清缓存后四组合全部通过，ACLNN 不能代替 GEIR。按配置执行[知识回流](../../ops-perf-postprocess/SKILL.md#知识回流按启动时的用户选择)，提前结束时仅据已有材料评分。启用回流时可在交付验收后独立处理，记录任务和进度，未完成的回流不得报为已完成。

成功或声明收敛前，收回在途结果或实际清理进程并登记取消。`finish --status success` 要求四阶段完成、冻结配置一致且正式证据有效。普通实验附件缺失仅警告，正式依赖仍须复验。

主 Agent 对照功能、计时和交付版本，结合实际差异与加载记录判断哪些证据可复用。按冻结的 `scope` 和指标核对最终集成实测，分别报告任务完成、目标达成和未决项。证据不能归属交付版时说明缺口，不把其他版本的结论转给它。外部测评结果单列。
