# 单方案搜索决策

主 Agent 在同一上下文中诊断、实施、实测、选版和复盘。并行探索不受轮次限制。每轮至多正式采信一个决策，耦合的架构改动作为整体评估。沿 `search.anchor` 探索，仅 `accepted_decisions` 可作正式依赖，`best_performance` 保存最佳合格全集版本。`$WORKFLOW_SCRIPTS/search_policy.py` 检查证据并推导下一动作。

## 输入与状态

新请求冻结 `search_policy={"id":"architecture_search_v1","version":1}`。request、manifest、state 的策略必须一致；缺字段的输入保持原协议，未知版本或显式 null 拒绝。每轮最多冻结一份实施契约；没有就绪方案时仍提交分析、保留基线和后续诊断依据。

契约是决策真源，`selection.json` 是评估真源；搜索事件写入现有 `workflow-state.json.events`。状态脚本持锁、原子提交并重绘报告，搜索模块不另写状态文件。`inspect.search` 从事件推导当前参考、连续无新最优次数、机制结论和重新尝试条件。重复提交同一保存点不重复计数，改变已登记内容须使用新身份，不能覆盖证据。

方案搜索、比较与架构重规划时，按[理论建模与优化方法](../../ops-perf-analysis/references/analysis-execution.md#理论建模与优化方法)评估建模价值；模型仅作辅助证据，不以预测收益作为实施门槛，候选实测、参考晋升和停止规则不变。

## 实施契约的 search 字段

在现有 schema 3 `implementation-contract-<scheme_id>.json` 中添加 `search` 字段。以下示例为字段模板，机制、证据路径、验证结论和重试条件均须根据当前算子与本轮证据填写：

### git 模式（两个后端统一使用）

```json
{
  "search": {
    "kind": "architecture",
    "mechanism": "<本轮待验证的机制标识>",
    "parent": {"commit": "<基线 commit 全 SHA>", "tree": "<基线树哈希>"},
    "workload": {"path": "/abs/frozen-tuning-cases.csv", "sha256": "<file sha256>"},
    "baseline_performance": {"path": "/abs/baseline/performance.csv", "sha256": "<file sha256>"},
    "depends_on": [],
    "trigger": [{"path": "/abs/diagnostic-evidence.json", "sha256": "<file sha256>"}],
    "mechanism_check": "<由本轮诊断确定、可在实施后检验的机制条件>"
  }
}
```

### 关键约束（两种模式通用）

- `scheme_id` 是全 run 唯一的决策 ID，使用字母、数字、下划线或连字符。全部 required features 作为一个原子单元。一个方案可覆盖多个真实输入分支，但不能藏入多种待比较的互斥实现。
- `kind=architecture|local` 区分结构性决策与既定结构上的局部优化。在契约及引用的诊断材料或 `analysis.md` 中记录动作、目的、成本、收益假设及后续方向。未就绪方向不生成实施契约。
- `parent` 的 `{"commit","tree"}` 与 conformance gate 的 `evidence_identity.baseline` 逐键相等。首次使用基线评估定稿的真实基线，之后可选择原版或已有可追溯的已测实现。另须核验构建和实际加载身份。
- `workload` 引用本轮冻结用例 CSV。`standard` 使用 `baseline/performance-tuning-cases.csv`。`generalization` 使用[从冻结全集选出的本轮子集](../../ops-perf-analysis/references/generalization-selection.md)，搜索不重选用例。无不达标 case 且跳过内层优化时，允许用冻结全集映射证据，不构造虚假子集。
- `case_ids` 从 `workload` CSV 同序读取，禁止改用 TTK 输出或自建集合。`baseline_performance` 同序引用原版计时。新标准调优若本轮做配对校准，可省略此字段，改由实测摘要绑定原版样本。
- `depends_on` 只引用已接受且未被重新打开的决策。架构与局部优化形成可追溯依赖；自依赖、未知依赖、尚未接受或已重开的依赖不能放行。
- `trigger` 必须是实际读取的测量或诊断证据列表 `[{"path": ..., "sha256": ...}]`，不能是单个对象。`mechanism_check` 写可检验的机制条件，实施后用流水、生成代码或隔离 probe 检查；单个速度数值不能证明架构或机制成立。

主 Agent 在 `roundN.analysis`（泛化为 `gen.roundN.analysis`）登记契约，首次诊断登记 `phase.analysis` 时可复用同一份材料。在本轮契约和冻结 scope 内可自主补证、调整实现和复测。完成本轮登记后再进入下一轮。

## 评估与参考晋升

在该轮已有的 `selection.json` 中加入：

```json
{
  "search": {
    "scheme_id": "<本轮实施契约的 scheme_id>",
    "outcome": "measured",
    "conformance_gate": {"path": "/abs/scheme-conformance-gate.json", "sha256": "<file sha256>"},
    "effect_summary": {"path": "/abs/candidate/effect-summary.json", "sha256": "<file sha256>"},
    "evidence": [{"path": "/abs/functional-and-sequence-acceptance.md", "sha256": "<file sha256>"}],
    "mechanism": {
      "status": "verified",
      "evidence": [{"path": "/abs/mechanism-probe.json", "sha256": "<file sha256>"}]
    },
    "retry_condition": "<重试所需的条件变化或补充证据；不适用时说明原因>"
  }
}
```

`outcome` 为 `screened`、`measured`、`implementation_failed`、`precision_failed`、`evidence_invalid` 或 `no_candidate`。没有实施契约时使用 `no_candidate`，`scheme_id=null`。screened 的探索记录及 measured 的晋升条件见 [终选参考](../../ops-perf-implementation/references/selection-and-final.md)。

`mechanism.status=verified|refuted|unknown`。verified/refuted 须引用非空机制证据；unknown 不得被解释为机制无效。`retry_condition` 记录改变哪些条件或补什么证据后才值得重试；无适用重试时说明原因。

`roundN.complete` 自动核验正式 measured 结果的契约归属、已接受的 `roundN.impl.<scheme_id>`、重算的 conformance gate、候选源码、当前性能标准、计时与复核依赖及 case 覆盖。已接受的实施保存点须引用 gate 及真实构建/加载、功能、序列材料。

- 新标准调优可从原版或已有可验证的实测版本恢复探索。`search.parent` 指探索起点，`search.baseline_performance` 指原版计时。正式测量提交候选对原版的一份 `effect_summary`，即使未采用也展示该成绩。预筛淘汰记录 `screened`，无需生成自比较。
- **一次候选失败只说明当前实现有局限。** 严格模式下个别用例真实变慢，仍可根据其他用例的收益和瓶颈，考虑同方向的分块、流水或分派变体。精度失败时，自行判断能否在该方向上达到原精度要求，再决定是否继续。探索起点和最佳合格版本分开记录。

预筛暂定参考可用 `screened`、`provisional:true` 和逐例双方 `screening_evidence`。正式评估用 `measured`。

## 候选前沿与搜索执行（frontier）

有新增或修订方向时主 Agent 在 `analysis/roundN/` 写一份 `candidate-frontier-<scheme_id>.json`，随分析保存点登记。记录选了什么、还有哪些方向未尝试、暂缓原因和重试条件。只列有依据的方案，不设最低数量。没有就绪方案时写 `candidate-frontier-audit.json`，保留待尝试方向，没有新条目则沿用已有记录。

例如，本轮先试分核，预取留给后续轮次。

```json
{
  "nodes": [
    {"scheme_id": "split-n", "mechanism": "按输出列分核", "status": "selected"},
    {"scheme_id": "prefetch", "mechanism": "提前搬运下一块权重", "status": "candidate", "reason": "先测分核后还剩多少搬运等待"}
  ]
}
```

下一轮用 `inspect.search.pending_candidates` 和上轮选择结果复核待试方向，结合当前实现、目标用例和新证据决定继续尝试、暂缓还是排除。沿用未尝试方案的 `scheme_id`，有变化时在本轮清单更新，保留历史文件。已进入实施契约的方案按实际结果追踪。暂缓用 `deferred`，排除用 `no_go` 并在分析记录说明依据。清单用于跟踪未尝试的方向，脚本不以清单是否齐全、剩余条数或覆盖率裁定收敛。

### 可选的生成、排序与归因工具

工具生成的 frontier 可直接作为本轮清单。生成器给方案 ID 加轮次前缀。父版本、负载、平台、机制和参数相同的待试项跨轮合并，范围变化时分别保留。只有显式调用生成、预筛、排序或观测工具时才需要对应的结构化输入。生成器按 `n/p_pass/epsilon` 展开候选，记录父版本、`prefilter`、`trigger`、收益区间、成本和风险。用契约调用工具时，保持选中节点及其参数与契约一致。每轮最多实施一个方案，实施范围和验收依据仍由冻结契约决定。

生成器另保存可选 `base_factors`，供单轴/组合归因解释参数变化。历史先验与代理排序只消费已验证的工作流记录；归因报告只是后续诊断建议，不替代 `mechanism.status` 的证据要求，不写 no-go、不晋升参考。操作见[候选清单与搜索](../../ops-perf-analysis/references/analysis-execution.md#候选清单与搜索)和[搜索观测与归因](../../ops-perf-implementation/references/selection-and-final.md#搜索观测与归因)。

生成器的可选 `candidate_space` 收据绑定剪枝前轴定义，供原 `search-frontier` 命令统计真实实测覆盖；缺失时保持 unknown。L1 实际剪枝（`budget_skipped>0`）须附 `ranking_validation` 收据，其 SHA 与原 L1 证据一并核验；主 Agent 核对校准报告、模型适用范围及覆盖结果，决定方向取舍。

`workflow_state.py search-frontier` 从现有事件读取有效历史，调用统一策略排序、按探索策略和剪枝结果选案，不写状态。加 `--no-go` 可单独查看候选轴的已测和未测取值。输出只供分析，不能证明全部组合均已尝试。

探索与确认复用 [统一采集协议](performance-collection.md) 和 [性能证据](profile-evidence.md)。搜索适配已有 effect summary，`score_distribution.unit=case_ratio` 表示逐 case 候选耗时除以原始耗时，`statistic` 记录 median、mean 或 min，其摘要引用须与 `selection.json.search.effect_summary` 一致，Pareto 层级用于排序。holdout 在 analysis 阶段冻结且与调优集分离，回退/补证结论沿用冻结性能策略。`ready_for_confirmation` 只是建议，正式晋升条件见上文。

## 下一动作与架构重规划

计数单位是一次已完成、可比较的候选评估。相同父实现、负载、backend 和目标 SoC 下连续三次未刷新最优，返回 `next_action=replan`。仅正式采用且改善后清零，单独切换探索起点不清零；泛化子集或参考身份改变后重新计数。一次记录或报告重绘不等于一次尝试。

编译/精度失败返回 `repair_candidate`，无效采集返回 `repair_evidence`，都不增加停滞次数。已关闭失败轮次的诊断及补证留待下一轮复盘。无就绪决策、验收僵局或架构限制可提前要求重规划，不必等三次。

主 Agent 根据当前参考的实测、目标差额、关键未知和可调整的拓扑复盘架构。按需引用实际诊断证据登记重规划。

```bash
python3 "$WORKFLOW_SCRIPTS/workflow_state.py" search-replan \
  --state "$WORKFLOW_STATE" --reason "<本轮触发原因>" \
  --reopen "<最早受影响的已接受决策 ID>" \
  --evidence "/abs/analysis/<round>/architecture-review.md" \
  --message "<本轮证据支持的诊断结论与需重新评估的决策范围>"
```

`--reason` 为 `plateau|graph_exhausted|gate_impasse|architecture_limit`，按本轮实际触发条件选择。`--message` 概括所引证据支持的诊断与重评范围；证据尚不足以定位瓶颈时记录已知现象与待验证问题。

`--reopen` 指向最早受影响的决策，可重复；脚本沿依赖标记其后继需重评，保留历史证据与当前可信实现。只是重新审视方向、尚无需要重开的已接受决策时可省略。先关闭当前轮次并保留其结果，再登记重规划；新方案在下一轮使用新的方案标识（`scheme_id`）并重新冻结源码修改范围，不能在一轮内换方案。重规划不代替源码范围审批、结构方向台账或同步/精度验收。

`next_action` 是建议。主 Agent 在用户约定的轮数、目标和泛化上限内决定是否调整方向或收尾。停滞不能证明物理上限，重规划不追加预算。

## 失败记忆与机制知识

重试时考虑之前失败的原因和条件变化，可用 `search.retry={decision_id,reason,evidence:[ref]}` 说明。实现缺陷、额外成本、机制证伪与采集无效分别记录；一次失败不永久封禁整类优化。

**失败记忆按 case 桶隔离**：frontier 节点、实施契约 `search` 块和 selection 观察可携带可选 `case_bucket`（shape 档位等稳定分桶键）。带桶观察只在同桶节点上计数（`attempts`/`prior` 等）；无桶观察保持原全集语义，作用于全部节点。对某档位失败的机制不得据此封锁其他档位或未分桶方向的重新尝试——跨桶重试不必推翻原失败记录，可在 `retry.reason` 说明目标桶与原记录的负载差异。

下一轮可从 `inspect.search.observations` 查结论，按需沿历史契约或选择记录核对原件。性能变快本身不能证明机制归因。
