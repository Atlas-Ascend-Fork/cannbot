# 把同一份设计交给专家、开发者和验证者

采用宿主的用例 ID 和交付路径。正文可用[设计模板](../assets/templates/design.md)。没有宿主时以用户指定目录为根。仅做推导或评审时，按委托范围返回结论与证据，无需生成完整工程。

## 组织执行计划

1. 确认已安装 `kernel-swimlane`，查其 `references/plan.md`。固定单个模板的 `version: 3`、`id`、`revision`、`title`、`when` 和代表输入。多模板用 `{"version":3,"title":"算子名","templates":[…]}`，模板 ID 唯一且适合作为目录名。首项为默认展示的模板。
2. 从规格的表达式追到 `tensors / ops / dag`，每个运算列出直接输入输出，保留融合内部值。按运算定义稳定 ID，同一运算跨 tile 和核复用 ID。以 `模板/修订/运算` 引用，如 `B/R03/O01`。将数学上消去的量及等价依据写入正文。
3. 将完整运算分配到物理核上的 `tasks`，再用实例和事件表达核内流水。不同核独立列出，先查所有真实参与者再折叠展示。用 `dependencies` 声明任务边，用 `event_dependencies` 声明准确的跨核和复用时刻。按 `protocols` 对齐收齐、回收和输出写者。给局部工作附[估算证据](estimation.md)。时长不足只排顺序时用 `logical`，定量时钟注明参考频率、单位和来源。

4. 代表输入应逐轴回查 SPEC，从维度和分块重算任务总数、活跃核数、真实轮数和尾块。各阶段成本只计一次。每次独占一个核的执行另建任务 ID，跨轮复用运算 ID。不可独立切分的多运算任务声明 `fused: true`，保留各事件的运算归属。硬件容量、明确未用的核型、已展开的核和采样范围分开填。原始耗时是周期时用 `estimated_cycles`，以参考 MHz 验算一条事件和整个时间窗。

<a id="frozen-tiling"></a>

## 冻结物理配置

