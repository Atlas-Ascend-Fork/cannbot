# 按需查询 v3 计划

在技能目录执行 `python3 scripts/swimlane.py query PLAN [视图] [对象] [选项]`。直接读取 [v3 计划](plan.md)，展开重复表后使用和渲染一致的校验与时间口径。无需启动浏览器、安装估价工具或读取 HTML。输入不合法时返回错误，先修复计划。结果中的 `conditional` 表示仍有校验条件未满足。

## 判断时间依据

`summary` 与校验结果中的 `timing_evidence` 描述每个模板的时长依据。用 `service_events`、`service_evidence` 和 `missing_evidence` 区分服务总数、证据类别和未知数。只有 `checked_durations` 对应的服务按原始直接成本核对了量纲。检查通过不能证明原始成本准确。结合 `schedule_coverage`、`coarse_tasks`、实际建模核和分块，判断可比较的范围。

有不足一个周期的服务时，查看 `subcycle_examples` 中的事件。核对工作量、可达吞吐、来源频率和单位。平均吞吐可小于一周期，不能仅凭该数值判错。出现矛盾先修正计量或覆盖范围，不能统一缩放整图来补偿局部错误。

## 从摘要定位到证据

用仓内样例先试一次。每条命令独立运行。

```bash
plan=assets/examples/synchronization.json
python3 scripts/swimlane.py query "$plan"
python3 scripts/swimlane.py query "$plan" events --op O1 --core AIC3 --start 0 --end 1.125
python3 scripts/swimlane.py query "$plan" event T1.C03.E1
python3 scripts/swimlane.py query "$plan" dependencies T2.V06.E1 --direction in --depth 2
python3 scripts/swimlane.py query "$plan" resource AIC3/MAD
python3 scripts/swimlane.py query "$plan" tensor S
```

多模板先用 `summary` 确认 ID，再加 `--template ID`。所有视图返回 JSON。默认最多 8 行、4096 个 UTF-8 字节。用 `--limit 1..100`、`--max-bytes 512..65536` 调整。保持同一计划、视图及筛选，将 `next_offset` 传给 `--offset` 获取下一页。值为 `null` 时结束。单行超限会报错，避免截断事件 ID 或分片列表。字节数无法直接换算为模型 token 数。

| 视图 | 适用问题与口径 |
|---|---|
| `summary`（默认） | 每模板一行。查看 `window`、事件种类、覆盖核数、容量、服务证据和来源计数。`view_coverage` 列出已映射及未映射的运算、融合覆盖、已建模核与容量。核时间覆盖描述已建模核在计划窗口内有任务记录的比例，不代表硬件利用率。来源最多展示前 8 种，`omitted_sources` 为其余种类数。 |
| `events` | 按开始时刻、ID 排序。支持 `--core`、`--engine`（规范名）、`--op`、`--kind`、`--start` 和 `--end`。只列显式事件。 |
| `event ID` | 回查时长、所属任务、资源键和原始成本证据。未声明的来源标为未知。 |
| `gaps` | 按核查看相邻服务区间并集之间的内部空档和前后事件 ID。支持 `--core`、`--start`、`--end`，可用 `--sort duration` 在分页前按空档时长降序排列。其中 predecessors_at_end 记录在空档结束时完成的直接前驱，cross_core_sources 为其中的跨核事件或等待所引用的外核信号。空档中可能有等待、控制或未覆盖活动。 |
| `dependencies ID` | 任务 ID 查询任务边。事件 ID 查询显式事件边、`local_orders` 和 `wait_for` 的入边与出边。同一对端点的不同声明分别保留。信号的到达界限是等待结束，其他事件边的界限是目的事件开始。 |
| `resource [资源键]` | 按资源键列出服务区间的并集长度，支持 `--core`、`--engine`。键如 `AIC3/MAD`、`AIV0/VF/1`、`explicit/资源ID`。无参数可查已有键。 |
| `tensor ID` | 列出张量定义、DAG 输入输出、契约中的生产与消费、显式事件访问。不同声明可能引用同一事件。 |
| `buffer ID` | 查询显式 `buffer` 的事件，或 `tiling_plan.allocations` 的分配和引用该分配的 profile。两类证据分别列出。 |
| `diff OTHER.json` | 同模板、同场景、同时钟和参考频率、不同修订。比较任务、实例、事件、依赖元组和 tiling 变更。按 ID 查变动字段与时间。未覆盖的顶层字段和全部契约细节需回查原计划。 |

依赖查询默认展开一跳，可用 `--depth 1..8` 调整。用 `--direction in` 追溯上游，用 `--direction out` 查找下游。默认 `both` 分别遍历两个方向，沿途不折返到旁支。按跳数从近到远输出，`hop` 表示这一条边首次被走到的步数。依赖层级不等于时间先后，任务边和事件边保持各自的粒度。

`events` 和 `gaps` 可以用 `--window LEFT:RIGHT` 代替 `--start LEFT --end RIGHT`，两种写法不能混用。时间用结果中 `clock` 和 `unit` 的原生单位。筛选窗口是左闭右开区间，选中与窗口相交的完整区间和落在窗口内的瞬时事件。逻辑 tick 仅表示相对排布。估算周期可按 `cycle / reference_frequency_mhz` 换算为微秒。估算值、下界与实测证据应分别解读。

例如要核对某段交接，先用 `gaps --core AIC0 --sort duration --limit 1` 取得前后事件 ID，接着用 `dependencies ID --direction in --depth 2` 从后一事件回查，检查所需信号与实际声明的到达边界，再用 `events --core AIC0 --kind wait` 限定时间窗口。等待事件的开始可能已经晚于信号，直接累加等待时长无法还原整体空档。查询不推断硬件瓶颈、归因或可节省时间。
