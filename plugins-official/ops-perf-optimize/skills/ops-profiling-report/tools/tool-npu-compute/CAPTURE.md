# 采集、导入与报告

`CAPTURE_SCRIPT` 指 [capture.py](scripts/capture.py)，`TOOL_SCRIPT` 指 [npu_compute_tools.py](scripts/npu_compute_tools.py)。也可取绑定中的 `report_context.capture_script` 和 `report_context.tool_script`。

## 按原生采集项选择

`npu-compute --list-sections` 和 `--list-sets` 分别列出本机采集项和预设。大用例插桩或流水采集可能耗时很长、耗尽内存或磁盘，可用同路径小样估算开销。

`native` 采集并解包到新目录，记录收据。可重复传 `--section`，`--application-device` 默认为 0。kernel 重放使用 `--cache-control none`，Communication 单独用 application 重放。

```bash
python "$CAPTURE_SCRIPT" native --section PipeUtilization --section PmSampling --out "$NEW" -- ./app
```

## 补充专项

`capture` 支持 SourceCounter、Occupancy，固定 `--cache-control none`。采集 JSON 中的 `application_device` 是应用可见编号，`sections` 可选一项或两项，省略时取 `SourceCounter`。

```json
{"case_id":"<用例>","cwd":"<工作目录>","runner":["<单次调用的程序>","<参数>"],"application_device":0,"sections":["SourceCounter","Occupancy"]}
```

```bash
python "$CAPTURE_SCRIPT" capture --context "$REQUEST" --out "$NEW_DIR"   # 上板
python "$CAPTURE_SCRIPT" import --archive "$ARCHIVE" --out "$NEW_DIR"   # 已有 npu-compute 报告
python "$TOOL_SCRIPT" inspect --collection "$RAW"
python "$TOOL_SCRIPT" report --collection "$RAW" --case-id "$CASE" --context "$RECEIPT" --out "$CHILD"
```

仅导入文件时来源保持 Unknown。提供匹配的原始板上采集收据 `--capture-receipt "$ORIGINAL"` 可核验来源。采集或导入返回 `collection_root` 和 `receipt`，对应 `RAW` 和 `RECEIPT`，各步开销见收据的 `actions[].elapsed_s`。已有解包目录可省略 `--context`。多次调用用 `--launch <inspect 返回的相对目录>`，可用 `--section` 指定诊断项。子报告 `profile-report.json` 含各指标前五个 PC、时钟域和原件引用。完整字段见共享技能的 `references/advanced-sections.md`。

统计指令总量时查完整 `SourceCounter`，按 PC 与反汇编关联。Cache Line 指标为 NULL 的指令仍可能有 `active_threads`，按访存样本过滤会漏掉这些执行计数。

注册算子未捕获 launch 时检查 AscendCL 入口。SourceCounter 空表可查 ELF 的 `$t` 等映射符号，以及运行时名和 `_mix_aiv` 等实际函数后缀是否匹配。tiling key 不代表 PC。若另建保留符号的诊断版本，核对原版 `.text`、函数地址与大小、启动参数、输入及 golden，单列元数据差异。`identity` 可附 `{path,sha256}` 收据。
