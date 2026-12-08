# 状态更新接口

本文件说明六阶段共用的状态初始化、文档归档及脚本参数；处理顺序与转移条件由各阶段 Skill 定义。下文 `<interface-skill>` 指已安装的 `catlass-op-interface` 目录，初始化与转移脚本仍由该 Skill 提供。

## 作用域与版本

新工程使用 `bash <interface-skill>/scripts/init_operator_project.sh <name> --target-architecture <architecture> [--algorithm-family <family>]`，生成 `schema_version=2` 的状态；未指定家族时为 `general`，实现语言为 `pending`。
根节点记录算子状态，`templates` 按模板 ID 记录 `active`、`stage`、`issue_type`、`task` 和 `evidence`；`plan` 绑定已验收的总入口。
旧的单阶段状态缺少模板与证据，校验时明确拒绝；依据原工程产物逐项核对后迁移，不自动猜测模板进度。仅缺少语言字段的有效分支状态按 C++ 解释。

正式接口保持 `docs/api.md`，设计总入口保持 `docs/design.md`，模板设计保持 `docs/design/<模板ID>.md`；标杆运行记录使用 `docs/reference/reference.md`。已有文件、证据路径及内容指纹原样保留，文档归档不改变状态版本。

开发、验证、调优的工作稿固定为 `docs/<阶段名>/<作用域>/current.md`，作用域为模板 ID 或 `operator`，由当前 `stage` 和作用域确定。workflow 不持久化 `current_record`；`task.record` 保留跨阶段任务来源，不能用作工作稿指针。进入用 `--enter`，恢复用 `--resume`；已有 v2 工程缺少工作稿时，从显式证据或任务引用恢复，无法可靠定位时报告缺失，不扫描最大编号猜测当前工作。

准出时统一脚本核对工作稿和本事件要求，在同一事务中生成不可变 `I01.md`、`V01.md` 或 `R01.md` 快照，并将已有 `evidence.record/files` 绑定到实际快照。编号只用于分配新快照，不必等于 `task.round`；旧快照不覆盖。成功准出后，工作稿重置为含已归档记录引用的空稿，阶段重入不能把旧稿当作本次通过证据。归档失败不写状态，中断按文末恢复流程核对；历史文件不搬运、不递归重映射证据。

无法可靠归属的混合记录标为待核验，不能把历史全局阶段或通过结论复制为全部模板通过；缺少最终统一构建证据时按 05 补做整体验收。

```bash
python <interface-skill>/scripts/transition_workflow.py \
  --workflow <operator>/docs/workflow.json \
  --event <事件> --request <请求.json> [--template-id T01]
```

算子事件不传模板 ID；模板事件必须传唯一 ID。共享问题或重划分由模板发起时可传该模板 ID，但状态更新落在算子层。
请求文件放在允许写入的工程目录，按实际结果生成，不作为第二份状态权威。

## 事件输入

`reference_accepted`、`template_plan_accepted` 和 `design_accepted` 在 Agent 完成当前阶段的语义核对、真实证据核验及程序校验后自动执行，不等待用户批准，也不要求 `confirmed` 字段。缺少依据、契约冲突或达到失败重试上限时，仍按工作流入口暂停处理。

