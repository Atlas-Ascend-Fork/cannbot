# msopprof 选取与计时

`TOOL` 指 [msopprof_tools.py](../scripts/msopprof_tools.py)。短名可检索候选。单一目标组可只用 `--occurrence`，若加 `--op-name` 则用完整 `Op Name`。已有独立 CSV 可直接传文件，避免扫描其他 CSV。

```bash
python "$TOOL" inspect "$DIR" --launches --name Add
python "$TOOL" inspect "$CSV" --brief
```

离线生成专项可任选一种定位方式，输出放在采集目录外。以下两条分别展示单文件第 2 行、同组第 3 次执行。

```bash
python "$TOOL" report "$CSV" --line 2 --case-id "$ID" --out "$BY_ROW"
python "$TOOL" report "$DIR" --occurrence 2 --case-id "$ID" --out "$BY_ORDER"
```

- CSV 第 1 行为表头。用目录时可加 `--basic-info "$CSV" --line 2`。已知文件和行号可省略 `--op-name`，传入时精确匹配，如 `Add_FLOAT16_high_performance_9`。离线 `--identity` 仅附元数据，选行由 CLI 参数决定。已有报告可选 [--reuse](../../../references/collection.md#汇总与复用)。
- `--occurrence` 从 0 开始，同一 CSV 按行序，同一符号的多份 CSV 按父目录数字序号及行序。目录 0 至 10 各一条时，2 对应目录 2。跨来源可加 `--capture` 限定采集或 `--device` 限定报告原始编号。原始数组下标未必等于执行序号。跨符号或顺序不明可查 `inspect --launches`。
- 原生采集的 `--kernel-name` 对应 `protocol.kernel_filter`，按运行时符号匹配。新版 [--kernel-id](cli.md#输入和范围) 的匹配编号从 **1** 开始。原生预热默认值见 `--help`。计时适配器默认 BasicInfo、kernel replay、预热 3、采 1 次。可用 `env` 查 CLI，`command --output "$OUT" -- ./app` 只生成 argv，额外选项用 `--option=--name=value` 或 context 的 `extra_options`。
- [正式报告](../../../references/device-context.md)用 `report "$DIR" --plan "$PLAN" --attempt "$ATTEMPT" --out "$OUT"`。计划中的 `report_op_name` 和可选 `block_dim,mix_block_dim` 过滤后再按 `occurrence` 选取。已隔离的唯一 launch 可用 `{"kernels":"all"}`。
