# msprof 采集与导出

`msprof --help`（`-h`）按[版本、设备和构建](https://gitcode.com/cann/runtime/blob/master/src/dfx/msprof/collector/dvvp/msprofbin/src/input_parser.cpp)显示参数。版本见 `$ASCEND_HOME_PATH/share/info/msprof/version.info`。下表开关取 `on/off`，未标注默认值的开关默认关。多值用英文逗号分隔。采集结果在 `PROF_*/`，诊断见 `mindstudio_profiler_log/`。

## 采集方式

| 场景 | 原生参数与条件 |
|---|---|
| [应用](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/general_collect_commands.md) | `msprof [选项] 程序 参数…`。旧 `--application="程序 参数…"`。`--environment="K=V;K2=V2"` 传环境。应用已用 aclprofInit/Start 时只能选一种采集配置。 |
| 落盘 | `--output=目录` 默认当前目录，旧 application 默认程序目录。`--storage-limit=200MB` 范围 200–4294967295 MB，达限会淘汰旧文件。`--type=text` 默认 JSON、CSV、DB，`db` 仅数据库，支持 `all` 的版本可一次全导。 |
| [延迟](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/delayed_mode.md) | `--delay=秒 --duration=秒` 各 1–4294967295，省略则立即开始或随应用结束。只用于应用，与动态模式互斥。 |
| [动态](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/dynamically.md) | `--dynamic=on` 加应用直接拉起，或目标进程以 `PROFILING_MODE=dynamic` 启动后用 `--dynamic=on --pid=PID列表` 挂接。交互 `start / stop / quit`，每进程每段一份。 |
| [系统](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/processorai_accelerator_system_data.md) | 无应用时传 `--sys-devices=all` 或设备 ID 列表及 `--sys-period=秒`（1–2592000）。同设备仅一个系统采集，A3/950/960 共享 OS 的设备同时采 CPU/进程信息选其一。带应用时这两个参数无效。 |

## 应用与核

| [AI 任务](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/ai_runtime_profile_data.md) | 可见数据 |
|---|---|
| `--task-time` | `l0` 下发、执行，`l1`（默认 `on`）加基本信息、集合通信，`l2` 加属性，`l3` 试用 PyPTO，`off` 关。仅 l0 可用 `--aicore-shape=on` 补 shape。部分版本另有 `--task-trace`。旧 `--model-execution`、`--hccl` 由 task-time 接替。 |
| `--ascendcl`（默认开）、`--runtime-api`、`--ge-api=off/l0/l1` | ACL、Runtime、动态 Shape 的 GE 调度（关/主要/详细）。`--task-tsfw` 为 TS 管理，`--aicpu` 为 AI CPU 算子明细，`--task-memory` 为算子内存生命周期。 |
| `--ai-core`、`--aic-mode`、`--aic-freq` | 应用 l1/l2/l3 默认开，l0/off 默认关。`task-based` 按任务（应用默认），`sample-based` 按时间（系统默认，1–100 Hz，默认 100）。任务 PMU 明细选 l1 和 task-based。 |
| `--aic-metrics` | 开启 ai-core 后选 [指标组](data.md#核指标) 之一。`Custom:0x49,0x8` 用十或十六进制事件号，上限 0x7fffffff，950/960 最多 10 个、下限 0，其他平台通常 8 个、下限 1。无对应事件可返回 0。 |
| 独立 AIV 平台 | `--ai-vector-core`（默认开）、`--aiv-mode`、`--aiv-freq` 与 AIC 同模式和频率。`--aiv-metrics` 默认 PipeUtilization，可选 ArithmeticUtilization、Memory、MemoryL0、MemoryUB、ResourceConflictRatio。 |
| `--task-block` | 950/960 的 Block 级数据。`all` 依版本，960 需 `--optype=操作类型列表`，流首个算子有额外调度开销。 |
| [`--instr-profiling=on`](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/processorai_accelerator_system_data.md#instr-profiling) | 仅单算子应用，需传入程序。A2/A3 的 AIC/AIV 带宽和时延可调 `--instr-profiling-freq` 为 300–30000 cycle（默认 1000）。950/960 不用该频率参数。部分版本提示将废弃，先查帮助。跨子核流水和异常末段见 [BIU](data.md#biu)。 |
| `--l2`、`--npu-events` | L2、TLB 计数，均无清缓存效果。aclgraph 执行阶段再开启可能无效，960 软件采集影响计时。[SoC 事件](https://gitcode.com/cann/runtime/blob/master/src/dfx/msprof/collector/dvvp/common/validation/param_validation.cpp)按组 `'MATA:0x…;SMMU:0x…;NOC:0x…'`，组内逗号分隔。MATA/HA、SMMU、NOC 各至多 8/8/4 项，事件号上限 0xff/0x808/0x3f，按平台支持，显式开 l2 可覆盖自定义值。 |
| [打点](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/msproftx_data.md) | 已埋点应用用 `--msproftx=on` 取 MSTX/msproftx。`--mstx-domain-include=域名列表` 或 `--mstx-domain-exclude=域名列表` 二选一，`default` 为默认域，不筛则全取。 |

## 系统与 Host

| 设备采集开关 | 频率选项，单位 Hz（默认值） | 维度 |
|---|---|---|
| `--sys-hardware-mem` | `--sys-hardware-mem-freq` 1–100 (50)，950/960 的 QoS、SoC 至 10000 | DDR/HBM、LLC、组件内存、QoS、SoC、加速器。`--llc-profiling=read/write` 默认 read，`--sys-mem-serviceflow=服务流名称列表` 选 QoS 流。 |
| `--sys-cpu-profiling` | `--sys-cpu-freq` 1–50 (50) | AI/Ctrl/TS CPU 函数与 PMU |
| `--sys-profiling`、`--sys-pid-profiling` | `--sys-sampling-freq`、`--sys-pid-sampling-freq` 各 1–10 (10) | 系统、进程 CPU 与内存。EP 整网推理带应用时 LLC 和系统项可能缺失，CPU 热点可能仅 TS。 |
| `--sys-io-profiling` | `--sys-io-sampling-freq` 1–100 (100) | NIC、RoCE、MAC 或 950/960 的 UB 端口带宽 |
| `--sys-interconnection-profiling` | `--sys-interconnection-freq` 1–50 (50) | HCCS、PCIe、片间、SIO、CCU、UB，随平台变化 |
| `--dvpp-profiling` | `--dvpp-freq` 1–100 (50) | 视频处理，960 不支持 |
| `--sys-lp`（默认开） | `--sys-lp-freq` 1–100 (100) | 950/960 低功耗信息 |

[Host](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/msprof_cmd/host_system_data.md) 可随应用或系统采集。

- `--host-sys=cpu,mem,disk,network,osrt,numa,threads-sync,cache` 按需选，用应用或 `--host-sys-pid=PID`。应用模式忽略指定 PID。disk 依赖 iotop，osrt 依赖 perf/ltrace，网络为系统级。后两项随版本。
- `--host-sys-usage=cpu,mem` 取系统及进程，可用上述 PID 限定，`--host-sys-usage-freq` 1–50 Hz，默认 50。
- `--ftrace=sched/sched_switch,irq/irq_handler_entry` 取调度、中断。`--ftrace-period` 0–86400 秒（默认 0 跟随采集），`--ftrace-bufsize` 1024–4194304 KB/CPU（默认 4096）。依赖 tracefs 和相应权限，每节点一个采集器。
- `--event-sample=none/system-wide` 默认 none，设 `--cpu-core-events=事件名列表` 或 `--os-events=事件名列表` 自动开启，合计去重 ≤32。`--event-sampling-interval` 1–3600000 ms，默认 100。按在线 CPU 汇总所有进程，不受 PID 限制，需 perf 计数权限。
- `msprof --cpu-core-events=help` 查本机硬件事件，如 `cycles,instructions,cache-misses`。`msprof --os-events=help` 查软件事件 `page-faults,minor-faults,major-faults,context-switches,cpu-migrations,alignment-faults,emulation-faults,task-clock,cpu-clock`。

## 离线与扩展

`msprof --output="$PROF"` 配下列动作，PROF 可为采集目录或其父目录，通信分析用单目录。`--python-path=解释器` 可选解析环境（Python ≥3.7.5，兼容性随包）。

| [动作](https://gitcode.com/Ascend/msprof/blob/master/docs/zh/user_guide/msprof_parsing_instruct.md) | 参数与结果 |
|---|---|
| `--parse=on`、`--query=on` | 前者解析原件，后者查已解析的设备、Rank、模型、迭代数及最慢 5 次迭代。 |
| `--export=on` | 可直接从原件导出。`--type=text` 支持 `--summary-format=csv/json`（默认 csv）和 `--reports=配置文件`。`db` 仅配输出目录。`--model-id`、`--iteration-id` 成对传正整数按 Graph 过滤，不传取全量。单算子及纯系统无此过滤。A2/A3 MindSpore ≥2.3 的模型号 4294967295 表示按 Step。 |
| `--analyze=on` | `--rule=communication,communication_matrix` 可只选一项，默认两项。`--type=text` 产出 `analyze/communication*.json` 和 [通信库](database.md#通信分析)，`db` 仅通信库。 |
| `--clear=on` | 导出或分析后删除中间 sqlite，默认保留。 |

[扩展接口](https://gitcode.com/Ascend/msprof/blob/master/docs/zh/user_guide/extended_functions.md)位于 `$ASCEND_HOME_PATH/tools/profiler/profiler_tool/analysis`。`msconfig/reports_sample_config.json` 列出本版 `json_process/csv_process/db_process` 下全部可选名称，复制后按布尔值筛选，缺项可不导出。`msconfig/msprof_slice.json` 的 `slice_switch=on` 可分片大时间线，`slice_file_size(MB)` ≥200、`strategy` 0 少分片或 1 快速打开。

- `python3 interface/get_msprof_info.py -dir 目录` 查 host、device_ID 或集群父目录的设备、版本、模型、迭代，集群写 `query/cluster_info.json`。
- `python3 msprof/msprof.py 子命令 -dir 目录`（`--collection-dir` 同义）。`import [--cluster]` 重建解析数据，集群指定父目录。`query` 接 `--id`（设备或 Rank）、`--model-id`、`--iteration-id` 和 `--data-type` 0–10，依次为集群、迭代、计算量、数据准备、并行建议、并行度、慢卡慢链路、矩阵、Host、通信关键路径、矩阵关键路径。
- `export timeline/summary/db/all` 选一种。非 db 可带模型与迭代、`--iteration-count` 1–5、`-reports 文件`、`--clear`。summary 用 `--format csv/json`，all 固定 CSV。`analyze --rule 规则`（`-r`）可带 `--type text/db` 和 `--clear`。

[应用内采集](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/other_method/other_method.md)可用 ACL 的 `aclprofInit/CreateConfig/SetConfig/Start/Stop/DestroyConfig/Finalize`，`aclprofModelSubscribe/ModelUnSubscribe` 订阅算子，`Mark/Push/Pop/RangeStart/RangeStop` 打点。也可用 GE 的 `aclgrphProf*` 或 `ge.exec.profilingMode/profilingOptions`，aclInit 读取的 `acl.json` 用 `profiler.switch=on`。TensorFlow 用 `PROFILING_MODE=true` 和 [PROFILING_OPTIONS](https://gitcode.com/cann/oam-tools/blob/master/docs/zh/user_guide/profiling/appendices/profiling_options_parameter.md) JSON，含 `training_trace/task_trace`、`fp_point/bp_point` 起止算子等。

## 工作流计时

`TOOL_SCRIPT` 取 `report_context.tool_script`。`env` 查帮助，`command --output "$OUT" -- "$APP"` 只生成 argv，默认 `--task-time=l0 --ai-core=off --ascendcl=off --sys-lp=off`。重复 `--option=--名=值` 或 context 的 `options` 会整组替换。

`inspect "$PROF" --brief` 读 `op_summary*.csv` 与 `host/info.json`，去掉 `--brief` 看 `records[].raw` 全列。`report "$PROF" --case-id "$CASE" --out "$REPORT"` 可加 `--conditions 文件`、`--identity 文件`。例如 `{"kernels":[{"name":"A","occurrence":0},{"name":"B"},{"name":"A","occurrence":1}]}` 按 Op Name 精确选取，同名按开始时间从 0 计。隔离好的一次调用可用 `{"kernels":"all"}`，省略 identity 只展示明细。

绑定报告用 `report "$PROF" --plan "$PLAN" --attempt "$ATTEMPT" --out "$REPORT"`。按[设备契约](../../../references/device-context.md)匹配物理设备和真实 PID，累加一次目标调用各 launch 的 Task Duration（µs）。自然缓存，无额外预热或清 L2。CSV 不提供额定与实时频率对，`frequency_policy=record_only`。计时脚本解析数值型 Stream/Task ID，含 N/A 的通信汇总可直接查原始表或 DB。
