# 状态与报告

`workflow-state.json` 使用事件化 schema：

- `stages.<name>`：`status`、`started_at`、`completed_at`、`elapsed_seconds`、artifacts、context；性能保存点另有 `performance`，记录实测候选、选择结果、统计范围及 effect 摘要路径，不复制逐 case 数据；
- `events[]`：阶段变化、进度、诊断、人工决策与标准调整；
- `precision`：原始基线失败、候选新增/恶化失败、当前假设、已排除假设、下一步；
- `operator`：是否等待人工、问题和安全恢复点；
- `case_convergence`：逐 case 收敛账本。脚本在每个性能保存点完成时按 `performance-targets.json` × 累计实测 × 已登记 verdict/豁免自动重算；逐 case 保存 `status`（`pending`/`headroom_open`/`optimized`/`converged`/`waived`）、`target_us`、`best_us`、`gap_us`、证据保存点与 verdict 身份。参考实现晋升后旧 verdict 标记 `stale_verdict` 并降级。

`$WORKFLOW_SCRIPTS/workflow_state.py` 的每次写入都加锁、原子替换状态并重绘同目录 `性能调优报告.md`。长任务至少在开始、每个可验证假设完成、候选状态变化和阶段结束时调用 `progress`；不要用固定频率刷无意义心跳。主 Agent 派发每个阶段时必须先 `mark --status in_progress`，产物就绪后再标 `complete`；未标 `in_progress` 的阶段无法记录 `started_at`/`elapsed_seconds`，报告中如实显示 `-`，禁止事后伪造 0 耗时。

保存点的 artifact 必须已存在；状态记录其 SHA。恢复前 `verify` 复核 manifest 和 completed artifact，失效的保存点转为 `invalid`。只有真实完成的产物可以标 `complete`。

### 保存点与报告刷新

主 Agent 使用 `workflow_state.py mark` 命令串行登记阶段状态、证据与性能摘要，形成保存点；状态提交时同步重绘报告，不另设刷新命令或报告状态。

- 派发前 `mark --status in_progress --next-action <本阶段动作>`：刷新当前阶段与下一动作，继续展示最近已验收结论和性能，注明性能所属保存点。
- 验收后 `mark --status complete --message <验收结论> --next-action <后续动作>`：刷新结论和恢复点；轮次完成同时登记下述性能摘要。未指定下一动作时显示阶段对应提示，不沿用上一阶段动作。
- `progress` 记录执行进展，不替代验收结论或性能保存点。下一轮派发前先完成上一轮终选登记；未达交付要求的候选保留实测记录。

当前性能按完成时间选取，同一时间戳按完成事件顺序确定；重新加载、派发和重绘不改变选择。失效保存点明确标记待复核，不退回历史结果冒充当前验收。

读取当前上下文使用 `$WORKFLOW_SCRIPTS/workflow_state.py inspect --state <path> --stage <key> [--stage <前置阶段键>] [--recent 3]`。它只读并校验 manifest SHA，输出配置、集合路径/SHA/数量、阶段状态和选定阶段最近事件，不展开全量选择记录与历史；详细 case、诊断和证据仍按路径读取。该视图不替代 `verify` 或阶段门禁。写操作已重绘报告，无需紧接着再 `render` 或整份读回状态。

### 四阶段保存点

新 manifest 记录 `configuration.workflow_layout=four-stage-v1`。沿用原来的细粒度阶段键，并在四个阶段出口登记 `phase.baseline`、`phase.analysis`、`phase.implementation`、`phase.integration`。使用现有 `mark --status in_progress|complete --artifact ...`：主 Agent 派发前登记开始，代理返回后复核并登记完成，不让多个代理并发改 manifest。轮内 analysis/implementation 循环继续使用原 round/gen 键；`phase.analysis` 记录初次诊断交接，阶段恢复期间通过细粒度键追踪当前分析，不删除历史完成记录。最终 `phase.implementation` 在全集验收完成后登记。

- baseline artifacts：`preflight-report.json`、`环境检查报告.md`、`performance-targets.json`、`性能目标.md`。脚本重算目标并冻结全部来源 SHA，报告 warn 可保留但 fail 不得通过。
- baseline artifacts：`workspace-manifest.json`、`source-compatibility.md`、`functional-acceptance.md` 及工作区/基线 commit 身份与构建/TTK 原始证据，与定稿产物、环境/集合/目标产物同在 `phase.baseline` 登记。
- analysis artifacts：`analysis.md`、实施契约和每方案冻结 scope；无需优化时也记录逐 case 达标/无方案证据。
- implementation artifacts：`final-functional-regression.md`、`final-performance-comparison.md`、归档、全部候选及逐轮 gate/selection/effect 证据。
- integration artifacts：`VERIFY_REPORT.md`、每 SoC `postprocess-performance-<soc>.json`、源码/构建/路由/精度门禁。状态脚本重算两类全集的性能 gate，拒绝缺失目标 SoC、回退和过期 CSV。
- manifest 指定 `code_review_skill` 时，integration 登记 `$OUTPUT_DIR/integration/code-review.md`，随阶段产物核对哈希。