每个模板固定一组实际输入、最忙核和[分块配置](decisions/refinement.md#tiling)。设计者按以下规则复核方案，在设计说明中列出关键计算、成立条件和未证事项。局部评审说明抽样和省略范围。

- **覆盖与尾块**　从每个输出和末态反推核、任务和索引范围。对连续等长分块，轴长为 N、块长为 B 时，第 i 块从 iB 开始，有效长度为 min(B, N − iB)。逐层对照同一物理层的块长。例如 UB 块长为 4 时，一次处理的有效长度不能写成 64。对非连续分片、空域和归约分别说明覆盖、合并与写回规则，排除遗漏、意外重复写入及填充元素对结果的影响。
- **容量与地址**　沿实际读写路径逐一核对存储。例如 GM→UB 搬运须指出目标 UB 分配或复用对象。按物理布局和对齐计算每份所占字节，分别对每个核或共享域核算同时存活的副本、转换临时量、索引和预留空间。用峰值对照各层及独立 bank 的可用容量。别名按同一物理分配计数，并说明读写顺序如何避免覆盖仍需使用的值。
- **复用与重叠**　沿首块、相邻块、首次同址复用和末块核对生产、发布、首读、末读和再次写入。重叠期间说明所用的实际副本及代次。若释放时机、容量或硬件行为仍不确定，写明影响及验证条件，不能据此确认方案可行。

用下表记录 `tiling_plan`，供估算器关联物理工作、泳道图展示分块。只有覆盖全部运算、能说明各项实际存储分配及复用依据时才声明完整覆盖。

| `tiling_plan` 字段 | 如何填写与复核 |
|---|---|
| `version: 1`、`coverage` | 完整定稿填写 `complete`，只核实代表窗口时填写 `partial`。 |
| `pools` | 每个独立物理资源池给 `level, scope, capacity_bytes`。作用域为 `core/group/global`；私有 UB 各核单算，半区受限时给 `bank_bytes`。 |
| `profiles` | 按核角色或阶段填写 `role`，有序的 `levels` 每项给 `level` 和正整数字典 `tile`。为实际路径补 layout、loop_order、tail。动态轴可给闭合的 `axis_ranges`。列出使用的全部 `allocations` ID。 |
| `allocations` | 实际分配用唯一 ID。给 `label,pool,bytes_per_copy,copies,alignment,rotation,release`，说明轮换和最后安全释放者。已知地址时给 offset；有多份地址或独立半区时用 slots。多视图引用同一分配。对齐和同时活跃物理份数均计入预算。对齐未记录时，partial 可显式写 `alignment: null`，只据容量下界判断；complete 的 alignment 须为正整数。生命周期跨任务时覆盖完整持有区间，当前事件未使用该块不代表空间已归还。 |
| `bindings` | 用稳定 `op,task,profile` 绑定 DAG 运算和实际排程。异构核角色或不同边界用 `cores`、`events` 区分。事件窗口只引用当前模板已有的真实执行事件。尾块用 `valid_shape` 说明本次有效长，常规 tile 数值仍固定。 |
| `pipelines` | 有同核跨 tile 重叠依据时，填 `profile,core,compute,next_load` 和具体正时长事件。以 `compute_tile,next_tile` 给相邻代次，以 `compute_copy,load_copy` 给两个不同的 `[allocation_id,copy_index]`；另用原有发布和末读协议核实安全交接。只有并行时刻、缺少副本或代次依据时，设计者应注明重叠仍待验证。没有稳定重叠时记录实际发射及阻塞原因。 |

<a id="schedule-validation"></a>

## 独立推导消费域

从当前模板执行 DAG 的每个内部张量列出生产 op、实际消费者及其数据版本。对每个消费者，先按输出 tile 与算法反推首读所需区域，再与上游版本的分片覆盖求交，生成 `schedule_contract.consumption_domains`。例如列规约使用整轴，域中的同一个首读包含该轴所有必要分片，局部读按实际相交区域取所需分片。独立需求域来自 tile 划分，发布事实单独写入 `publications`，实际首读单独写入 `consumptions`。不能用观测到的发布反推需求，也不能用同一值的合法晚读覆盖已存在的早读。混合任务在事件上注明实际 `op_id` 或 `ops`，并标出 `tensor_id` 与版本读写证据。

用 `schedule_contract.version: 1`。每个需求域含 `op,tensor,version,consumers`，每个 consumer 含 `event,parts`，可加 `tile`。能独立列齐全部消费实例和内部 DAG 输入时，在契约设置 `coverage: "complete"`。仅某个域已完整时在该域设置 `coverage: "complete"`。只证实一部分时标 `coverage: "partial"` 并在 `unknowns` 说明范围。每条发布为 `{op,tensor,version,part,event}`，每条实际消费为 `{op,tensor,version,parts,event}`。外部调用前的值标为 input。对于原地写回用独立的旧值、新值及相应版本。原子融合的内部值使用明确归属两个 op 的事件和 `fused_values`，可验证的同 owner 同核顺序用 `local_orders`。

区分核组和实际核持有者。在每个物理核上记录各 owner 的半开占用窗口、可释放点以及窗口内 tile 的工作。`tasks[].owner` 缺省为 task ID。只有同一持有者实际连续持有该核时才共享 owner。owner 内的不同引擎可并行，如旧 tile MAD 与下一 tile MTE2；同一引擎或真实占用通道仍须互斥。发布边连真实发布与首读，相邻时刻允许交接。独立输入可提前，buffer 重用仍须等待本代最后一个实际读者。

## 校验、导出与修订

`EST` 指向本技能的 `scripts/estimate.py`，`SW` 指向 kernel-swimlane 的 `scripts/swimlane.py`。在当前修订的工作目录运行，`DOCS` 为交付目录绝对路径。已有固定时间跳过第一条。先处理校验结果再导出。

```sh
python3 -B "$SW" resolve rules.json --out plan.json
python3 -B "$EST" check-plan plan.json --strict --require-tiling
python3 -B "$SW" validate plan.json --out validation.json
python3 -B "$EST" schedule-feedback plan.json validation.json
python3 -B "$SW" query plan.json summary
```

对分块，`check-plan --strict --require-tiling` 检查声明、引用及绑定的成本是否仍适用。`coverage: complete` 是设计者的覆盖声明。即使检查返回 `ok`，仍须依据上面的推导判断分块、容量和复用是否成立。

交付前逐模板核对 `view_coverage`。若存在无法映射的运算、已知任务在核间图中消失或核覆盖与设计声明不符，回查任务实例边界和融合归属。证据不够时明确限制，禁止伪造区间。抽样时间窗和端到端耗时须分别报告。

读取结构化诊断中的状态、对象和见证。`invalid` 回到[分工或同步](decisions/global-optimization.md#synchronization)修复，当前时长不得排名。`conditional` 和 `valid` 的调度校验均可退出 0，前者须列证据缺口和影响，后者只覆盖已校验的模型约束。另核对工作签名、成本覆盖、时钟和端到端边界。校验报告只适用于产生它的原始计划。

```sh
python3 -B "$SW" render plan.json --out "$DOCS"
```

- 在 Ascend Mega Kernel Orchestrator 中，设计交付入口为 `docs/DESIGN.md` 和同级 `DESIGN.html`。按用例链接到 `DESIGN.html#template=B`，链接文字含修订。如实标注条件性方案。附件保留 `docs/assets/<模板ID>/plan.json`。输入规则、候选、诊断和旧修订放在 `work/development/<修订>/`。
- 逐模板从 DAG 对应到实际任务、核内时序和 Tiling，沿一条关键边验证输出、末态、首读和覆写。用 [query 定位证据](decisions/refinement.md#evidence)，无需读取 HTML 来做模型分析。
- 反馈到达后，核实版本、环境和实测边界。仅修订受影响的模板，身份改变的事件分配新 ID 并记录来源。重算受影响的成本和排布，重新校验，一次导出全部入选模板。交回变更原因、未兑现项和待复验用例，保持规格及验收判据不变。
