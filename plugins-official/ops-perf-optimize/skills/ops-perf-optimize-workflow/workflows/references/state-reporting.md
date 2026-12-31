# 状态与报告

`workflow-state.json` 使用事件化 schema：

- `stages.<name>`：`status`、`started_at`、`completed_at`、`elapsed_seconds`、artifacts、context；性能保存点另有 `performance`，记录实测候选、选择结果、统计范围及 effect 摘要路径，不复制逐 case 数据；
- `events[]`：阶段变化、进度、诊断、人工决策与标准调整；
- `precision`：原始基线失败、候选新增/恶化失败、当前假设、已排除假设、下一步；
- `operator`：是否等待人工、问题和安全恢复点；
- `case_convergence`：逐 case 收敛账本。脚本在每个性能保存点完成时按 `performance-targets.json` × 累计实测 × 已登记 verdict/豁免自动重算；逐 case 保存 `status`（`pending`/`headroom_open`/`optimized`/`converged`/`waived`）、`target_us`、`best_us`、`gap_us`、证据保存点与 verdict 身份。参考实现晋升后旧 verdict 标记 `stale_verdict` 并降级。

主 Agent 串行调用 `workflow_state.py` 更新状态。脚本加锁、原子替换状态并重绘同目录 `性能调优报告.md`。假设有结论、候选状态变化或需要恢复时用 `progress` 留下证据和下一步。子任务将结果返回主 Agent，不单独登记阶段。

登记时只引用已有原件，状态记录其 SHA。`verify` 复核冻结输入和正式证据。正式保存点失效时返回 `invalid`（退出码 2），依赖它的结果待复核。修复原件、重新验收并登记失效保存点后再核验，重复查询或核验不能恢复失效的成功结论。

### 保存点与报告刷新

主 Agent 使用 `workflow_state.py mark` 命令串行登记阶段状态、证据与性能摘要，形成保存点；重要保存点、恢复校验、终态及显式 `render` 完整重算报告。普通进度和实验事件仅更新现场部分，沿用上次已核验的性能和搜索片段。片段损坏时重建。展示片段不能作为验收依据。

- 工作开始时用 `mark --status in_progress --next-action <本阶段动作>` 标记。首次基线在 freeze 前尚无状态，收到 manifest 再 `start`。缺少真实开始时间时保留未知。
- 验收后 `mark --status complete --message <验收结论> --next-action <后续动作>`：刷新结论和恢复点；轮次完成同时登记下述性能摘要。未指定下一动作时显示阶段对应提示，不沿用上一阶段动作。
- `progress` 记录执行进展，不替代验收结论或性能保存点。下一轮开始前先完成上一轮终选登记；未达交付要求的候选保留实测记录。

当前性能按完成时间选取，同一时间戳按完成事件顺序确定；重新加载、派发和重绘不改变选择。失效保存点明确标记待复核，不退回历史结果冒充当前验收。

上下文仍在时直接复用已核验信息。恢复前先 `verify`，再用 `workflow_state.py inspect --state <path> --brief` 取当前阶段、目标、探索起点、最佳版本、下一步和有限的待办样例。`--brief` 省略历史事件和产物清单，待办与错误各取至多 3 项。`performance_overview` 仅供浏览。未显示或空值不能用作完成依据。需要全部未决用例、候选、证据或采样设置时，用 `inspect --state <path> --stage <key> [--stage <前置阶段键>] [--recent 3]` 选取字段或按路径读取原件。`inspect` 校验清单身份，不能替代 `verify` 和阶段验收。无需在每次写后重读报告。

### 四阶段保存点

`configuration.workflow_layout=four-stage-v1` 保留 `phase.baseline`、`phase.analysis`、`phase.implementation` 和 `phase.integration`。主 Agent 复核结果后以 `mark --status complete --artifact ...` 登记。`phase.analysis` 记录初次方案分析，轮内继续使用 round/gen 键，`phase.implementation` 在最终候选全集验收后完成。`probe` 和 `patch` 的证据归入本轮，沿用已有阶段与保存点。

`phase.analysis` 和 `phase.implementation` 可提前标记 `in_progress`。此时只做分析、授权范围内的试改和探索。正式决策须有已验收的基线。按基线、分析、实施、集成的顺序标记 `complete`，进入集成前完成前三阶段。已有信息可引用原件。

