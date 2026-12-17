# 执行计划

每份计划绑定一个执行模板和修订。先从[双核示例](../assets/examples/synchronization.json)修改，再按需要补充物理资源、数据版本和分块。规则输入先按[排程规则](scheduling.md)物化。

## 最小契约

| 字段 | 含义 |
|---|---|
| `version` | 整数 3，表示数据格式。独立于工具版本与算子修订 |
| `id / revision / title / when` | 模板、修订、可读标题和适用条件。局部引用写成 `模板/修订/局部ID` |
| `clock` | `logical` 表顺序，`estimated_us` 表估算微秒，`estimated_cycles` 表参考周期。定量时钟声明 `reference_frequency_mhz`、`scenario` 及任务的 `timing`，合成示意用 `synthetic` |
| `groups` | 核组名到参与核的映射。物理核保留原编号，不能用代表核代替所有成员的依赖 |
| `ops / tensors / dag` | 运算与张量字典，DAG 各行通过 `op, inputs, outputs` 关联对象。为张量保留名称、shape、dtype、kind，区分状态与计算副本 |
| `tasks` | 每项有 id、group、ops、phase、timing，可用 members 限定组内参与核。实例在 `instances[]` 中列出 id、core 和 events |
| `dependencies / event_dependencies` | 任务级依赖与精确的事件边。没有任务级依赖时提供空数组 |
| `protocols` | 显式的完成、发布、收齐与复用要求。外部输出在 `outputs` 中声明 tensor 与 writers |

单个模板直接作为 JSON 根。多模板用 `{"version":3,"title":"算子名","templates":[…]}` 包装。交付目录来自模板 ID，使用不超过 80 位的 ASCII 字母、数字、下划线或连字符且首位为字母或数字，忽略大小写后唯一，避开 Windows 设备名。链接到 `DESIGN.html#template=demo` 可定位模板。

## 从计算图到完整任务

- **L1 总体 DAG**  默认展示全部运算与输入、输出张量。点选运算查看直接输入和输出，点选张量追溯来源和去向。阶段筛选会显示跨阶段的边界张量。数字编号只在当前模板和修订内用于评审，程序引用保留原始 Operation ID。
- **L2 核间调度**  按实际物理核分配完整运算。优先用 `tasks[].ops: ["O1"]` 声明归属，用 `members` 和 `instances[].core` 指明参与核。一个单运算实例从首个事件到最后一个事件形成一个整体。不同运算在同一物理核上不可交错，相邻区间可首尾相接。若两项运算并行，给出各自互不重叠的核集合。分配核数占比只描述任务分配。
- **L3 核内流水**  选取任务中的一颗实际物理核，核对搬入、供数、计算、导出与同步。矩阵乘的 MTE2、MTE1、MAD、FIXP 可同属一次运算，向量运算的搬运与 VF 同理。保留实际存在的事件，避免把一次预取另立为计算任务。按所选运算、任务和核查看 `tiling_plan` 中的轴切分与缓冲配置。

### 重复和融合任务

同一运算每执行一次，按**实际独占边界**分配一个任务 ID，沿用原运算 ID。对循环中交替执行的 QK、归约、PV，可按轮次声明 QK_0、Reduce_0、PV_0、QK_1 等任务。每轮保留关联的搬运、计算和写回事件。同核相邻任务区间可首尾相接；共享内核启动不等于共享执行时长。预取与其他计算交错且不可独立分配时，按真正的融合边界声明。

一次分配确实执行多个运算时，在该任务上声明 `"fused": true, "ops": ["O4","O5"]`。各事件用 `op_id` 或共享的 `ops` 记录归属。L2 只画一个任务块，L3 允许不同引擎并行。不要为同一段共享时间分别计价。按新任务 ID 同步更新事件前缀、依赖、发布与消费、输出写者及 Tiling 绑定。不得通过合并整个程序消除告警。

`presentation.capacity` 填已核实的硬件核数，例如 `{"AIC":32,"AIV":64}`。仅当方案明确不用某类核时填写 `presentation.unused_units`（如 `["AIC"]`）。仅建模部分核时，按实际代表核声明实例，保持部分覆盖。用 `presentation.spec` 说明采样核、任务和循环范围。先按实际输入计算循环数、末块大小与活跃核，不能为单轮任务补造稳态轮次。省略中间轮次必须明示，样本跨度不能当作整核或整算子时长。

