# 工具能力与参数

`python scripts/prof.py tools` 读取[注册表](../profilers.json)，无需设备或 CANN。以下查询各自独立。路径相对本 Skill。

```bash
python scripts/prof.py tools msopprof --probe
python scripts/prof.py tools npu-compute --metric aic_mte2_ratio
python scripts/prof.py tools --context "$CTX"
python scripts/report_contract.py --prepare --context "$CTX" --out "$BIND"
```

- 分析需要 [npu-compute](../tools/tool-npu-compute/TOOL.md) 时，可按需加载上游 `tool-npu-compute` Skill，`tools.npu-compute.upstream_skill` 提供本地路径。`--metric` 读取上游指标目录，无需探测设备。
- `--probe` 查当前环境下的原生 CLI、预设和依赖，单个工具失败时其他结果仍可读。已注册、原生 CLI 可用、封装可采和本次采到的数据各有不同依据。例如 npu-compute 的 `native.sections` 列出当前 CLI 声明支持的选项，`diagnostic_sections` 列出专项支持项。即使版本相同，加载的 Python 包和预设也可能不同。
- `tools --context` 只解释配置。可以查看默认值、局部覆盖、未消费的键及继承差异，无需运行应用。看 `prepare_selected`、各工具的 `effective`、`source`、`unconsumed` 和 `would_inherit`。实际发布的计划以绑定为准。
- `--prepare` 按任务生成绑定。计时工具在指定 `application_device` 时额外探测[设备映射](device-context.md)。单个绑定中的 `report_context.tool_skill` 指向工具页，提供脚本时 `tool_script` 指向入口。多工具返回 `bindings` 列表，各自使用。静态编译专项沿用任务 context，绑定不含授权字段。

## 多工具配置

`--prepare` 的空 context `{}` 默认选 msopprof 和 msprof。旧式 `per_tool` 中，即使子对象为空，常规工具也用该对象**整组替换**公共参数。例如下例若省略 `per_tool_mode`，只有 msprof 得到设备 0。

```json
{"tools":["msprof","msopprof"],"application_device":0,"per_tool_mode":"inherit","per_tool":{"msopprof":{"launch_count":11}}}
```

`inherit` 只继承该工具支持的公共字段，局部的 0 和空列表也会覆盖，列表整体替换。兼容旧版的写法为 `{"tools":["msprof","msopprof"],"per_tool":{"msprof":{"application_device":0},"msopprof":{"application_device":0,"launch_count":11}}}`。默认模式下 `per_tool` 与 CLI 的 `--application-device` 互斥。启用 `inherit` 时两者可共用。

## 单项准备示例

| context | 用途 |
|---|---|
| `{"measurement":"kernel_timing","application_device":0}` | msopprof 计时，按报告原名 `report_op_name` 及可选 `occurrence` 选取 |
| `{"measurement":"invocation_timing","application_device":0}` | msprof 一次自然调用的目标 `kernels` 列表 |
| `{"tools":["npu-compute"]}` | 板上补充诊断，依赖共享技能的目录检查脚本 |
| `{"purpose":"simulation","target_soc":"Ascend950PR_9579"}` | 按目标型号选择单卡仿真器，950 及后续用 npusim，旧平台用 msopprof simulator |
| `{"tools":["npusim"]}` | NPUSim 用法和离线入口 |
| `{"tools":["compiler-report"],"user_requested_tools":["compiler-report"]}` | 用户明确要求的静态专项，单独准备无需设备。汇总接受 v3 专项报告，编译器原生 JSONL 版本独立 |

正式比较沿用同一采集协议。将应用可见的 `application_device` 解析出的[设备绑定](device-context.md)整组写入[采样计划](../../ops-perf-acceptance-criteria/references/profile-evidence.md#plan-schema-1)，按目标 PID 与原件核验。独立分析可直接使用各工具。采集时间与导出耗时另记在 `tool_elapsed_seconds`，恢复时无法确定则省略。

## 成本

`--prepare`、`--initialize` 的 CLI 回执包含 `timing`。多例在同一控制进程中可用 `device_lease.reserve([物理卡号], 日志路径)` 复用租约内的能力和设备探测，应用进程仍逐样本独立。工具秒数只算本次采集及解析，准备、设备等待、复读和总墙钟另列。缺少分段信息的旧报告不补估算值。

## 适配器

注册项见 `profilers.json`。计时使用 `adapter` 和 `measurement`，诊断使用 `kind=diagnostic` 和 `report_adapter`。母报告读取[公共字段](collection.md#公共字段)，可选 `invocation` 保存一次调用的 duration_us、statistic、records。

| 接口 | 用途 |
|---|---|
| `prepare` | 工具绑定与指导入口 |
| `validate_report`、`check_report_output` | 复核原件，保护原始目录 |
| `collect_attempt`、`recover_attempt` | 执行或恢复计时采样 |
| `validate_measurement`、`check_command`、`validate_failure`、`validate_publication` | 对照计划和命令核实测量结果 |
| `raw_sample`、`validate_screening` | 独立样本与探索用证据 |
