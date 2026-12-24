# msprof 选取与计时

`TOOL_SCRIPT` 指 [msprof_tools.py](../scripts/msprof_tools.py)。`env` 查帮助，`command --output "$OUT" -- "$APP"` 只生成 argv，默认 `--task-time=l0 --ai-core=off --ascendcl=off --sys-lp=off`。重复 `--option=--名=值` 或 context 的 `options` 会整组替换。

```bash
python "$TOOL_SCRIPT" inspect "$PROF" --launches
python "$TOOL_SCRIPT" report "$PROF" --case-id "$CASE" --identity "$ID_JSON" --out "$REPORT" --brief
python "$TOOL_SCRIPT" report "$PROF" --case-id "$CASE" --out "$NEW" \
    --pick run1/PROF_A 0 "$NAME_A" 0 --pick run2/PROF_B 0 "$NAME_B" 0
```

- `inspect` 读取 `op_summary*.csv` 和 `host/info.json`，默认返回原行，`--brief` 按采集、进程、设备和名称汇总。`--launches` 列出采集内的序号和精确名。按 `--name` 检索时可加 `--capture` 限定采集。
- `--pick` 依次取采集目录、设备号、完整 Op Name、组内序号，重复选取无需 JSON。也可用 `--identity` 传 JSON 文件路径或内联对象。
- 离线 `report` 省略选取条件时只展示明细，`{"kernels":"all"}` 汇总全部有计时的输入（每条均需有效）。也可按下例选择两份采集中的不同记录。`capture` 取含 host/info.json 的采集目录绝对路径或相对 `$PROF` 的路径，`device` 取原始编号。示例名称替换为 CSV 的完整 Op Name。

```json
{"kernels":[{"capture":"run1/PROF_A","device":0,"name":"A","occurrence":0},{"capture":"run2/PROF_B","device":0,"name":"B","occurrence":0}]}
```

- `occurrence` 按同一名称的开始时间从 0 计。省略 `capture`、`device` 沿用整个输入中的全局同名序号，添加更早的采集可能改变目标。跨采集、同一 PID 重用或同名重复时可用采集目录区分。
- `invocation.records` 只含所选行，`records` 包含本次输入的全部记录。`selection_summary` 列出所选 launch 数、耗时之和、采集数量、PID 和设备编号，`groups` 提供小计。跨来源的和仅表示各 kernel 耗时相加，不计间隙、未扣重叠。可选 `--conditions 文件` 和 [--reuse](../../../references/collection.md#汇总与复用)。

绑定报告用 `report "$PROF" --plan "$PLAN" --attempt "$ATTEMPT" --out "$REPORT"`。按[设备契约](../../../references/device-context.md)匹配物理设备和真实 PID，累加一次目标调用各 launch 的 Task Duration（µs）。自然缓存，无额外预热或清 L2。CSV 不提供额定与实时频率对，`frequency_policy=record_only`。计时脚本解析数值型 Stream/Task ID，含 N/A 的通信汇总可直接查原始表或 DB。
