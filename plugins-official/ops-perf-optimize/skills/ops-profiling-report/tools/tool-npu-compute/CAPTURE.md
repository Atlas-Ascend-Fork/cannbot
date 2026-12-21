# 采集、导入与报告

`CAPTURE_SCRIPT`、`TOOL_SCRIPT` 取 `report_context.capture_script`、`report_context.tool_script`。采集 JSON 中的 `application_device` 是应用可见编号，`sections` 可选一项或两项，省略时取 `SourceCounter`。

```json
{"case_id":"<用例>","cwd":"<工作目录>","runner":["<单次调用的程序>","<参数>"],"application_device":0,"sections":["SourceCounter","Occupancy"]}
```

```bash
python "$CAPTURE_SCRIPT" capture --context "$REQUEST" --out "$NEW_DIR"   # 上板
python "$CAPTURE_SCRIPT" import --archive "$ARCHIVE" --out "$NEW_DIR"   # 已有 .npu-rep
python "$TOOL_SCRIPT" inspect --collection "$RAW"
python "$TOOL_SCRIPT" report --collection "$RAW" --case-id "$CASE" --context "$RECEIPT" --out "$CHILD"
```

采集或导入返回 `collection_root` 和 `receipt`，对应 `RAW` 和 `RECEIPT`，各步开销见收据的 `actions[].elapsed_s`。已有解包目录可省略 `--context`。多次调用用 `--launch <inspect 返回的相对目录>`，可用 `--section` 指定诊断项。子报告 `profile-report.json` 含各指标前五个 PC、时钟域和原件引用。完整字段见共享技能的 `references/advanced-sections.md`。

统计指令总量时查完整 `SourceCounter`，按 PC 与反汇编关联。Cache Line 指标为 NULL 的指令仍可能有 `active_threads`，按访存样本过滤会漏掉这些执行计数。

注册算子未捕获 launch 时检查 AscendCL 入口。SourceCounter 空表可查 ELF 的 `$t` 等映射符号，以及运行时名和 `_mix_aiv` 等实际函数后缀是否匹配。tiling key 不代表 PC。若另建保留符号的诊断版本，核对原版 `.text`、函数地址与大小、启动参数、输入及 golden，单列元数据差异。`identity` 可附 `{path,sha256}` 收据。
