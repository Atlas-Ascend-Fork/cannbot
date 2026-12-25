# 流水重叠与未掩盖时间

设备、输入、构建和调用名册可帮助定位目标 launch。[相对时间、通路并集和绘图](intervals.md)可直接查询原件。用 [pipeline_metrics.py](../scripts/pipeline_metrics.py) 离线分析已有记录，不启动应用。以下命令在本技能目录执行。

```bash
python scripts/pipeline_metrics.py --kind npusim --input "$TARGET_DB" --out "$OUT/metrics.json"
python scripts/pipeline_metrics.py --kind npusim --input "$REPORT/core_0/trace_core0.json.gz"
python scripts/pipeline_metrics.py --kind msopprof --input "$LAUNCH/trace.json"
python scripts/pipeline_metrics.py --kind msopprof --input "$LAUNCH/dump/timeline.bin.0" --partial
python scripts/pipeline_metrics.py --kind msprof --input "$DEVICE/sqlite/biu_perf.db"
python scripts/pipeline_metrics.py --kind msprof --input "$MSPROF_JSON" --window "$BEGIN_US" "$END_US"
```

MS 流水可用 `--report-dir "$CHILD" --case-id "$CASE"` 生成可合并的诊断子报告，中断数据加 `--partial`。默认打印 JSON。输出文件必须是新文件。Python 可调用 `analyze(path, kind="npusim", window=None)`。没有可识别事件、格式错误或普通解析缺少中间分片时抛出 `ValueError`。命令行返回 0 表示本次分析有可用区间，返回 2 时查看 `incomplete` 的缺项或命令行错误。采集是否完整还须核对运行日志与目标范围。

