# 诊断分析执行参考

正式决策前核对输入与测量身份，结合计算语义和逐 case 瓶颈推导计算映射与精度路径，核验方案依赖的路由、模板和 API。新证据改变判断时可随时回查。资料按问题选用，平台、API、同步与特殊路线检查按实际源码和候选机制触发。

## 本轮依据

初步分析可用已有信息。正式评估沿用冻结 manifest 和已登记产物，缺项或身份不符时先补证。`inspect --brief` 只列部分未决项，需完整清单时用 `workflow_state.py inspect`。

- `CODE_DIR`、`TARGET_SOCS`、目标 SDK 和本地参考路径。工作区清单的 `source_compatibility` 或 `source-compatibility.md` 给出公开契约、支持 SoC 和代际隔离方式，`workspace-manifest.json` 绑定基线 commit、worktree、构建入口、harness 及脏改动处置。
- `standard` 使用 `performance-tuning-cases.csv`。`generalization` 结合 `competitor-performance.csv`、当前 `ratio-analysis.json` 和[泛化选例](generalization-selection.md)生成本轮 `analysis/roundN/generalization-tuning-cases.csv`。
- 逐 case 按 `performance-targets.json` 核对目标时延、实测差距和达标状态，达到轮数上限也沿用原目标。结合 `inspect.case_convergence` 中尚未解决的 case、前轮分析记录、`selection.json` 和重试条件复盘，账本缺失不能据此认定收敛。
- 按[统一采集协议](../../ops-perf-acceptance-criteria/references/performance-collection.md)核验当前基线性能 CSV、`collection.json` 或诊断收据、`profile-report.json` 与专项报告。用注册 case/variant 身份和选中的 summary 收据核对覆盖。工具内部 replay 不算独立采集，采样 Group 不代表物理核全覆盖。MC²/多 rank 缺适配器时 pending，不套用 application 协议。

若验证假设会改变选案，可在专用副本上用冻结集合中的代表 case 编译、短测，冻结基线不变。缩小负载时保留关键特征，未证实可比性时只作定性诊断。正式比较使用原冻结用例。

## 分析标准

