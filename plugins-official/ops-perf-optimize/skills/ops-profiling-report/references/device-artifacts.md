# 逐核阶段打点

`show_kernel_debug_data` 导出的 `time_stamp_core_*.csv` 含 `打点标识,Cycle,Cycle间隔,PC指针`。可传目录或单文件，用源码中 `AscendC::PrintTimeStamp` 的 ID 查各段。

```bash
python scripts/prof.py inspect "$CSV_DIR" --view markers --table
python scripts/prof.py inspect "$CSV_DIR" --pair 65577 65578 --table
```

- `--pair START_ID END_ID` 的 `delta` 是同文件、同核、同次调用的终点 Cycle 减起点 Cycle。CSV 的 `Cycle间隔` 相对上行，首行从 0 起算，中间可能夹有框架打点。
- `TIME_STAMP_WRAP_FIRST` 划分调用，迭代号按起点顺序推断。缺失或歧义见 `issues`。按 `--core` 筛核，`--limit` 只限预览，统计覆盖入选的有效配对。去掉 `--table` 可查原始 PC、行号及详情。
- 打点有插桩开销，终点处异步流水可能尚未完成。正式耗时仍用设备计时。

## 从 dump 导出

已有 dump 时，`show_kernel_debug_data "$DUMP" "$OUT"` 接受 bin 文件或目录和可写输出目录。`prof.py` 只读 CSV，不执行转换。

含 `AscendC::PrintTimeStamp` 的诊断程序可通过 `aclInit` 的 `dump.dump_kernel_data` 选择 `timestamp`，用 `dump.dump_path` 指定输出位置。也可核对当前环境的 `ASCEND_DUMP_PATH`、`ASCEND_WORK_PATH` 及实际落盘目录。新增标记涉及诊断副本编译和单独运行。

[设备 ELF 与 PC 定位](../tools/tool-npu-objdump/TOOL.md) · [流水与残片](pipeline-metrics.md)