| 事件/用途 | 请求 JSON 的必要字段 |
|---|---|
| 所有证据事件 | `record`：本阶段工作稿路径，例如 `docs/validation/T01/current.md`；已有正式证据沿显式引用读取。记录实际身份、结果和证据，路径不能越出工程；准出快照及其证据引用由脚本生成 |
| `interface_accepted` | `confirmed:true`；命令额外传 `--algorithm-family`，可传与初始化一致的 `--target-architecture` |
| `reference_accepted` | 修正时保留当前任务的 `affected`，可补充最早返回阶段；范围变化另加 `repartition:true` |
| `implementation_language_selected` | 核对无冲突且受目标架构支持的用户指定、项目约定，或路由中唯一支持目标架构的候选后填 `confirmed:true`；多个候选且无约定时先询问。该字段表示选择依据与架构支持已核对，按实际来源记录选择；工具链缺失或编译失败不缩减候选或静默改选。命令传 `--implementation-language`；该事件不要求 `record` |
| `template_plan_accepted` | `templates` 映射。首次键为新模板 ID，值为 `{"from":[]}`；重划分列出旧模板来源 `from`，确实不变的模板填 `unchanged:true`，携带未完成工作的模板填 `task`。所有旧有效范围必须映射；功能修正终止旧比较时注明 `reason:"functional"` |
| `design_accepted` | `knowledge_root`：实际知识仓根目录。脚本读取该版本的全部芯片规则，不固定 Rxx 条数 |
| `implementation_accepted` | `knowledge_root`、下表的 `bindings`；校验当前模板设计与快速精度结果 |
| `performance_review`、`validation_accepted` | `bindings`；04 直接交 06 或 06 直接关闭模板时，`record` 指向当前阶段的记录，另传 `validation_record` 引用 05 的正式批次；按交接、指定补证或完成目的校验。统一构建有性能未达标项时，算子级 `performance_review` 使用当前整体批次，`affected` 一次列齐实测未达标的模板 ID。整体完成还核对各模板的完成证据 |
| 共享 `interface_problem`、`reference_problem`、`template_repartition_required` | `id`、`affected`，例如 `{"T01":"design","T02":"validation"}`；值为最早需要处理的 `design/implementation/validation`。无法证明无影响时扩大范围 |
| `template_repartition_cancelled` | 原任务自动恢复；需直接交06的受影响模板填 `decision_required:["T01"]`；已明确共享根因可填 `root_cause`、`id`、`affected` 同次交接 |
| `complete_evidence_invalid` | `root_cause`：`interface/reference/repartition/design/implementation/precision/validation/optimization`；算子级重开分支还须 `affected`，共享问题另需 `id`。只有整体证据缺失时不填 `affected` |
| `performance_candidate`、`implementation_candidate` | `task` 为选定候选；当前必须没有待处理任务 |
| `optimization_revert` | `task` 为回退任务，`changed:true` 表示实际有内容需要恢复；无差异不发此事件 |
| `validation_required` | `task` 为指定对象补证，保存当前任务为 `previous`，没有任务时显式为 `null` |
| 其它失败交接 | `record` 与原任务关联，保留原任务及重试次数；任务决策通过下方阶段内更新接口处理 |

正式证据的 `bindings` 列出真实文件，脚本计算内容指纹；源码包括未提交修改，构建使用实际产物，不只写提交号或报告里的版本字符串。

| 键 | 文件内容 |
|---|---|
| `source` | 本模板实际使用的源码和构建配置；整体验收列出全算子源码 |
| `build` | 当前验证的实际构建产物 |
| `environment` | 本地环境与工具链、架构、语言、构建和采样配置记录 |
| `cases` | 完整用例、输入/生成配置及比较区域配置 |
| `targets` | 冻结必测项和性能目标 |
| `dependencies` | 公共组件、选择器、共享资源及运行证据等实际依赖；无额外依赖可用空数组 |

03 验收设计时绑定该模板冻结的用例与目标文件，05 沿用原文件，可追加验证配置。各模板独立变更的清单分文件保存。在 `cases` 中按模板列冻结的 V1 ID，如 `{"T01":["C01","C02"]}`；在 `targets` 中列 V2 ID 和目标微秒数，如 `{"T01":{"C01":10}}`。整体 V2 如有同名 ID，写 `T01/C01` 区分。

各值为路径数组；除 `dependencies` 外不可为空。脚本同时绑定共享接口、标杆、definition、精度策略与当前模板设计。
按当前阶段和作用域写入 `current.md` 工作稿；交接后引用脚本绑定的不可变快照，后续编辑工作稿不改旧证据。已有 `路径#唯一标题` 的证据按原引用核验。V2 中目标与五次采样、中位数统一使用 us；目标附有来源版本时，数值须带单位以区分版本数字。
结构校验与文件指纹不能替代实际运行和 Agent 对接口、标杆语义、模板覆盖及设计依据的核对。

