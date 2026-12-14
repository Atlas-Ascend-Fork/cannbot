# 调用契约

调用方提供程序、argv/cwd、case/输入、源码/构建/加载身份、设备、环境、精度依据与输出目录。

正式采集先按[设备契约](device-context.md)用应用可见编号准备运行时绑定，将返回字段整组放入计划；物理卡号由解析器生成。采集、发布、screening 和恢复均检查同一绑定与目标 PID。没有绑定的原始报告仅用于诊断。

`report_contract.py --prepare` 返回单个工具绑定或 `bindings`，不是完整采样 plan。多个工具的 context 可用 `per_tool` 区分；未接入项不读取指导、不导入适配器。自动独立采样由调用方按已有[采集 plan schema](../../ops-perf-acceptance-criteria/references/profile-evidence.md#plan-schema-1)补齐身份、输入、设备/频率与采样安排。仅命令或 trace 诊断按子工具指导执行，不要求正式统计计划。

正式计时调用方在 context 中指定 `measurement`：`kernel_timing` 请求预热、清 L2 的逐 kernel 计时；`invocation_timing` 请求整次自然调用计时。准备器按注册表返回对应绑定，比较双方沿用同一协议。

准备产物是工具绑定，不是任务 context：`tools`、`per_tool`、`user_requested_tools` 属于调用方控制项，准备时读入但不回写。任务 context 由调用方撰写并持有，后续查询与汇总继续用同一个任务 context 文件，不要拿准备产物代替。`compiler-report` 这类 `on_user_request` 工具缺少 `user_requested_tools` 时，查询会以退出码 2 拒绝且不输出 JSON。

context 的 `tools` 选择已注册工具，例如 `{"tools":["msprof"],"application_device":0}`；省略则准备全部注册项。每版目标信息由工具解释：msopprof 使用 `report_op_name`（旧计划兼容 `kernel_name`）/ 可选 `occurrence`，msprof 使用 `kernels` 列表，见各自工具指导。

自动测量适配器是可选接口：

| 接口 | 责任 |
|---|---|
| `prepare(context)` | 检查能力，返回工具收据、协议与私有指导路径 |
| `validate_measurement(plan)` | 核对该工具的冻结测量协议 |
| `collect_attempt/recover_attempt` | 采集或恢复原有证据 |
| `check_command/validate_failure/validate_publication` | 核对实际命令、失败与原件；传入 plan |
| `raw_sample` | 提取一次目标调用的 kernel 设备耗时总和与进程标识 |
| `validate_screening/validate_report` | 复核专项报告与原始数据 |
| `verify_diagnostic(report, source)` | 静态工具可通过注册项 `report_adapter` 复核专项引用，返回校验范围、可交付字段和可读建议 |
| `verify_declared_audits(per_tool_context, children)` | 工具可检查本次 context 登记的故障审计是否已由该工具的专项交付，校验通过后发布母报告 |
| `check_report_output(report, out)` | 可选，由子工具检查输出目录是否落在受保护的采集原件范围内 |

工作流仍管理独立进程样本、重试、比较和最终验收；每个计划固定一个工具绑定。

母报告脚本接受一个或多个 `--report`，只消费公共报告字段；各原始格式由所选子工具复核。

子报告可提供经复核的 `invocation={duration_us,statistic,records}`，对应一个明确选中的调用；母报告分工具/协议展示调用总值和逐 launch 明细，不跨报告求和。直接采集成功的 attempt 用 `tool_elapsed_seconds` 记录启动工具到解析校验完成的实际用时；失败后恢复的完整成本未知时省略此字段。