| 来源 | 时间单位和分组 | 覆盖边界 |
|---|---|---|
| [NPUSim](../tools/tool-npusim/TOOL.md) | CA 原始 SQLite 的 `ticks`，或同核 Chrome Trace 的 `us` | 优先选录制 DB。传入任一 `trace_coreN[_分片号].json[.gz]` 会读取同目录、同核、同视图的所有分片。首次分片可无序号。默认图与 smart-pipe 分别分析。图中单 tick 的 `ph=i` 可能由零时长事件修正而来。 |
| [msopprof](../tools/tool-msopprof/references/results.md#上板流水) | PipeTimeline、InstrTimeline 的 `us`，按 `coreN.cubecore`、`coreN.veccore0`、`coreN.veccore1` 分通道 | 板上每个 pid 有独立起点，只计算通道内部。Warp 重放区间和 Region、MarkStamp 单独作为标记。历史仿真可读 `simulator/trace.json` 或单核目录的 `trace.json`。 |
| [msprof BIU](../tools/tool-msprof/references/data.md#biu) | `BiuInstrStatus` 表用 `syscnt`，导出的 Biu Perf 时间线用 `us` | 以 `group` 代表采样组。核对同卡同次任务、起始记录和 Block Id 才可跨子核。可按输入文件的原始单位指定 `--window START END`，只计完整落在任务窗内的闭合区间。跨边界的区间会标为缺项。保留 `time_origin`，每条记录的时间戳相对这一共同原点。 |

950 PipeTimeline 中断若只剩 `dump/timeline.bin.N`，可传首卷恢复闭合的 Pipe 区间，单位为子核局部周期。按 [BIU 数据块和结束标记](https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_visualize/biu_timeline.cpp)读取，结果始终为 incomplete。`--partial` 在缺卷、空卷或末尾截断处停止，只读连续的完整数据块。`recovery`（子报告中的 `diagnostics.recovery`）标明恢复范围和中断原因。未配对的区间、尾部清理指令及 InstrTimeline 的 PC 打点不计入。退出码 2 也可能附带部分结果，未识别出可用区间时只返回错误。

## 如何读结果

- `source` 区分 Board 和 Simulation。`evidence` 列出原件路径和 SHA-256。`cores` 或 `groups` 只包括观测到有效区间的编号。缺少一侧或时钟未对齐时不输出该对的重叠率。
- `pipelines[]` 保留核、子核、流水、事件数、首尾时间和最多三条样例。可用时记录 PC、Warp、调度器、掩码等。两种掩码均存在时，活跃线程数按 `popcount(exec_mask & prdct_mask)` 算。`marker_counts` 和 `marker_samples` 单列同步、排除项及打点。旧平台的 `SET_FLAG`、`WAIT_FLAG` 依据同一 `pid,tid,name,id` 配对 B/E 端点，分别计入 `synchronization_counts`。
- 每条通路先合并相交的半开区间。`busy_time` 是并集时长，`internal_gap_time` 只数内部空档，SCALAR 不给气泡值。两侧比较时，VECTOR 合并 RVEC 与 Warp 的实际指令，PUSHQ 的外层窗口另列。混合算子只在同一核或组、同一时钟下逐个比较 CUBE 与各向量子核的 VECTOR。
- `overlaps[]` 中 `intersection` 和 `union` 分别为两侧同时活动和任一侧活动的时长。`left_coverage` 等于交集除以 `left_busy`，`left_uncovered` 等于 `left_busy` 减交集。右侧用自己的分母。`overlap_ratio` 等于交集除以并集。举例来说，CUBE 忙 10、MTE2 忙 6、交集 3 时，两侧覆盖率分别为 30% 和 50%，未掩盖时长分别为 7 和 3。单凭未掩盖时间无法证明等待原因或可节省的耗时。
- 查 `limitations`。零时长 BIU 事件、`OriBiuData` 末段仍忙、无有效起始记录时，保留已观测区间并标明缺口。若只有 JSON，需另查原始日志中是否有丢点。仿真周期、板上流水窗口、应用耗时分别展示。

[渲染脚本](../scripts/render_pipeline_trace.py) 用 `--trace` 接收 Chrome Trace，指定 `--tool npusim|msopprof|msprof`、`--source Simulation|Board` 和已核实的 `--time-unit us`。板上 msopprof 多通道文件还需用 `--pid core0.veccore0` 等选取单个通道。保留各分片的原始字节，归一化副本另存。完整参数见 `python scripts/render_pipeline_trace.py --help`。

## A/B 对比归因

用 [pipeline_diff.py](../scripts/pipeline_diff.py) 离线对比两份同口径流水记录的 `busy_time`、`internal_gap_time`、`overlap_ratio`、核间倾斜与 `synchronization_counts`：

```bash
python scripts/pipeline_diff.py --baseline "$BASE_METRICS_OR_TRACE" --candidate "$CAND_METRICS_OR_TRACE" --kind npusim --format text
python scripts/pipeline_diff.py --baseline "$BASE_REPORT_JSON" --candidate "$CAND_REPORT_JSON" --launch-index 0 --format json --output "$OUT/pipeline-diff.json"
```

| `--kind` | 芯片 | 流水类型 | 支持的导出 / 报告 |
|---|---|---|---|
| `npusim` | Ascend 950+ | 单卡 CA 指令级仿真（`Simulation`，`core`） | CA SQLite DB（`ticks`）、`trace_coreN[_分片号].json[.gz]`（`us`）、`tool-npusim` 报告（多核合并、多 launch 加 `--launch-index`）或 `pipeline_metrics.py` JSON |
| `msopprof` | 板上：Ascend（含 950）；仿真：910B/C | Pipe/Instr 时间线（`Board`，`subcore` 独立时钟）或旧平台指令级仿真（`Simulation`） | `trace.json`、`dump/timeline.bin.0`（`incomplete`）、`ms_pipeline_report` 或 `pipeline_metrics.py` JSON |
| `msprof` | 支持 BIU 的 Ascend 芯片 | BIU 指令状态/Perf 时间线（`Board`，`group`） | `biu_perf.db`（`syscnt`）、Biu Perf Trace（`us`）、`ms_pipeline_report` 或 `pipeline_metrics.py` JSON（需 `--window` 时先导出 JSON） |

- 要求 `kind`、`source`、`time_unit`、`clock_scope` 四项一致且含区间时间戳（无区间时间戳的统计型汇总不适用）；核数不一致或状态非 `available` 时输出 `warnings`，核数不一致时跳过总量型归因标签。
- `findings[]` 输出 `overlap_improved` / `overlap_regressed`、`internal_gap_reduced` / `internal_gap_increased`、`scalar_overhead_reduced` / `scalar_overhead_increased`、`sync_markers_reduced` / `sync_markers_increased`、`tail_core_skew_improved` / `tail_core_skew_worsened`、`busy_time_reduced` / `busy_time_increased` 或 `no_material_change`。文本模式同时标注 `[pair]` 或 `[lane]`。
