# 时间关系与图表

以下查询在 Skill 根目录执行。已有流水可以直接分析。若只关心 PMU 的逐块占比，见[逐块指标](blocks.md)。

## 流水时间关系

```bash
python scripts/prof.py inspect "$TRACE" --view intervals --channel core0.veccore0 --svg "$NEW_SVG"
python scripts/prof.py inspect "$BIU_DB" --view intervals --channel Group0 --after CUBE --brief
python scripts/prof.py inspect "$TRACE" --view intervals --window "$BEGIN" "$END"
```

- 输入支持已有的 trace、BIU 或仿真数据库、板上流水分卷。可显式选 `--kind msopprof`、`msprof` 或 `npusim`。区间边界沿用源时间单位和基准，仅统计完整落入窗口的事件。`--brief` 省略区间明细。
- `pipelines` 给出各通路首末、忙时、内部空档和合并区间，`overlaps` 描述重叠和覆盖。`--after CUBE` 以同一时钟域最后一段 CUBE 结束为锚点，查看后续各通路 `after_busy` 和 VECTOR 并集 `vector_union_after`。锚点缺失时为未知。
- msopprof 板上各 pid 的起点独立。BIU 在可对齐的同组内分析。区间空档可能含有其他活动，无法单凭空档确定等待原因。中断可选 `--partial`，见[残片、时间基准与原件范围](pipeline-metrics.md)。

## 逐块分布与多用例 SVG

```bash
python scripts/prof.py inspect "$RUN" --view blocks \
  --columns 'block_id,aiv_time(us)' --group-by 'aiv_simt_instructions>0' \
  --svg "$BLOCKS_SVG"
python scripts/prof.py compare "$A" "$B" --view blocks \
  --columns 'block_id,aiv_time(us)' --label A --label B \
  --trace "$TRACE_A" --trace "$TRACE_B" --channel core0.veccore0 \
  --svg "$COMPARE_SVG"
```

逐块和区间视图的 `--svg` 写入新文件，不依赖绘图库，可加 `--title`。文件名冲突时保留旧图，退出码为 2，标准输出仍可读查询 JSON。各输入的流水由对应顺序的 `--trace` 提供，可以省略。图中不同时间基准各自展示。

## 单份流水的交互 HTML 和静态图

已有 Chrome Trace 可用 [render_pipeline_trace.py](../scripts/render_pipeline_trace.py)。示例针对 msopprof 的单一板上通道，时间单位已核实为微秒。

```bash
python scripts/render_pipeline_trace.py --trace "$TRACE" --title "$TITLE" \
  --tool msopprof --source Board --time-unit us --pid core0.veccore0 --output "$NEW_DIR"
```

该渲染器需要 Matplotlib 和 Plotly，生成 `pipeline.png`、`pipeline.svg`、`timeline.html`、统计与原件副本。支持 msprof 与 NPUSim，`--pid` 仅用于 msopprof。
