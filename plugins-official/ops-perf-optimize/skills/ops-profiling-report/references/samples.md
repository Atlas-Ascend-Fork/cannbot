# 多轮设备耗时与证据对照

在 Skill 根目录查已有 `OpBasicInfo*.csv` 或 `op_summary*.csv` 的 `Task Duration(us)`。可比的单次计时也可分析。波动影响判断或条件存疑时，可针对相关项复测。

## 看每个样本及统计值

```bash
python scripts/prof.py inspect "$RUN" --view samples
python scripts/prof.py inspect "$CASE"/run* --view samples --label "$ID" --brief
python scripts/prof.py compare "$A" "$B" --view samples --label A --label B
```

- `--label` 单值标注同一用例，多值按路径顺序对应，省略时逐样本展示。同名 kernel 或相同启动规模不代表输入相同。
- `samples` 保留设备、PID、来源、频率、条件和耗时。按 `--name`（CSV 完整原名）、`--capture`、`--occurrence`、`--member` 筛选。`--brief` 保留分组和样本值。预热、缓存或重放条件未知时无法据此确认可比性。
- `groups` 按用例与采集条件分列。`stats_us` 给出设备时间（µs）的有效数量、极值、均值、中位数、样本标准差和线性插值分位数。保留离群值，无效耗时、重复任务和冲突项不作独立计时。单样本无法估计离散度。

[工具运行成本](collection.md#运行进度与历史成本)由 `python scripts/prof.py history` 查询，包含工具启动、采集、导出等开销，与 kernel 耗时分开。

## 直接读取已有 CSV 索引

```bash
python scripts/prof.py compare "$ROOT" --manifest "$CSV" --table
python scripts/prof.py inspect "$ROOT" --manifest "$CSV" --brief
python scripts/prof.py compare "$ROOT" --manifest "$CSV" --brief --limit 50
```

`--manifest` 读 `case,path` 或 `case,path_under_raw`，按 `purpose` 分开计时和诊断。`inspect` 默认看 `samples`，`compare` 默认看 `evidence`，可用 `--view` 切换。自选 `--label` 或筛选执行时可省略索引，直接传路径。

- CSV 一行一次采集，UTF-8，最大 4 MiB。文件和目录限根目录内。`path`、可选 `log` 相对 `$ROOT`，`path_under_raw`、可选 `log_under_raw` 相对 `$ROOT/raw`（无 raw 时相对 `$ROOT`）。
- 用例名取 `label`、`case` 或 `case_id`，缺省时逐样本分开。分组还考虑声明的 `purpose`、`tool`、`flags`、`warmup`、`replay` 和实测工具、设备、算子、频率、启动规模及采集条件。`declared` 与 `conditions` 分列，不执行索引里的参数。
- `groups[].values_us` 列原值，`stats_us` 汇总组内有效样本。`--brief` 列数量、极值、中位数、`manifest_lines` 与可用的 `pids`、`streams`、`tasks`。完整 `samples` 可追溯原件路径与行号。`issues` 提示路径或数据疑点。`--limit` 只限展示，统计覆盖全部入选样本。

`--table` 列组内设备耗时原值、中位数、样本数及可用的逐块活动。首列是 CSV 行号，组内原值与 PID、stream、task 同序。`?` 表示未知，`partial` 表示有证据缺口。部分均值作了舍入。省略 `--table` 返回 JSON，可查观测条件、原件和明细。

索引对照的 `observations` 按 `manifest_line` 另列[逐块活动](blocks.md)（`pmu`）、[流水覆盖](intervals.md)（`timelines`）和日志提示（`warnings`）。纯计时行可能只在样本中出现。同一索引行可涉及多次执行或重放，行号只定位到采集。较大或归档内的流水可能标为 `not_read`，可直接查询独立流水文件。

## 看证据之间的差异

```bash
python scripts/prof.py compare "$RUN_A" "$RUN_B"
python scripts/prof.py compare "$PMU_DIR" "$TRACE" "$LOG"
```

默认视图 `evidence` 的 `runs` 按输入列各次采集、独立流水和日志。单轮目录可含工具导出、`log` 或 `run.log`，日志也可单传。单份材料可用 `inspect "$RUN" --view evidence`。PMU 非零行数、流水活动通道数与日志丢点提示各有覆盖范围。区分零值、缺列与时段未采到。不同次执行的 PMU 与重放流水可互相参照，不能直接按时间戳拼接。

[逐块对照](blocks.md) · [区间与图表](intervals.md) · [已有报告的复用及原件交叠](collection.md#汇总与复用)。