- 在基线阶段登记 `preflight-report.json`、`performance-targets.json`、`workspace-manifest.json`、兼容性与功能验收证据、冻结集合、基线 commit 和构建加载原件。核对预检状态、请求和目标来源，fail 必须修复，warn 说明原因。`环境检查报告.md` 和 `性能目标.md` 按需生成。
- 兼容性证据可登记 `source-compatibility.md`，或在 `workspace-manifest.json` 的 `source_compatibility` 中提供完整目标列表 `target_socs` 和两段非空说明 `public_interface`、`shared_routes`。保留支持范围、实际验证设备和共享路由的依据。
- 在分析阶段登记 `analysis.md` 或有效的 `implementation-contract-<scheme_id>.json`，可复用已完成的 `round1.analysis`（泛化模式为 `gen.round1.analysis`）中登记的材料。有就绪方案时仍按轮冻结契约及范围。无方案时保留逐 case 达标情况和诊断依据。
- 在实施阶段核验最终提交、归档、功能全集和逐轮 gate、selection、effect 证据。已完成全集 `final.performance` 时可省略 `final-performance-comparison.md`。
- 基线与实施的功能验收可分别用 [acceptance-run-manifest.json](../../../ops-perf-acceptance-criteria/references/precision-policy.md#功能验收记录) 代替功能验收 Markdown。实际比较原件、已知失败的对照和附加严格精度证据仍需保留。
- 在集成阶段登记 `VERIFY_REPORT.md`、每 SoC 的 `postprocess-performance-<soc>.json` 及源码、构建、路由和精度证据。复核两类全集的实际覆盖、回退与原始 CSV。
- manifest 指定 `code_review_skill` 时，integration 登记 `$OUTPUT_DIR/integration/code-review.md`，随阶段产物核对哈希。

### 并行实验

主 Agent 可同时推进多个独立假设。把文件、参数、失败日志留在各自的实验目录，在现有状态中按唯一 ID 记录开始和结果。下面以已登记工作区的 `op/kernel.py` 为例，代码路径相对 `code_dir`，脚本和证据使用绝对路径。

```bash
wf="$WORKFLOW_SCRIPTS/workflow_state.py"
state="$OUTPUT_DIR/workflow-state.json"
python3 "$wf" experiment start --state "$state" --id tail-a \
  --change '只调整尾块读取' --conditions '对齐与相邻非对齐用例' --allow op/kernel.py
# 完成独立实验，保留原始证据后登记
python3 "$wf" experiment finish --state "$state" --id tail-a \
  --observation '对齐输入不变，非对齐收益待确认' --evidence "$OUTPUT_DIR/analysis/tail-a/result.json"
```

- 只读探针省略 `--allow`。写入时可重复传入已授权文件或目录。并行写者各用隔离副本，由 `--workspace` 指定本次 run 内已检出相同父版本的 Git 工作区根目录。轻量探针可使用授权副本并登记只读观测。`--evidence` 可重复提供文件，`--elapsed-s` 可选，默认记录从开始到返回的实际时间。
- 先清理实际进程并释放设备，再用 `experiment cancel --state "$state" --id tail-a --reason '方向调整'` 登记取消。登记本身不会结束进程。乱序返回按 ID 核对，父版本、输入变化或取消后的结果仅供诊断。压缩后用 `inspect --brief` 查在途 ID 和失效样例，完整证据见 `inspect.experiments.records`。
- 探索不占正式轮次。保留实现须按原授权边界复核差异，固定实际候选源码并重新正式验证。不要把短测样本带入正式测量或依赖已过期的观测。

`verify` 与成功收尾核对实验原件的路径、类型和 SHA。探索原件失效会告警，相关结论不可用，不影响独立验收。正式选择、收敛或交付也引用该文件时，按正式依赖复核。

### 暂停、恢复与收尾

查看 `inspect` 的 `terminal` 时，分开理解执行结果和目标。

- `status`、`reason_code`、`execution_complete` 说明执行与停止原因。`success` 可与 `target_met=false` 同时出现。
- `terminal.evidence` 中的 `functional`、`performance`（按 SoC）和 `delivery` 分别标识功能测试、性能测量与交付版本。主 Agent 结合变更和实际加载判断结果适用范围。`functional_acceptance=verified` 限于直接核验的交付功能。实施版的功能记录只说明该版结果。
- `performance_accepted` 表示交付性能是否通过验收。`target_met` 仅按可直接计算的最终集成实测给出。逐例差距为实测耗时减目标耗时，正值表示超出目标。参考比值使用冻结的逐例目标，明确的加速比和时延按生效设置折算。缺少对应指标或同表版本归属有冲突时保留未知。收敛、豁免和早期成绩都不能代替达标实测。`null` 或缺失表示未确认。正式证据失效时，旧成功记录退回历史。

例如，目标为 50 µs，调优时为 48 µs，最终同一用例集成实测为 52 µs。报告实际超出 2 µs，即使任务已完成，该例仍未达标。

1. 阻塞或等待用户时停止新派发，可清理在途实验。核实阻塞解除或收到用户答复后，运行 `workflow_state.py decision --state <路径> --decision '<恢复依据>'`，再按有效保存点继续。
2. 成功或声明收敛前处理全部在途 ID。用 `--message` 说明停止原因、交付判断和未决项。外部评测单列来源和结果。
3. `success` 和 `failed` 后允许查询、核验及相同回执的幂等重放。迟到实验只作诊断。用户明确授权重开时用 `decision --state <路径> --decision '<用户重开要求>' --reopen`。用户授权的性能标准变更仍沿用 `decision --performance-standard` 接口。查询、重绘或重复启动不解除终态。

### 正式候选与搜索交接

有就绪方案时，`roundN.analysis` 冻结一个实施契约；`roundN.impl.<scheme_id>` 只验收该方案。契约内的诊断与修复用 `progress --kind diagnosis` 和有实际产物的保存点记录，候选拟晋升时完成正式验收和选择；探索后暂不采用可记 screened 并保留基线。两者均登记本轮/累计摘要及 `roundN.complete`。改变方向、依赖或源码修改范围时，保留本轮证据和可信实现，下一轮重新冻结。正式计划注册后不能将慢样本改称探索后择优重采。

主 Agent 有新方向时用 `workflow_state.py mark --stage roundN.analysis --status complete` 的 `--artifact` 登记[候选清单](../../../ops-perf-acceptance-criteria/references/architecture-search.md#候选前沿与搜索执行frontier)，泛化轮次使用 `gen.roundN.analysis`。清单未变时无需重复登记。正式评估保留分析依据，就绪方案登记契约和 scope。零方案时按 `no_candidate` 记录结果，不生成虚构的实施契约或样本。

启用 `search_policy` 时，清单写入 `search_frontier` 事件。下轮和恢复时从 `inspect.search.pending_candidates` 和报告的“待尝试方向”读取尚未实施的方案。清单按方案 ID 跨轮合并，空清单不清除历史待办。实际尝试和采用情况仍由实施契约与 `selection.json` 决定。

登记和 `finish` 不检查清单内容、历史轮次是否都有清单或候选轴是否全部覆盖。已登记的文件和证据仍按 SHA 复核。需要进一步分析参数覆盖时可用只读 `search-frontier --no-go` 查看 `axis_coverage`。可用 `structural-direction` 记录有证据的结构方向。

**按需使用逐例账本。** `case-ledger` 可重算并显示各分区。`case-converge --case-id <id> --status converged --verdict <case-verdict.json>` 可登记当前参考版本的逐例判断，脚本核对版本和证据 SHA。用 `--status waived --reason <决策记录>` 登记用户豁免。`remaining-work [--out <path>]` 可生成后续提案。这些操作均为可选，主 Agent 按[编排契约](../../references/workflow-contract.md)决定是否继续。

`progress --evidence` 只记录路径；需要恢复时校验 SHA 的诊断原件，应通过 `mark --artifact` 或已有门禁消费的依赖链登记。不要修改旧路径内容或依靠一份自报索引替代实际依赖核验。

### 每轮结束刷新性能

新标准调优在 `selection.json` 记录实测候选和下一轮探索起点。只传候选相对原版的摘要。沿用先前探索起点时用 `--selected-candidate baseline`。预筛淘汰、实施失败或无候选时只交选择记录与原因，不传性能参数。

```bash
python3 "$WORKFLOW_SCRIPTS/workflow_state.py" mark \
  --state "$OUTPUT_DIR/workflow-state.json" \
  --stage "round${ROUND}.complete" --status complete \
  --artifact "$ROUND_DIR/selection.json" \
  --selected-candidate "$NEXT_IMPLEMENTATION" \
  --performance-summary "$CANDIDATE_VS_ORIGINAL"
```

正式采集用不带 `--brief` 的 `inspect.performance_standard` 获取当前[评价标准](../../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)，`inspect.search.anchor` 为探索起点，`inspect.best_performance` 给出逐例合格的最快全集或原版。调优子集不参与最佳全集比较。报告由保存点重绘，展示未入选的真实成绩和未正式测量的原因。

`final.performance` 和 `integration.performance.<soc>` 使用 `--performance-scope full`。泛化调优中，若本轮摘要按轮初参考计算，另用 `--cumulative-performance-summary` 提供同一实测集合相对原版的摘要，不能连乘逐轮加速比。

后续进度、恢复和终态重绘继续保留最近性能结果；摘要或源 CSV 丢失、SHA 变化、保存点失效时明确显示结果不可用，不把旧数据展示为当前可信性能。仅缺报告字段时从已有证据补齐即可。

## 泛化状态、恢复与报告

竞品 SHA 未变时可用已有 NPU 性能重新计算 ratio；NPU 身份、全集 SHA 或竞品 SHA 变化会失效对应 ratio 及其下游选择。恢复时从最后一个有效 `gen.roundN.complete` 或 `gen.outerM.exit` 继续，内外层计数不得因重启清零。`optimized-involved-cases.csv` 可从已完成轮次的选择 artifact 重建，不依赖进程内存。

持续报告除上述通用字段外，还必须显示模式、竞品来源与 SHA、目标用例数、ratio 门限、逐 case ratio artifact、当前内/外层次数、涉及优化用例数和最终达标状态。每个 `gen.roundN.complete` 和 `gen.outerM.exit` 都按“每轮结束刷新性能”刷新当前逐 case 性能及本轮/累计总体指标，分别注明调优子集与全集范围；ratio 结论仍按 `ops-perf-acceptance-criteria` 的 `references/ratio.md`保留独立证据。

## 测量修复与判断

按[性能判定](../../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)低成本复核影响选择的疑点，记录全部实测与判断依据。

已关闭的失败轮次保留结论，诊断和补证由下一轮 analysis 消费。