首次交接按四阶段顺序。

### 单方案诊断与搜索交接

有就绪方案时，`roundN.analysis` 冻结一个实施契约；`roundN.impl.<scheme_id>` 只验收该方案。契约内的诊断与修复用 `progress --kind diagnosis` 和有实际产物的保存点记录，候选拟晋升时完成正式验收和选择；探索后暂不采用可记 screened 并保留基线。两者均登记本轮/累计摘要及 `roundN.complete`。改变方向、依赖或源码修改范围时，保留本轮证据和可信实现，下一轮重新冻结。正式计划注册后不能将慢样本改称探索后择优重采。

主 Agent 每轮用原 `workflow_state.py mark --stage roundN.analysis --status complete` 的 `--artifact` 登记[候选清单](../../../ops-perf-acceptance-criteria/references/architecture-search.md#候选前沿与搜索执行frontier)，泛化轮次使用 `gen.roundN.analysis`。有方案时提交 `candidate-frontier-<scheme_id>.json`、分析报告、实施契约和 scope。零方案时提交 `candidate-frontier-audit.json` 和分析报告，按 `no_candidate` 记录结果，不生成虚构的实施契约或样本。

启用 `search_policy` 时，清单写入 `search_frontier` 事件。下轮和恢复时从 `inspect.search.pending_candidates` 和报告的“待尝试方向”读取尚未实施的方案。清单按方案 ID 跨轮合并，空清单不清除历史待办。实际尝试和采用情况仍由实施契约与 `selection.json` 决定。

登记和 `finish` 不检查清单内容、历史轮次是否都有清单或候选轴是否全部覆盖。已登记的文件和证据仍按 SHA 复核。需要进一步分析参数覆盖时可用只读 `search-frontier --no-go` 查看 `axis_coverage`。有独立证据的结构方向仍按 `structural-direction` 登记，无需把每个候选参数值转成结构方向。

**逐 case 账本命令**：收敛类终态与 per_case 口径 `completed` 的门禁语义以 [workflow-contract.md](../../references/workflow-contract.md) 第 4 节为准。`case-ledger` 强制重算账本并显示分区；`case-converge --case-id <id> --status converged --verdict <case-verdict.json>` 登记逐 case 收敛证据（`reference_identity` 须等于当前参考实现，证据 SHA 逐项核验），`--status waived --reason <决策记录>` 登记用户豁免；`remaining-work [--out <path>]` 生成聚焦剩余 case 的续跑提案（继承冻结输入/基线/已验证机制，不继承失败先验与停滞计数）。报告的"优化目标"行标注验收口径。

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

`inspect.performance_standard` 为当前[评价标准](../../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)，`inspect.search.anchor` 为探索起点，`inspect.best_performance` 给出逐例合格的最快全集或原版。调优子集不参与最佳全集比较。报告由保存点重绘，展示未入选的真实成绩和未正式测量的原因。

`final.performance` 和 `integration.performance.<soc>` 使用 `--performance-scope full`。泛化调优中，若本轮摘要按轮初参考计算，另用 `--cumulative-performance-summary` 提供同一实测集合相对原版的摘要，不能连乘逐轮加速比。

后续进度、恢复和终态重绘继续保留最近性能结果；摘要或源 CSV 丢失、SHA 变化、保存点失效时明确显示结果不可用，不把旧数据展示为当前可信性能。仅缺报告字段时从已有证据补齐即可。

## 泛化状态、恢复与报告

竞品 SHA 未变时可用已有 NPU 性能重新计算 ratio；NPU 身份、全集 SHA 或竞品 SHA 变化会失效对应 ratio 及其下游选择。恢复时从最后一个有效 `gen.roundN.complete` 或 `gen.outerM.exit` 继续，内外层计数不得因重启清零。`optimized-involved-cases.csv` 可从已完成轮次的选择 artifact 重建，不依赖进程内存。

持续报告除上述通用字段外，还必须显示模式、竞品来源与 SHA、目标用例数、ratio 门限、逐 case ratio artifact、当前内/外层次数、涉及优化用例数和最终达标状态。每个 `gen.roundN.complete` 和 `gen.outerM.exit` 都按“每轮结束刷新性能”刷新当前逐 case 性能及本轮/累计总体指标，分别注明调优子集与全集范围；ratio 结论仍按 `ops-perf-acceptance-criteria` 的 `references/ratio.md`保留独立证据。

## 测量修复与判断

按[性能判定](../../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)低成本复核影响选择的疑点，记录全部实测与判断依据。

已关闭的失败轮次保留结论，诊断和补证由下一轮 analysis 消费。