模板候选池为 `docs/optimization/<模板ID>/candidates.md`；选定候选时，轮次记录与候选池分别校验。已结束一轮、无待处理任务且当前工作稿已有实质记录时，用 `--update-task` 传入 `{"next_round":true,"task":null}`，在同一事务中归档本稿、重置为空稿并开始下一轮工作。轮次身份按任务与记录核对，快照编号仅在归档时分配；恢复或补证按原 round 返回，不从文件编号推断轮次。

## 当前任务与阶段内更新

`task` 为 `null`，或包含 `kind`、`id`、`record` 的对象；其中 `record` 表示交接来源及其证据，保持跨阶段任务语义。候选和回退还包含 `round`、`candidate`；补证包含 `round`、`object`、`missing`、`previous`。
`object` 明确 `role`（`baseline/candidate/restored`）、`design`、`source`、`build` 身份；`missing` 列出需补的 `V1/V2`。
修复任务使用 `repair` 或 `baseline_repair`；共享修复与重划分任务由转移脚本保存返回位置和影响范围。

不改变阶段时使用 `--update-task --request <请求.json> [--template-id T01]`：

| 用途 | 请求字段 |
|---|---|
| 首次登记 baseline | `baseline:true`、`task:null`、完整 V1/V2 的 `record` 和 `bindings`；在模板06登记。无待决任务而正式采用版本已变时，补充 `reason` 后核对完整新证据；同一绑定的矛盾结果不能择优覆盖 |
| 重划分后补齐对照 baseline | 新模板保留原候选 `task`，以 `baseline:true`、`object`（角色为 baseline）、完整 V1/V2 的 `record` 和 `bindings` 登记该模板输入范围的旧版本对照；记录原轮次及逐输入映射，不关闭候选或自动采用当前代码 |
| 保留候选或完成基线修复 | `decision:"accepted"` 或 `"baseline_repaired"`、`task:null`、调优决策 `record`、完整验证的 `validation_record` 和 `bindings`。保留候选须逐必测项无退化且有收益，不能跨契约或环境比较 |
| 拒绝未改动的候选或完成回退 | `decision:"rejected"` 或 `"restored"`、`task:null`、调优决策 `record`；当前实际版本及证据必须匹配有效 baseline |
| 同阶段失败/重试 | `task.retry` 保存 `problem`、`used`（0–2）、`last_result`；首次失败为0，每轮修复后用 `retry_action:"retry"` 加1。用户明确允许继续后才用 `retry_action:"user_resume"`、`confirmed:true` 开始新的重试额度 |
| 发现 baseline 自身缺陷 | `invalid_baseline:true`、失败 `record`，任务改为 `baseline_repair` 并以 `previous` 保留原任务；原地修复或直接交根因所属阶段，完整复验后由06决定新基线 |
| 同问题已解决 | `resolved:true`、结果 `record`、`task:null`；候选和回退须用上述决策，不能直接清空 |
| 用户确认停止或恢复调优 | 停止填 `kind:"stopped"` 的任务与 `confirmed:true`；恢复填 `task:null`、`confirmed:true`。未决候选或回退先处理完 |

任务更新保留原轮次、候选身份及未解决问题的重试次数；候选池和完整实验历史留在 Markdown，不复制进 workflow。

## 中断恢复

重划分的有效入口、历史入口和状态在同一事务中更新。存在未完成事务时停止新转移，先执行：

```bash
python <interface-skill>/scripts/transition_workflow.py --workflow <operator>/docs/workflow.json --recover
```

恢复会检查文件仍为事务前或事务后的内容；遇到后续编辑冲突时停止，不覆盖用户修改。读回确认后按有效状态继续。
