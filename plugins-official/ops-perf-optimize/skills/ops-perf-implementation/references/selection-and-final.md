# 候选选择与交付

独立实验通过 `workflow_state.py experiment` 留存观测，不消耗正式轮次。主 Agent 在 `selection.json` 中记录正式评估的实际结果。预筛淘汰的版本注明源码、试测和原因，保留当前基线，无需正式测量。启用 `search_policy` 时，预筛淘汰记 `search.outcome=screened`，正式测量有效但未采用仍记 `measured`，无就绪方案记 `no_candidate`。

涉及流水重叠或等待原因的判断，可对照[流水证据与覆盖范围](../../ops-profiling-report/references/pipeline.md)。

## 拟保留候选

用原 golden 和阈值完成冻结 `functional_acceptance`，按[共享精度规则](../../ops-perf-acceptance-criteria/references/precision-policy.md)记录 strict/conditional 结论。准备 `scheme-conformance.json`，包含 scheme、required features 的实现状态、源码位置及实际验证结果引用。引擎迁移结合源码、编译产物和适用的运行证据核对实际执行引擎、操作数分解/缩放、累加及 Cast 边界；不能以接口名或局部精度结果代替完整路径验证。按分析中的风险补充小系数、大值、抵消及尾块诊断，原冻结集合和比较器保持不变；不得静默删去补偿项或换精度路径使 exact/forbidden 契约失真。

用本轮契约、冻结范围和实际提交运行符合性检查。文件及目录使用绝对路径。

```bash
python3 "$WORKFLOW_SCRIPTS/validate_implementation_conformance.py" \
  --manifest "$RUN_MANIFEST" --contract "$CONTRACT" --result "$RESULT" \
  --isolation-scope "$ISOLATION_SCOPE" --git-repo "$GIT_REPO" \
  --baseline-rev "$BASELINE_COMMIT" --candidate-rev "$CANDIDATE_COMMIT" \
  --candidate-root "$CODE_DIR" --out "$GATE"
```

`GATE` 为 `scheme-conformance-gate.json`，包含符合性、源码隔离与候选安全结果。恢复时可用相同输入和 `--verify-existing` 核验已有 gate。

## 正式采集与选版

主 Agent 按[采集协议](../../ops-perf-acceptance-criteria/references/performance-collection.md)执行正式测量和分析。源码、构建、实际加载、用例、环境和协议一致时可复用有效结果。新标准调优按[效果策略](../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)对比候选与原版，复核超限和波动。正确但暂时无净收益或有单例超限的实现可继续探索。只用通过验收且有可信净收益的版本替换最佳合格版本。没有更好的版本时可保留原版。

在 `selection.json` 中记录候选、探索起点、保留版本和选择依据。启用 `search_policy` 时按[搜索决策](../../ops-perf-acceptance-criteria/references/architecture-search.md)填写 `search`，区分机制、实现、精度和采集问题。达不到预期收益时记 `prediction_missed`，不据此淘汰候选。

复盘时按契约 feature 和源码位置说明哪些 case 命中修改、哪些沿用原路径。对照轮初、候选和保留版本的 effect，引用已有耗时、差值、加速比和统计口径。分开记录本轮收益和相对原版的累计收益，保留落选版本的局部收益与退化，供后续分析和知识回流复用。未做消融的耦合方法只记录组合收益。

## 搜索观测与归因

仅登记候选清单时无需额外统计。使用生成器并需要归因时，可将本轮方案的 effect summary 关联到结构化 frontier。

`search-evidence.json` 使用已有 SHA 收据，`candidates` 只列本轮实际评估的契约方案，不为未实施节点补造结果：

```json
{
  "schema_version": 1,
  "manifest": {"path": "/abs/run/manifest.json", "sha256": "<sha256>"},
  "cases": {"path": "/abs/frozen-tuning.csv", "sha256": "<sha256>"},
  "candidates": [
    {"scheme_id": "<本轮契约的 scheme_id>",
     "effect_summary": {"path": "/abs/effect-summary.json", "sha256": "<sha256>"}}
  ]
}
```