运算名 \`label\` 应简短且便于扫读，复杂公式写入 \`formula\`。核对每个阶段的成本只计一次。例如点积与归约已有分开的事件，点积耗时不可再叠加归约成本。除有独立调度依据的搬运任务外，把读入和写回留在所属任务内，不能为覆盖编号临时拆成 L2 任务。

原始成本是周期时用 `clock: "estimated_cycles"`，事件按参考周期填写，渲染器统一换算。例：1650 MHz 下 1650 个周期为 1 μs。不要对周期除以 MHz 后再除 1000 填入微秒字段。保留原时钟的计划先核对单位，修订时从原始成本重新生成。

对未声明融合边界的已有多运算实例，只有能唯一归属且有计算证据的完整区间才可独立标到 L2。共享服务、归属不明、仅搬运或整段交错时，保留 L3 事件及原始时刻，在 `operation_tasks` 中核对 `coverage_notes`。L2 留白不能证明核空闲。若需要改变排布，由设计者另建修订并重新校验。

## 核内时序

- 每个实例中的事件指定 `id, kind, engine, operation, start, duration`。局部 ID 不含斜杠，事件 ID 以实例 ID 加点开头。保持稳定 ID，拆分、合并或换核后使用新 ID，并用 `derived_from` 回指来源。任务外框由子事件推导。
- `service` 表示资源服务，`wait` 表示等待，`instant` 表示零时长通知，`control` 表示控制。非服务事件仅在 `occupies_resource: true` 时占资源。排他键优先采用 `resource_id`，否则按物理核、规范化引擎和通道确定。仅有真实独立通道时才填 `channel`。
- 一个任务可以包含多个运算，事件用 `op_id` 指明唯一归属，或用 `ops` 声明共享。共享时长不能分摊为多个独立时长。没有核内证据时可提供粗任务，保留范围与未知项。
- 时间区间左闭右开。参考微秒为周期除以 MHz。用 `scope`、`unknowns`、`presentation.capacity` 说明范围、限制和容量。未展开不等于空闲，明确的空闲区间可放在 `coverage.known_idle`。
- 可选的事件 `cost` 需提供 `cost_id, source, evidence`。证据可为 `calibrated, analytical, lower_bound, proxy, synthetic, unknown`。保留原单位、原频率和作用范围。固定计划的时间以输入为准。
- 多次重复的任务可在根对象的 `repeat[]` 内提供 `rows` 参数行以及 `tasks, dependencies, event_dependencies, protocols` 原型。字符串中的 `${name}` 对应当前行的 name 字段，整个值为占位符时保留原类型。尾块用独立的行或原型。
- 若每行对应一个实物块，可在该 `repeat` 项内声明 `"tile_axis":{"extent":129,"tile":64,"index":"i","valid":"n"}`。原轴长度为 129，分块长度为 64，`rows` 需含 `{"i":0,"n":64}`、`{"i":1,"n":64}`、`{"i":2,"n":1}`。从零编号，默认完整覆盖，`valid` 列可省略。仅展开一个窗口时在 `tile_axis` 内声明 `"coverage":"partial"`，仍按实际块号校验范围、重复与尾块。该检查仅适用于声明的单轴，展开后保留原始规则以便复核。无声明时不能推断真实块数。

## 阶段配色与设计注释

可选的 `presentation.stages` 按显示顺序列出阶段。每个阶段含唯一的 `label`、十六进制 `color` 与非空的 `ops` 运算 ID 数组，同一运算至多属于一个阶段。未配置时按运算类型或引擎着色。阶段不参与排程。

```json
[{"label":"投影","color":"#2866BD","ops":["O1"]}]
```

在根对象的 `annotations` 数组中提供设计者的文字说明。注释定位到实际事件，不改变时序、依赖或校验依据。

```json
{"title":"交接点","description":"本块在此发布中间结果。","anchor":{"event":"T1.C03.E2"}}
```

## 发布、读取与释放

任务级边 `{src,dst,type,mode,reason}` 表示参与者完成到开始。用 `all` 表示所有参与者到达，用 `zip` 表示按组成员的先后次序逐对匹配。早发布用 `event_dependencies` 中的 `{src,dst,type,reason}` 精确指出生产者与首次使用者。两层边统一检查环、到达时间和已声明的协议。可用 `publish`、`join`、`release`、`barrier`、`data`、`order`。单纯 `order` 无发布或复用证明。需要双侧到达时为两侧分别声明边，并用 `protocols.joins` 记录不可省略的生产者集合。

事件的 `wait_for` 指信号事件，可用一个 ID 或数组。等待事件结束前要收到信号。`wait_kind` 可为 `data`、`barrier`、`buffer`、`resource`。事件可保留 `buffer`、`version`、`region`、`tile`、`wave`、`bytes`、`shape`、`dtype`、`layout`、`readers`、`writers` 等元数据。事件级版本证明在 `reads` 和 `writes` 中列出具体数据版本，结合显式发布边。跨代复用的写者声明同一 `buffer`，可加半开 `region: [lo, hi]`，上一代末读必须通过显式路径先完成。任务级 `reads/writes` 和 `protocols.reuse` 为粗粒度承诺，若只在任务中间消费或释放则在具体事件上声明。

## 严格调度契约

在 v3 模板声明 `schedule_contract.version: 1` 启用严格校验。`tasks[].owner` 省略时为任务 ID。已知物理核按该核的实例外框或粗任务的整核区间检查半开占用。仅将已知连续的同 owner 区间合并。保留同一 owner 内不同引擎的合法并行，内边可在子任务与 trace 中追查。宏观块的间距是像素留白。

- `consumption_domains[]` 每项写 `op/tensor/version/consumers`，`consumers` 每项写 `event/parts` 和可选 `tile`。按实际划分独立列出全部需求，包括跨 tile 或全轴规约。单域可声明 `coverage: "complete"` 或 `"partial"`，顶层 `schedule_contract.coverage` 可相应声明整体范围。
- `consumptions[]` 每项写 `op/tensor/version/parts/event`，对应实际首读。`publications[]` 每项写 `op/tensor/version/part/event`，对应实际生产者。事件用 `op_id` 或 `ops` 明确融合任务中的归属。可用 `tensor_id` 或 `reads`（张量 ID 或 `tensor@version`）标注实际读取，使校验能发现早读和错代。公开输入在调用前已有。原地更新使用版本明确的张量或访问记录。
- 每个必需分片要有可见性路径，且发布结束不晚于首读开始。时间相接、普通 `order`、资源 `release` 和等待返回本身都不证明跨核可见性。用 `publish/data/join` 明确数据边。有数据可见性证据的 `release` 或等待事件可显式写 `visibility: "data"`，后者还要写 `wait_for` 并从等待完成时刻继续。核内程序顺序可写 `local_orders[]: {src,dst}`，限定同物理核、同 owner 的连续持有。一个不可分融合事件的局部值可写 `fused_values[]: {producer,consumer,tensor,version,part,event}`，对应事件明确归属于两端运算。
- `validate plan.json --out validation.json` 写入 `status`、模板 ID、修订、输入 SHA-256 及 `diagnostics[]`。诊断含 code、severity、category、对象、位置、见证与修订方向。`valid` 和 `conditional` 退出 0，`invalid` 退出 2。调用方须读取状态。缺可见性证明或未知覆盖是条件状态，已证冲突、晚到、早读、错代及完整声明下的已知遗漏是非法。性能成本和自由文本备注以 `info` 保留，调度缺证由 `warning` 表示。渲染与验证共用同一模型，拒绝非法候选。旧档可回看，统一校验返回未证实或已有的硬错误。

`transfer_coverage` 记录 `tensor_id`、`op_id`、有序存储层级 `route` 与 `status`（`modeled`、`resident`、`direct`、`unknown`），可附 `event_ids`、`reason`、`bytes`。已计搬运的事件绑定同一运算。消费者的 `direct` 交接可引用所消费张量的生产者事件，并提供源到目的路由及交接依据。

## 片段分块

在 v3 模板的 `tiling_plan` 使用 `version: 1`、`coverage: "complete"` 或 `"partial"`，注册以下对象。多个来源任务可以引用同一物理配置。泳道图按任务、运算、核和事件关联分块信息。设计者需另行复核尾块、实际分配、存储峰值和复用条件，调度校验结果不证明这些条件成立。

| 对象 | 设计者填写的证据 |
| --- | --- |
| `pools[id]` | 存储层级 `level`、分配范围 `scope`（core、group、global）、单个物理实例的 `capacity_bytes`。有独立 bank 预算时填 `bank_bytes`。 |
| `profiles[id]` | 角色 `role`、有序 `levels` 和 `allocations` 的 ID 列表。每级注明固定 `tile` 各轴的正整数，可带 `layout`、`loop_order`、`tail`。可用 `axis_ranges` 记录模板形状的闭区间。 |
| `allocations[id]` | `label/pool/bytes_per_copy/copies/alignment/rotation/release`。完整计划的 `alignment` 是有依据的正整数字节数。部分覆盖计划可用 `alignment: null` 表示未知，详情显示“对齐未记录”。可补 `shape/dtype/layout` 和 `bank/offset`，按副本指定具体地址可用 `slots`。同一物理分配只登记一个 ID。 |
| `bindings[]` | 每项为 `{op,task,profile}`。用可选 `cores` 收窄到物理核，用 `events` 收窄到指定核内事件。相同 task 内含不同 tile 或尾部角色时，分别绑定其事件，可填 `valid_shape` 表示本次有效范围。 |
| `pipelines[]` | 可用同核真实事件 `{profile,compute,next_load,core}` 指出一对跨 tile 预取与计算。实际事件开始、结束和数据依赖由原计划决定。 |

## 导出数据

从 v3 页面可单独导出当前一层，也可将 L1、L2、L3 合并到一个静态 SVG 中。导出沿用筛选、所选核和时间窗口，文件可离线阅读。继续联动和查询时保留 HTML 与源计划。

交付时每个模板保留原始 `plan.json`、展开的 `design.json`、独立 SVG、按核分轨的 `schedule.trace.json` 和 `schedule.analysis.json`。HTML 含各附件的 SHA-256。统计中的服务时长按区间并集计算。`summary.critical_chain` 仅为已声明图上的时长和最长路径，不含推测的资源边。`operation_tasks` 关联完整计算段和分块。校验报告的 `projection_status` 与调度状态 `status` 独立，指出是否具有独立计时证据。
