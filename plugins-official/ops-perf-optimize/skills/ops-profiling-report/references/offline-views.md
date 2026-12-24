# 离线查询

在 Skill 根目录运行 `python scripts/prof.py inspect "$DATA"`，可传目录、单文件或归档。各视图可独立查，不启动应用或展开整包。默认写到标准输出，可选 [SVG 输出](intervals.md)。多路径共用一个 `--label` 表示同一用例。

| 问题 | 可直接附加的选项 | 结果和范围 |
|---|---|---|
| 文件、执行与可用视图 | 默认清单，`--deep` 查字段、空值、单位、表或事件 | `objects` 列路径、成员和格式线索，`issues` 列损坏、截断和未读项。用 `--limit` 调预览量 |
| 哪一次执行 | `--view launches`，可加 `--capture "$DIR"`、`--name "$NAME"`、`--occurrence 2` | 组内从 0 编号，2 选第三次。搜索可能命中多个，按精确名称、采集、排序依据、文件及行号核对 |
| [指令热点与执行记录](#指令热点与执行记录) | `--view pc --table --limit 5`，可加 `--address 0x120` | msopprof 的 `visualize_data.bin`，npu-compute 的 `summary.db`（PcSampling、SourceCounter）。等待样本不能换算为周期 |
| [逐核阶段打点](device-artifacts.md) | `--view markers --table` 或 `--pair START_ID END_ID --table` | `time_stamp_core_*.csv` 的同核同次调用两端 Cycle 差，含插桩开销 |
| [仿真事件覆盖](../tools/tool-npusim/references/metrics.md) | `--view sim-coverage --table`，可加 `--core 0` | NPUSim `record/*.db` 按 launch 查事件和缺项。空表、缺表都不能证明零开销 |
| [逐块负载](blocks.md) | `--view activity --table` | Cube、SIMT、SIMD 指令正值行数 / 有效行数。某项为零的块仍可能执行其他工作 |
| 各 block 的流水占比 | `--view pipes` | PipeUtilization CSV 或库中的等权平均、累计时间占比和工具汇总。NA 表示缺失。并行块累计时间可超过设备耗时 |
| [如何按核关联多个指标表](blocks.md) | `--view blocks`，可加 `--columns`、`--where`、`--group-by`、`--stats` | 查看非零分布、极值及对应原件行 |
| [同一用例的多次设备耗时](samples.md) | `--view samples --label "$ID"` | 单次也可查。区分不同测量条件，保留样本值和范围 |
| [不同证据是否吻合](samples.md) | `--view evidence` 或 `python scripts/prof.py compare "$A" "$B"` | 对照 PMU、流水和日志。带 CSV 索引用 `python scripts/prof.py compare "$ROOT" --manifest "$CSV" --table` |
| [通路何时结束、重叠多久](intervals.md) | `--view intervals`，可加 `--channel "$CH"`、`--after CUBE` | 同一时间基准内的活动区间、空档、相对忙时 |
| 仿真指令和源码行热点 | `--view hotspots`，可加 `--core 0` | 查动态指令或已有汇总、依赖及附加表。累计 tick 可能重叠，不能视作可节省时间。仅凭依赖难以确定等待时长 |

`--deep` 可给 JSON 视图附上详细清单 `inventory`。`--member` 取叶路径或候选项，如 `op1.npu.rep`、`op1.npu.rep/summary.db`。多层归档用 `!` 分隔。直接给 CSV 路径可缩小读取范围。

## 指令热点与执行记录

```bash
python scripts/prof.py inspect "$A" "$B" --view pc --table --limit 5
python scripts/prof.py inspect "$RUN" --view pc --address 0x120 --brief
```

可传单个或多个输入。`--limit 5` 对每份报告的等待热点 `hotspots` 和指令 `instructions` 各预览至多 5 行。`--address` 接受十进制或 0x 十六进制。两者仅影响显示，汇总和分母不变。多份候选用 `--member` 选。完整 JSON 保留来源、单位、覆盖及寄存器详情。

- [msopprof](../tools/tool-msopprof/references/results.md#visualize_databin) 的 `visualize_data.bin` 用 4 号块查指令与 GPR、3 号查源码、15 号核对等待。已映射的等待样本 `counts` 不含成功发射样本 `Active`（`active`）。`Instructions Executed` 按基本块计，MemoryDetail 的 `Process Bytes` 为逻辑 GM 字节，-1 表示不可用。传目录可按同报告 `dump/pc_start_addr.txt` 算偏移，单传 bin 保留原始地址。
- [npu-compute](../tools/tool-npu-compute/TOOL.md) 在同次调用的 `summary.db` 内按原始 PC（`address`）对照 `SourceCounter` 与 `PcSampling`，也可单查任一表、旧版 `pc_sampling`、采样 CSV 或归档。`instructions` 保留仅有计数的 PC。等待样本数不能换算为周期。`?` 或 `NULL` 表示未知或不适用，0 为实测零值。
  - SIMT 的累计 `active_threads` 除以正的 Warp 执行次数 `instructions_executed` 得每次平均活跃线程数。
  - GM 的 `avg_cache_lines_num` 和 `avg_cache_line_utilization` 按有效访存样本数加权，利用率单位查 `FieldUnitMap`。`ub_bank_conflict`（`UB_peak`）是该 PC 的 UB Bank 冲突最大值，无法推算频率。
- [objdump](../tools/tool-npu-objdump/TOOL.md) 可核对设备 ELF、函数范围、源码行与映射符号。缺映射时仅凭函数名难以区分 SIMD 和 SIMT。混合核的 `Has Simt` 可与运行时逐块指令数、ELF 的 AIV 类型对照。

## 从现有材料出发

- [阶段打点](device-artifacts.md)查逐核间隔。[时间线](pipeline-metrics.md)用 `--deep` 查事件概览，[流水与残片](pipeline-metrics.md)用 `pipeline_metrics.py` 查重叠、未掩盖时长和未闭合区间。跨通道比较需共同时间基准。
- [msopprof](../tools/tool-msopprof/references/timing.md) 的 `OpBasicInfo*.csv` 行号、目录序号与过滤后的同名序号需区分。已知文件和行可直接用 `--basic-info "$CSV" --line 2` 生成报告。
- [msprof](../tools/tool-msprof/references/timing.md) 关联 op_summary、host/info.json 和可选的 task_time。局部序号限本次采集、设备、精确名称。多来源可求和，明细与所选行分列。
- [npu-compute](../tools/tool-npu-compute/CAPTURE.md) 和 [NPUSim](../tools/tool-npusim/references/metrics.md) 都可能输出 .npu-rep。头部和清单提示布局，成员、表、列与有效行决定可查内容。专项报告各有字段范围。只看到 `summary.db` 而未查表时，采样覆盖仍未知。
- 既有报告只显示保存的内容和类型。原件校验及[报告复用](collection.md#汇总与复用)由报告命令完成。格式线索不改变设备绑定或验收资格。

`index_bytes` 只计容器索引和选读元数据的逻辑字节，深查、校验与渲染另计。未知布局或多份候选仍可查看已有信息。其他查询无需索引文件。
