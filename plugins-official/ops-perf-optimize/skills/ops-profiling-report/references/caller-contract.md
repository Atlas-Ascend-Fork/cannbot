# 调用接口

`report_contract.py --prepare` 从 JSON context 生成工具绑定。返回值中的 `report_context.tool_skill` 给出用法，`tool_script` 给出脚本入口。多工具返回 `bindings` 列表，可用 `per_tool` 分别传参。

| context | 用途 |
|---|---|
| `{"measurement":"kernel_timing","application_device":0}` | msopprof 单 kernel 计时，按报告原名 `report_op_name` 及可选 `occurrence` 选取 |
| `{"measurement":"invocation_timing","application_device":0}` | msprof 一次调用的目标 `kernels` 列表 |
| `{"tools":["npu-compute"]}` | 补充诊断，按需加载 |
| `{"purpose":"simulation","target_soc":"Ascend950PR_9579"}` | 按目标型号选择单卡仿真器，950 及后续只用 npusim，旧平台用 msopprof simulator |
| `{"tools":["npusim"]}` | 直接读取 npusim 用法和离线入口 |
| `{"tools":["compiler-report"],"user_requested_tools":["compiler-report"]}` | 用户明确要求的静态专项，单独准备无需设备。仅接受 v3 专项报告，编译器原生 JSONL 版本独立。 |
| `{}` | 探测默认计时工具 |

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