核对冻结用例的计算模式、dtype/shape/attrs、关键指标与 `total_us`。每个冻结 case 必须恰好出现一次，直接引用已覆盖的用例表和实测数据，按瓶颈分组解释。按需用[效率与理论上限](#效率与理论上限)量化，按问题选用[知识检索](#知识检索)和[理论建模与优化方法](#理论建模与优化方法)。

聚合指标或 Duration 不足以归因时，按 `ops-profiling-report` 复用同身份有效流水图或补采，定位依赖、重叠、气泡和同步等待。缺图时记录缺口，可用已登记的隔离实测补证。各段耗时差只说明边际影响，不能相加。流水图用于诊断，验收仍用稳态计时。

流水图仍不能解释 VF 未融合、寄存器压力偏高或指令与源码不符时，经用户确认后启用[编译器诊断工具](../../ops-profiling-report/tools/tool-compiler-report/TOOL.md)。在任务 context 的 `user_requested_tools` 写入 `compiler-report`。报告与设备对象只支持静态结论，运行影响仍以实测为准。

从源码恢复各子图的数学表达式、索引/广播/归约轴、数据复用及显式 Cast 边界。算子名不能锁定单一族，当前 API 和执行引擎也不能限定候选映射。纯 Vector 与 CV 融合均先评估[计算映射与精度路径](#计算映射与精度路径)，识别可改写的矩阵计算，再选 VF/SIMT 等实现。

### 知识检索

- **入口。** 先读已安装 `knowledge-query` 的 SKILL 和 `references/cli.md`。已确定 `KB_ROOT` 时用该绝对路径作为 `--knowledge-root`。使用同版本完整安装的 Query 脚本，首次查询运行 `discover --json`，知识根与索引指纹未变时复用。各维度计数不证明平台、语言和 Profile 的组合覆盖。
- **平台和语言。** 按 Query 规则将 `TARGET_SOCS` 映射为 Registry ID（如 Ascend950 对应 `950`），不能直接传 SocVersion 或架构宏。多平台分别查，重复 `--platform` 表示 AND。算子用 `--domain ops`，AscendC 用 `--technology ascendc`，DSL 用 `--technology cannbotdsl`。这些条件按知识卡物理归属过滤，缺乏依据时不叠加 task/tag 或推断 Scope。
- **查询。** 围绕实体和关键约束用 `search` 检索，现象或机制用 `--match text`，准确 API 名或错误码用 `--match literal`。`--type` 用路径 Profile ID，查优化方法用 `optimizations`，查回流经验及精度、编译等排障案例用 `runbooks`。勿传 Frontmatter 类型名或子目录。
- **适用性。** 默认查 stable。回流经验未覆盖或交付记录指向 draft 时，保留平台、语言和问题条件，另查 `--status draft` 并注明待验证。默认平台过滤不召回 `platforms: []`，不得为找卡去掉平台或修改卡片状态，平台补录留给回流维护。结果达到 k 时按需细化问题或扩大 k，跨语言可用 `--alt-query`。零命中不能证明能力不存在。
- **证据。** 按 `local_path` 阅读完整正文，核对平台、状态、版本、适用及失效条件，按需沿知识链接或固定来源补证。在 `knowledge-decision.json` 只记录实际采用的 Concept path、`card_sha256`、用途和 Query receipt。历史卡的采样次数、阈值和工程路径不覆盖冻结协议。
- **版本。** 首次采用时用 `search_kb_space.py` 核对 Query 收据、索引及正文 SHA，按内容固定到 run 下的 `knowledge-evidence/`。触发证据引用 snapshot，保留 Concept path 和原始 Query 来源，防止回流更新影响历史版本。
- **异常。** 仅退出码 0 且结果为空才是零命中。参数错误或索引缺失、损坏、stale 等退出码 2 须记录缺口并停止该检索。不可用记 `kb_unavailable` 并继续调优。对知识库保持只读，不复制检索器、重建索引或扫描文件绕过 Query。回流后的索引更新与召回验证由后处理负责。

### 理论建模与优化方法

粗粒度 roofline 难以解释差距，或需要比较融合、驻留、tiling、分核收益时，按[参考输入](../SKILL.md#agent-的参考输入)选工具，尝试最小可用模型或复用已有结果。在同一完整 case 和目标硬件上比较关键路径与新增成本，核对来源、适用范围和已有实测偏差。未知成本不能按零排名，未经核对的预测仅作探索性假设，单点拟合不能证明新结构预测准确。

已有实测可区分方案，或模型无法可靠区分时，可直接结合源码、profiling 和按原协议取得的实测继续，不为校准反复采集。模型运行或预测精度均非实施前提，不能凭单一预测淘汰合法方向。模型下界不得改写目标或填补实测缺口，BELOW_FLOOR 先核对口径。

参考 `ascendc-perf-optimize` 的 4 步流程，按问题选择适用步骤。

- Step 1 Tiling 理论建模适用于评估分块效率。可用理想 tiling data 作为修正对照，结合 `compute_efficiency` 给出理论最优耗时 `max(字节/带宽, FLOP/算力)` 和可达 headroom。
- Step 2 仅适用于 AscendC 的 MC²/通信类算子。按 `ascendc-mc2-best-practice` 的 `references/shared/profiling_mc2.md` 判定主导流水与通信隐藏率，只消费基线采集阶段已登记的 TilingData 与隔离测试证据（T_comm/T_compute/R 值），不得修改源码自行补采。缺证时按[采集协议](../../ops-perf-acceptance-criteria/references/performance-collection.md)在专用副本取证并登记。
- Step 3 仅在跨核同步或共享目标写入时分析核间依赖、同步和负载。
- Step 4 单核流水 bound 诊断结论并入逐 case bound 证据。

仅将实际采用的 tiling 修正建议和优化策略列入实施契约 required features，不因流程推导重选 case 或重采性能。

### 算子族、模板与平台

选用 `ascendc-performance-best-practices` 时，按精确 `TARGET_SOCS` 和算子族查说明、模板与参考代码。实际采用的路线须核对平台与接口。Broadcast、Elementwise、Reduction 按实际轴和计算结构判定，数据依赖读地址走 Gather，数据依赖写地址走 Scatter。

- 只有族级终选仍使用 SIMT 时才读取 SIMT 指南。不得因为原源码有 `__simt_vf__` 就跳过族级选路。
- 模板按证据分类：构建契约一致且已有编译证据才是“可直接使用”；上下文/契约待补为“集成边界待验证”；只有说明则是“设计参考”。不得用概念伪代码替代已找到的模板骨架。
- DAV_3510 的向量、归约、寄存器重排、Cast/Pack 热点查询 `reference/common/arch35/regbase/catalog.json`。记录 catalog ID、match_hints、readiness、目标工程的编译/精度/性能验证方案、`example_build_contract` 和目标差异；查询不等于选中。
- 融合算子中的每个内嵌 MM，以及从 Vector 子图改写得到的 MM，均独立命中 MatMul 族并记录 `mm_route`、shape、布局和证据。AscendC 的 DAV_3510 路径可结合问题选择 Blaze、保留 Cube MMAD 的低阶流水重建或高阶 MatMul API 数据流；DSL 使用其自身文档、样例与编译证据核验对应能力。原有 MM 的 AIV 替换须有独立、可比较的同 case 实测证据。低 MAC 利用率、较小 K 或外层融合名称都不足以直接选择 AIV。
- 仅当目标单元已确认是 AIV 向量计算链、数据已 UB 驻留且 VEC 耗时主导时，才评估 `register-resident-vector-chain`；该条目不能用于替换内嵌 MM。
- DAV_3510 目标的 RoPE/rotary 可查 `paired-segment-rotate`。DAV_3510 量化可按实际路径给出 `quant_vf_route`：`shared-exponent-pack`、`two-pass-amax-cast` 或有证据的 `no_matching_vf_example`。
- 具体 AscendC API 参数必须用 `ascendc-docs-search` 和目标 SDK 验证，未经验证的参数不得进入方案。
- 静态检查点处于 `ready` 时，把适用 finding 作为 profiling 假设直接并入分析，逐条标 `adopted`、`refuted` 或 `deferred`；不再生成独立代码检视阶段或报告。
- 从 manifest 读取 `TARGET_SOCS`，不得把当前设备或 A5 工作基线扩大成全代际结论。A2/A3 可复用 arch22 方案，实测结论只覆盖实际验证的型号。方案不得修改公开 API、原约束或支持 dtype。按 `$WORKFLOW_ROOT/workflows/references/source-isolation.md` 追踪共享实现和模板使用者，将复制后独立路由、非目标代际及同代未涉及分支的原 fallback 作为 required feature；生成实施前冻结的文件/行范围，不能仅以架构目录命名证明隔离。

### 计算映射与精度路径

首次分析，以及计算结构、dtype/值域或主导瓶颈变化时，评估执行引擎是否适合该计算；身份和适用条件未变时复用已有结论。Vector 热点若能表达为矩阵乘、批量点积或共享系数的加权归约，且存在可移除的关键路径或复用收益，应提出 Vector → Cube 候选。结合实际的 M/N/K、batch、布局和复用判断，不以“含乘加”直接决定迁移，也不要求固定利用率阈值、大 K 或 Cube 完全空闲。

候选比较覆盖完整 case 的 DAG：计入打包、padding、精度转换/补偿、搬运、同步、尾块、UB/L1/L0 容量和生存期，以及新增 Cube 工作对已有 MM 和下游重叠的竞争。

评估 Vector → Cube 时，必须读取 [precision-policy.md 的计算映射变更精度评估](../../ops-perf-acceptance-criteria/references/precision-policy.md#计算映射变更的精度评估)，按该规则评估转换前后的精度表现，将依据与待验证项记入已有分析或实施契约。矩阵化成立或 Cube 吞吐更高不能单独证明允许转换；须结合运算逻辑、精度结论和完整调用成本决定当前路径可实施、需要探针还是应修正/排除。

语义、平台能力、同步安全和精度已有可行依据，且完整调用存在合理收益假设时，可进入有界实施试验，不要求事先证明加速；关键精度、语义/API/同步未知先做已登记的探针，纯性能 unknown 按理论建模规则保留并实测。转换最终能否采用，须同时满足运算语义与共享精度验收要求，再按既有实测效果规则终选；当前精度路径不成立时，按精度评估结论修正或排除该路径，不据此直接否定全部 Vector → Cube 方向。

## 效率与理论上限

按需对相关用例运行 `ops-profiling-report/scripts/compute_efficiency.py --duration-us ... --bytes ... --flops ... --peak-bw ... --peak-flops ... --json`，保留实际输入、峰值来源和结果。带宽用 bytes/s，算力用 FLOP/s。内在最小成本按必要 IO、权重搬运和数学 FLOP 估算。选择登记上限判断时，可用 `--emit-verdict <文件> --case-id <id> --reference-identity <当前参考版本> --evidence <原件>` 生成供 `case-converge` 引用的记录。

建模时区分当前结构上限与算子内在最小成本，分别解释 `execution_MFU` 和 `effective_MFU`。标签读取 `ceiling_verdict`。用 `--intrinsic-*` 和 `--reference-us` 提供有依据的成本及参考时间，未知峰值或成本保持未知。跨引擎用 `--compare-mapping` 比较完整 DAG，计入转换、补偿、同步及重叠。双 Roofline 用于评估结构空间和收敛，无需每轮重建。

缺少可靠峰值或工作量时保留未知，只说明有依据的局部限制。模型给出的 `headroom` 不代表端到端可节省的时长。

上限与实际引擎、精度及数据流绑定。更换映射时重算各引擎的工作量、匹配峰值和完整 DAG 成本（可调用 `compute_efficiency.py --compare-mapping <mapping.json> --json` 量化净收益与开销比），不能用当前 Vector 的计算上限排除 Cube。有效数学工作与 padding/补偿等执行开销分别记录；额外 FLOP 进入候选成本，不得用来声称有效工作利用率提高。

## 方案

多个方向可异步验证，每个正式保存点评估一个就绪方案。按目标差距、潜在净收益、风险和验证成本选择方向。难以量化时先验证影响排序的未知量。以下是按瓶颈选择实验的参考。

| 观测 | 可验证的方向 |
|---|---|
| `NEAR-BANDWIDTH-CEILING`：memory-bound 且 MBU ≥ 90% | 优先减少关键路径字节量；字节量和有效带宽均不变的引擎切换或纯流水/tiling 重排不能突破该下限 |
| `NEAR-COMPUTE-CEILING`：compute-bound 且 MFU ≥ 70% | 同一映射内优先减少 FLOP；语义允许的引擎/精度路径改写按新映射重算，即使补偿增加执行 FLOP，也按完整调用净收益评估 |
| `MEMORY-CEILING` / PIPELINE-TRAP：MTE2 利用率 ≥ 90%，wall-MBU 低 | 减字节，或有证据证明不重读权重的重叠方案（如独立权重片的 N 分块）；需要重读权重的重叠会增加搬运量，不能作为有效方案充数 |

实测落后于可比参考时，可评估消除中间搬运、改变驻留布局或重映射引擎。保留冻结 dtype、格式和公开语义。缩小负载的仿真结果须先核对可比性。没有就绪方案时，主 Agent 可据现有实测说明剩余差距和继续探索的价值，无需逐方向证明不可行。

涉及分核或核数相关选路的候选，按输入工作量、对齐和片上缓冲容量确定可行切分。根据运行时可用 AIC/AIV 核数计算 `BlockDim` 和每核任务量。核数影响选路时，根据实际可用资源和各路径的每核任务量推导选路阈值。

有可复用的 host tiling 测试时，对同一分界用例分别代入同族不同核数，核对选路、`BlockDim` 和任务覆盖（含尾块），用结果作为实施证据。精度和性能沿用现有真机验证流程。

不同模板、运行时分支互斥的路径可合入一个方案。同一分支的互斥策略每轮选择一种。相互依赖的架构修改写入同一契约，避免单独评估不可用的中间状态。方案必须包含：

- 稳定 `scheme_id`、目标瓶颈、数学改写与执行引擎/精度路径、Tiling/流水/模板路径，按实际分派逐 case 核对受影响分支和沿用的原路径；涉及迁移时给出操作数布局、精度依据、完整 DAG 新增成本及验证计划；
- 方案只登记实际采用的知识卡及用途，字段见下文 `knowledge-decision.json` 示例；未采用时 `kb_cards` 留空。
- 可证伪的收益假设与复盘条件。可按机制或受影响的用例组描述，引用同一份证据。预测未命中记录 `prediction_missed`，不改变候选的门禁与终选资格。
- 模板/VF readiness、目标构建契约、最小预检与 API 证据；
- 上一轮 deferred/落选手段的处置；区分策略机制被证伪、具体实现成本、正确性缺陷和采集无效，一次实现退化不能单独否定整类方向。

为就绪方案生成 `implementation-contract-<scheme_id>.json`。`backend` 与 `target_socs` 取冻结配置，`case_ids` 按调优集合顺序填写。

启用 search_policy 时，按 [搜索决策契约](../../ops-perf-acceptance-criteria/references/architecture-search.md) 添加 `search` 元信息：真实父实现、冻结用例与基线性能、触发证据、机制验收条件及已接受依赖。结合前轮结果与重试条件，按需复盘架构。纯耗时参考不能被解释为已观察到的参考架构。

```json
{
  "schema_version": 3,
  "scheme_id": "stable-id",
  "implementation_mode": "exact",
  "substitution_policy": "forbidden",
  "backend": "ascendc",
  "target_socs": ["Ascend950"],
  "safety": {
    "public_contract": "unchanged",
    "non_target_socs": "unchanged"
  },
  "required_features": [{"id": "feature-id", "description": "mechanically verifiable"}],
  "expected_effect": {"metric": "effective-case geomean speedup", "comparison": "ge", "value": 1.10, "unit": "x", "cases": ["case-id"]},
  "expectations": {"vf": false, "casttrait": false},
  "case_ids": ["case-id"]
}
```

正文措施与 `required_features` 必须双向对应；迁移方案把实际引擎、操作数分解/补偿、累加与舍入边界等必要特征写入现有字段，不能只写“使用 Cube”。“需要探针”表示先验证再实施，不表示 optional 或允许换路线。可选键 `expected_effect` 由正文预测派生，`cases` 是 `case_ids` 的子集；它只是事先声明的落盘记录，供下一轮处置 deferred/落选手段时对照，不参与候选选择，不构成候选最低收益门槛，也不改变其余键的要求。不得新增 `abandon_if`。standard 的整体 target 未达只影响循环控制与最终达标状态，不改变 eligible 候选的终选资格。

## 候选清单与搜索

结合上轮选择与 `inspect.search.pending_candidates` 复核待尝试方向，按[搜索决策](../../ops-perf-acceptance-criteria/references/architecture-search.md#候选前沿与搜索执行frontier)记录本轮清单。可直接手工登记，以下工具按需使用。

### 候选空间与知识适配

`knowledge-query`、`ascendc-performance-best-practices`、`ascendc-perf-optimize` 和 `ops-opmodel-toolkit` 都是候选方向来源。按上文检索与适用范围规则，在本轮已有分析中，把各来源得出的有效方向直接写入 `candidate-space` 的轴、值、binding、constraints 和预期增益；同一方案合并来源证据，未选方向保留供后续搜索，排除或暂缓的原因记入原分析报告。不另开候选汇总轮次，不要求每个来源每轮都产出方案；输入身份、平台与模型版本等适用条件未变时复用已核验的资料和结果。

结构、DAG 或映射备选可用离散 `route` 轴表达，`contract_feature` binding 对应实施契约中的具体特征；例如原 Vector、原生精度 Cube、分解补偿 Cube 可作为路线备选，只有相容的精度/布局组合进入空间。互斥路线作为同一轴的不同值，避免无意义的交叉组合。可选 `axis.trigger` 按轴值的字符串形式附来源引用，例如：

```json
{
  "name": "route",
  "values": ["pipeline", "resident_dag"],
  "binding": {"kind": "contract_feature", "field": "dataflow_route"},
  "trigger": {
    "pipeline": [{"path": "/abs/analysis/round1/template-analysis.md", "sha256": "<sha256>"}],
    "resident_dag": [{"path": "/abs/analysis/round1/theory/dag-result.json", "sha256": "<sha256>"}]
  }
}
```

生成器将公共 `space.trigger` / `--trigger` 诊断证据与所选轴值的来源去重合并到节点 `trigger`；同一值可附多个来源。引用使用实际读取文件的绝对路径和 SHA，沿原保存点核验，包括剪枝后未进入前沿的方向。公共知识约束可继续用 `search_kb_space.py` 附到所有候选；仅支持某个方案的证据放在该值的 `axis.trigger`。适配器只核验并传递引用，不从检索关键词推断轴值或填充芯片参数：

```bash
python3 "$WORKFLOW_SCRIPTS/search_kb_space.py" \
  --space /abs/analysis/round1/axes.json \
  --knowledge /abs/analysis/round1/knowledge-decision.json \
  --manifest /abs/run/manifest.json \
  --out /abs/analysis/round1/candidate-space.json
```

`knowledge-decision.json` 引用本轮已采用的知识，示例中的平台与路径须替换为实际值：

```json
{
  "target_socs": ["Ascend950PR"],
  "kb_cards": [
    {
      "path": "<Query 返回的 Concept path>",
      "local_path": "/abs/knowledge/full-card.md",
      "card_sha256": "<Query 返回的卡片指纹>",
      "decision": "adopted",
      "purpose": "方向约束"
    }
  ],
  "receipts": [
    {"path": "/abs/analysis/round1/query-receipt.json", "sha256": "<sha256>"}
  ]
}
```

`target_socs` 与冻结 manifest 一致。适配器按原回执和 Query 索引核对采用的卡片，并把原文件的 `file_sha256` 传给候选。

### 生成、预筛与选定

```bash
python3 "$WORKFLOW_SCRIPTS/search_round.py" \
  --state /abs/run/workflow-state.json \
  --space /abs/analysis/round1/candidate-space.json \
  --parent /abs/analysis/round1/parent-identity.json \
  --trigger /abs/analysis/round1/diagnosis.json \
  --round round1 --best-us 100 \
  --history-state /abs/run/workflow-state.json --soc Ascend950 \
  --combo-stage auto \
  --out-dir /abs/analysis/round1/search --dry-run
```

`--best-us` 使用当前参考的真实耗时，100 仅为示例。`--parent` 可指向目录/源文件，Git 模式传入含 `{commit, tree}` 的 JSON；须与本轮实施契约的父身份一致。参考只采用工作流已验收的实现。

`--history-state` 从已有工作流事件和可重算的 effect summary 恢复原搜索的历史先验与轴值代理排序；可重复指定先前 run 的 state，`--soc` 替换为本轮实际平台。`acquisition.json` 保留排序与原合同/效果引用，作为选方案的输入；无实测历史时退回探索先验。历史状态和证据必须仍有效，失败、失效或已重开的记录不作为实测样本。它不写独立历史库，不把 case 数当成重复采样数。可用 `--top-k` 限制候选预算，但必须保留前沿最小数量、类型覆盖与 open 节点；约束不满足则保留原前沿并记录原因。

需要按单轴、双轴、多轴顺序生成时，`--combo-stage auto` 按 `roundN`/`gen.roundN` 分别取 0、1、2（第三轮及以后）；也可显式指定 `0|1|2`。候选数量不足时记录补充节点。使用同一空间的首个轴值作为 `base_factors`；跨轮比较须保留各轮真实父实现与用例证据。组合尚未完成也不延长用户预算。

生成的 `scheme_id` 带轮次前缀，同一参数组合在后续轮次是新的决策；已登记的旧 ID 保持不变。`--state` 从原工作流读取已接受且未被重新打开的依赖，`candidate-space.depends_on` 只引用这些 ID；独立 `search_candidates.py` 入口使用同一参数。

`--dry-run` 展开候选并执行所配置的模型预筛，不构建或实测候选。OpModel 提出的新 DAG、映射或调度方案须在展开前按上述规则进入空间，直接复用已有模型结果，不为登记重复建模。之后的 `search_prefilter.py` / `opmodel_rank.py` 只评估、映射和排序已有节点，不负责发现新方向。按上文理论建模的适用范围使用 L0/L1，`l0_roofline.py` 适配既有理论性能引擎（可附 `--annotate-frontier annotated.json` 将 `lower_bound_us` 与 `prefilter.l0` 含 `dominant_pipe` 写入独立输出，模型标注仅供排序与分析，显式硬下界仍可剪枝）；组合阶段也在本阶段确定。记录实际命令、生成参数、模型输入与结果，保持 unsupported 或缺证状态。

L1 模型排序默认只提供建议。启用 `--prefilter-top-k` 前，复用 OpModel 的设备排序验证：同算子与模型在至少两个 shape（含一个 large-K、非方形或 skinny 压力场景）上，Spearman 显著为正且 top-3 重合至少 2/3。核对报告对应当前模型版本、参数映射、平台和候选适用域，通过后以 `--prefilter-validation <已有校准报告>` 传入。脚本检查报告存在并将 SHA 纳入原 L1 证据链。原始实测依赖沿已有保存点登记。未附报告时保留全部候选并记录原因；未映射及 open 候选始终保留。

用 `workflow_state.py search-frontier --state <state.json> --frontier <frontier.json>` 结合历史事件排序。选定方案后，将生成的 `candidate-frontier.json` 保存为 `candidate-frontier-<scheme_id>.json`，保留候选空间、父身份、trigger 和实际生成参数。使用 holdout 时一并冻结独立用例集。只实施选定方案，后续归因可复用同一 frontier。

结合归因与落选方向的原始证据复盘。实现未充分兑现收益时先定位额外开销并给出有界修正；组合退化而单项有效时拆分复测；统计未决时按冻结策略补证；只有机制证据确实反驳假设才放弃相应方向。同机制再试时分析条件变化。声明搜索空间耗尽前，在现有分析中核对候选轴与组合的实测或排除依据；生成过或被预算剪枝不算测过，未测且未有证据排除的方向保留为未决，不宣称空间耗尽。

用已有 `workflow_state.py search-frontier --state <state> --frontier <frontier> --contract <本轮契约> --out <覆盖报告>` 取得 `axis_coverage`。生成器保存剪枝前 `candidate_space` 的 SHA；统计仅采用同父实现、负载、平台、backend、机制和空间定义下，已验收且未重开的 `measured` 结果。候选生成、预算剪枝、编译/精度失败均不计作已测。

需要只查看覆盖时可加 `--no-go`。把仍值得尝试的方向留给下一轮，记录暂缓或排除的依据。未测项不阻塞登记和收尾，轴值全测过也不证明所有组合都已尝试。

## 输出与完成

- 正式分析依据可复用实施契约及引用的诊断原件。未形成方案时，或需单独说明判断时，在 `analysis/roundN/analysis.md`（《性能分析报告》）记录基线身份、关键瓶颈、精度与选案依据、未决项。
  - 按需引用实际核验过的输入、采集结果、适用的理论模型和平台资料。逐例数据引用已有 CSV 或结构化记录，无需复制。
  - 模型实际运行或复用时，注明版本、适用边界和结果依据。预测偏差、缺少数据和未验证风险如实记录。
  - 只记录实际使用的知识卡与专项工具，尚未实施的方向留在原台账。
- 候选清单有变化时写 `analysis/roundN/candidate-frontier-<scheme_id>.json`。有新增方向但没有就绪方案时写 `candidate-frontier-audit.json`，说明后续可尝试方向或无方案原因。
- 仅为就绪方案生成 `analysis/roundN/implementation-contract-<scheme_id>.json` 和下述 scope。
- `analysis/roundN/source-isolation-<scheme_id>.json`：每方案一份，记录基线源码和构建输入的 SHA、最小可修改行范围及新增/复制文件映射。声明预检使用 `validate_source_isolation.py check-scope`，实际候选使用 `validate-git`。主 Agent 核对范围能否容纳方案，登记 scope SHA 后在该范围内实施。

核对用例覆盖、引用和契约映射后，在原保存点登记已有分析依据、清单和适用的契约、scope 与依赖证据。