使用 holdout 时，用相同结构引用独立冻结的集合及真实汇总。采集和统计继续按 [性能证据](../../ops-perf-acceptance-criteria/references/profile-evidence.md) 执行。

用 `search_round.py --frontier` 直接引用本轮已登记的前沿和契约。

```bash
python3 "$WORKFLOW_SCRIPTS/search_round.py" \
  --state /abs/run/workflow-state.json \
  --frontier /abs/analysis/round1/candidate-frontier-s1.json \
  --contract /abs/analysis/round1/implementation-contract-s1.json \
  --evidence-index /abs/implementation/round1/search-evidence.json \
  --attribution \
  --out-dir /abs/implementation/round1/search
```

有 holdout 汇总时追加 `--holdout-evidence-index`。此模式校验 frontier 与契约的对应关系，仅接受本轮契约方案的结果，输出 `measurements.json` 和 `observation.json`；保留原 frontier，不重新展开候选或调用预筛模型。工具复用收据验证和效果重算，不采集性能、不修改源码，也不替代正式门禁；`ready_for_confirmation` 仅为建议。

`--attribution` 使用前沿中的 `base_factors`、当前效果分类以及 `--state` 中同父实现、同冻结用例的有效历史，输出 `attribution.json`。它提示实现收益未兑现、统计未决或组合负交互，供复盘参考。旧前沿缺少 `base_factors` 时省略该可选参数。归因沿用冻结效果策略，不另设噪声阈值或补造 CI。一次退化不足以判定 `mechanism.status=refuted`。

将本轮契约方案的观测附加到已有 `selection.json`，显式传入该 `scheme_id`：

```bash
python3 "$WORKFLOW_SCRIPTS/search_selection.py" \
  --selection /abs/implementation/round1/selection.json \
  --observations /abs/implementation/round1/search/observation.json \
  --scheme-id s1 \
  --conformance-gate /abs/implementation/round1/scheme-conformance-gate.json \
  --effect-summary /abs/effect-summary.json
```

适配器只写 `selection.json.search`，保留既有选择结果；已有 search 字段时先核对再显式使用 `--replace`。机制结论、证据与重试条件按 [搜索决策](../../ops-perf-acceptance-criteria/references/architecture-search.md) 补齐，对应参数为 `--mechanism-status`、`--mechanism-evidence`、`--evidence` 和 `--retry-condition`。将观测、索引及依赖证据随本轮保存点登记。

编译、精度或证据失败且没有有效 effect summary 时，按共享契约直接记录对应失败 outcome、诊断证据和重试条件，保留基线；不调用实测结果适配器，也不为补齐观测而伪造性能数据。

## 最终交付

`generalization` 按共享 [ratio 规则](../../ops-perf-acceptance-criteria/references/ratio.md)先判断 geomean ratio ≥ 1 且 min ratio ≥ 0.6，再比较整体和最差 ratio、有效性能与实现复杂度。内层最多 3 轮，达标、无不达标 case 或内层到上限时验证外层全集。外层最多 2 次，尚未达标且有剩余次数时根据新结果重新选例。最终据实标记 ACHIEVED 或 NOT_FULLY_ACHIEVED。

退出循环时，主 Agent 对最终保留的 commit 完成功能与性能全集验收，包括无需修改或保留基线的情形。只复用同身份、同集合、同环境和协议的完整结果。按[功能验收记录](../../ops-perf-acceptance-criteria/references/precision-policy.md#功能验收记录)保留全集结果，登记 final 标签 `perf-opt/<run-id>/final` 和 `final.performance` 的全集 effect 摘要。功能清单和性能保存点已覆盖的内容无须另写 `final-functional-regression.md` 或 `final-performance-comparison.md`。DSL 同时保存 `stage=implementation` 的 `dsl-compile-evidence.json`，标准模式用 `collection=performance_full`，泛化模式用 `collection=generalization_full`。全集验收完成后再登记 `phase.implementation`。
