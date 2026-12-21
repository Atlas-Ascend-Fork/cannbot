# msprof 结果速查

[官方字段](https://gitcode.com/Ascend/msprof/blob/master/docs/zh/user_guide/profile_data_file_references.md)在 `PROF_*/mindstudio_profiler_output/`。下表省略 CSV 的 `_时间戳.csv` 与公共 `Device_id`。`{a,b}` 表示同类字段，单位随列名，缺列或 N/A 表示未提供。不同平台可用项见[采集参数](cli.md)，具体版本可直接读取表头。

## Timeline

`msprof_*.json` 用 MindStudio Insight 或 Chrome Trace 打开。`name ph pid tid ts dur args` 中 ts/dur 为 µs，轨道 pid 与 `host/info.json.pid` 的实际进程号可不同。`async_npu / async_task_queue / MsTx / HostToDevice / fwdbwd` 分别连接应用下发、入出队、打点、CANN 到设备、前反向。

| 层级 | 可读字段与粒度 |
|---|---|
| 应用、CANN、OS Runtime | API、节点、系统调用、线程锁的 Title、Start、Wall Duration、Self Time、Mode、level。`connection_id` 关联下发。 |
| Ascend Hardware | 每流任务的 Model Id、Task Type、Stream Id/Physic Stream Id、Task Id、Batch Id、Subtask Id、Receive/Start/End Time。拷贝另有 `size(B) bandwidth(GB/s) operation`。950 SIMT 的 `Grid Dim / Block Dim` 分别为线程块数与每块线程数。 |
| [Block Detail](https://gitcode.com/Ascend/msprof/blob/master/analysis/csrc/application/timeline/block_detail_assembler.cpp) | `--task-block`，任务内 AIC/AIV 各取最早和最晚启动的 block，含流、任务、批次、子任务与 Core Id。 |
| [Biu Perf](data.md#biu) | Chip6 单算子应用的 SU、VEC、CUBE、MTE1/2/3、FIXP 活动区间与打点。无逐 PC 或逐 Warp 指令时序。 |
| V6.2 任务 | `Write Latency(ns)` 缺计数时可为 0。`AIC/AIV Preprocessing Stage(ns)` 取最早有效 PMU block 的 fake_end_time 与任务开始之差，`ComputeExecution Stage(ns)` 取余下时间。 |
| Communication、Overlap Analysis | 通信域、Plane ID、rank_size、data_type、alg_type、count、relay、retry。小任务看 notify id、stream/task id、src/dst rank、transport/link/RDMA type、size(Byte)、bandwidth(GB/s)。区间分 Communication、Communication(Not Overlapped)、Computing、Free。 |
| MC²、CCU、DPU、Fusion Task | 融合计算与通信流的 StartServer、TaskWaitRequest、TaskOrchestration、TaskLaunch、TaskExecute、Finalize。CCU/DPU 可带 Thread Id、AI CPU Device/Task Id、Plane Id 等。Fusion 有 `task_id acc_id task_type fusion_task_type`。 |
| Step Trace | 迭代、前反向、Iteration Refresh、Data_aug Bound、Reduce、GetNext 起止，Iteration Time(ns)、GetNext Time(ns)。 |
| AI Core Freq、低功耗 | 变频点（软件监测可滞后 0–1 ms），Aicore Voltage(mV)、Bus Voltage(mV)。 |

## BIU

对照 Cube 和 Vector 的活跃时段前，确认本机支持 [`--instr-profiling=on`](cli.md#应用与核)。在应用内隔离一次目标调用，以 `msprof --task-time=l1 --instr-profiling=on --output="$OUT" "$APP" [参数]` 采集，按以下步骤检查 Chip6 数据。

1. 在 `msprof_*.json` 找 `process_name` 为 [Biu Perf][biu-view] 的 `pid`，按同一 `pid` 的 `thread_name`（如 `Group0-aic`、`Group0-aiv0`、`Group0-aiv1`）关联 `tid`。结合 `args` 的 `Core Type`、`Block Id` 及任务时间窗核对归属。950 的 [runtime][biu-groups] 按平台选 3 或 6 组，组号不能直接当作物理核号或逻辑 block。
2. [解析器][biu-clock]用四段起始记录还原设备计数器 `syscnt` 和 Block Id，再按 HWTS 与 AI Core 频率换算周期。仅在同次、同卡、同一目标任务且起始记录有效时，按同一时钟比较组内 Cube 和 Vector 的 `[ts, ts+dur)` 交集。不要将各轨分别归零，也不能与 [msopprof 的独立通道时间](../../tool-msopprof/references/results.md#上板流水)拼接。
3. 只统计 `ph=X`、`dur>0` 的闭合活动区间。`Checkpoint Info` 只作标记。若 JSON 中活动时长为零，查中间库 `device_*/sqlite/biu_perf.db` 的 `BiuInstrStatus.timestamp,duration`（单位 syscnt）。按组和子核检查 `OriBiuData` 最后一个 `ctrl_type=15` 的 `events`，仍为忙的末段未闭合。

缺轨、Block Id 为初始占位值 65535 或日志有 `less than 4 timestamp chunks` 时，核对 `instr.biu_perf_group*` 原件、采集日志及可用的 `prof_collect.info` 丢数记录。超时后在副本上重新导出只能用于排障。

950 末段可能异常长。先核对任务边界，异常时另用 [msopprof PipeTimeline](../../tool-msopprof/references/cli.md#上板流水) 检查各子核内部重叠，跨子核时序暂记未知。960 的软件采集开销会计入 Task Duration。正式计时关闭该开关。

[biu-view]: https://gitcode.com/Ascend/msprof/blob/8f9bc1e966e0b04e993204ed8ea04ece21f6e3a9/analysis/viewer/biu_perf/biu_perf_chip6_viewer.py#L40
[biu-clock]: https://gitcode.com/Ascend/msprof/blob/8f9bc1e966e0b04e993204ed8ea04ece21f6e3a9/analysis/msparser/biu_perf/biu_perf_chip6_parser.py#L161
[biu-groups]: https://gitcode.com/cann/runtime/blob/b523035a08ef573b6bc476c8ab2a34733ba069a4/src/dfx/msprof/collector/dvvp/profimpl/collect/job_wrapper/src/prof_biu_perf_job.cpp#L92

## 任务和聚合

| 文件 | 各行粒度与字段 |
|---|---|
| `op_summary` | 每算子任务的 Model Name/ID、Infer ID、Task ID、Stream ID、Context ID、Op Name、OP Type、OP State、Task Type、Task Start Time(us)、Task Duration(us)、Task Wait Time(us)、Block Num、Mix Block Num、HF32 Eligible、Input/Output Shapes、Data Types、Formats。Duration 含设备调度、执行、结束响应，Wait 是前任务结束至本任务开始的间隔。l0 下类型、形状等可缺失或置默认。通信汇总的 Task/Stream ID 可为 N/A。 |
| `task_time` | 每次调度的 `kernel_name kernel_type stream_id task_id task_start(us) task_stop(us) task_time(us)`。用设备、流、任务、开始时刻关联同次导出的 op_summary，保留时间小数位。 |
| `op_statistic`、`communication_statistic` | 按 OP Type 统计 Count、Total/Avg/Min/Max Time(us)、Ratio(%)，前者另分 Model Name、Core Type。 |
| `api_statistic`、`os_runtime_statistic` | Level、API Name 或 Process ID、Thread ID、Name、Time(%)。共有 Time(us)、Count、Avg/Min/Max(us)，API 另有 Variance。 |
| `msprof_tx` | 线程打点 `pid tid category event_type payload_type payload_value Start_time(us) End_time(us) message_type message domain mark_id`，可有 Device Start_time(us)、Device End_time(us)。另见 `msprof_tx_*.json`。 |
| `step_trace` | Model ID、Iteration ID、FP Start、BP End、Iteration End、Iteration Time、FP to BP Time、Iteration Refresh、Data Aug Bound、Reduce Start/Duration（µs）。 |
| `dp`、`aicpu_mi` | 数据增强 Timestamp(us)、Action、Source、Cached Buffer Size。队列 Node Name、Start/End Time(us)、Queue Size。 |
| `aicpu` | Timestamp(us)、Node、Stream ID、Task ID、`{Compute,Memcpy,Task,Dispatch,Total}_time(us)`。 |

## 核指标

`--task-time=l1 --ai-core=on --aic-mode=task-based --aic-metrics=组名` 读 `op_summary`。`aicore_time(us) / aiv_time(us)` 为各 Block 同时等长执行的估算，`total_cycles` 或 `aic_total_cycles / aiv_total_cycles` 累加各 Block。`sample-based` 看 `ai_core_utilization / ai_vector_core_utilization` 的 Core ID、Average、utilization(%) 及按组指标，细分时序见 [SAMPLE_PMU_TIMELINE](database.md)。字段前缀按产品可能是 `aic_`、`aiv_` 或空。

| 组名 | 字段与口径 |
|---|---|
| `PipeUtilization`（通常默认） | `{vec,mac,scalar,mte1,mte2,mte3,fixpipe}_{time(us),ratio}`、`icache_miss_rate`、`memory_bound`（mte2_ratio / max(mac_ratio, vec_ratio)）、`cube_utilization(%)`。ratio 为周期占比，流水可重叠。 |
| `ArithmeticUtilization` | `mac_{fp16,int8}_ratio vec_{fp32,fp16,int32,misc}_ratio cube_fops vector_fops`。fops 为运算量，950 文档仅列 AIC 的 MAC 占比、cube_fops 有效。 |
| `Memory`、`MemoryL0` | `{ub,l1,l2,main_mem}_{read,write}_bw`、`{l0a,l0b,l0c}_{read,write}_bw`、`l0c_{read,write}_bw_cube`，GB/s。950 不支持这里的 l2 带宽及 Vector 写 L0C。 |
| `MemoryUB` | `ub_{read,write}_bw_{vector,scalar}`，950 另有 `ub_fixp2ub_write_bw`（GB/s）。 |
| `ResourceConflictRatio` | `vec_{bankgroup,bank,resc}_cflt_ratio` 各冲突占周期比，950 无 bankgroup 列。 |
| `L2Cache` | 950 的 `{read,write}_local_l2_{hit,miss,victim}` 次数，其他支持产品的 `write_cache_{hit,miss_allocate} r*_read_cache_{hit,miss_allocate}`。命中率为命中次数除以命中与未命中之和。 |
| `MemoryAccess`（A2/A3） | `{read,write}_main_memory_datas(KB) {GM_to_L1,L0C_to_L1,L0C_to_GM,GM_to_UB,UB_to_GM}_datas(KB)`。 |
| `PipelineExecuteUtilization`（200I/500 A2 推理） | `{vec,mac,scalar,mte1,mte2,mte3,fixpipe}_exe_{time(us),ratio} memory_bound cube_utilization(%)`。 |
| `Custom` | 各自定义 PMU 事件原始值，含义由设备事件定义决定。 |

## 内存和互连

| 文件或时间线 | 字段与单位 |
|---|---|
| `memory_record / npu_module_mem / npu_mem` | 组件 Component、Timestamp(us)、Total Reserved(KB)、Device，前者另有 Total Allocated(KB)。进程/设备占用 `event ddr(KB) hbm(KB) memory(KB) timestamp(us)`。 |
| `operator_memory` | Name、Device、Size(KB)、Allocation Time(us)、Duration(us)、Allocation/Release Total Allocated/Reserved(KB)。 |
| `static_op_mem / fusion_op` | 静态图 Model Name、Op Name、Graph ID、Node Index Start/End、Size(KB)。融合 Model Name/ID、Fusion Op、Original Ops、Memory Input/Output/Weight/Workspace/Total(KB)。 |
| `l2_cache / soc_pmu / page_fault` | Stream Id、Task Id、Op Name，分别看 Hit Rate、Victim Rate，TLB Hit/Miss Rate，Page Fault Num。 |
| `ddr / hbm / llc_read_write` | 每单元 Metric、Read/Write(MB/s)。LLC 按 Mode、Task 看 Hit Rate(%)、Throughput(MB/s)。 |
| Acc PMU、Stars Soc Info、Stars Chip Trans | `read_bandwidth write_bandwidth read_ost write_ost` 带宽与并发等级，L2 Buffer/Mata Bw Level，PA Link Rx/Tx、PCIE Read/Write Bandwidth。 |
| QoS、SIO、`hccs / pcie` | QoS 服务流，SIO 通道 `{dat,req,rsp,snp}_{rx,tx}`，HCCS Rx/Tx 按 Mode 取 Min/Max/Average，PCIe 按 Mode 取 Min/Max/Avg（post/nonpost/cpl 为 MB/s，Tx nonpost_latency 为 µs）。 |
| `nic / roce` | Timestamp(us)、funcId、Bandwidth(MB/s)、Rx/Tx Bandwidth efficiency(%)、`{rx,tx}Packet/s`、Error/Dropped rate(%)。 |
| `ub / ccu_channel` | 互连端口 PortId、TimeStamp(µs)、UBRxPortBandWidth/UBTxPortBandWidth(MB/s)。CCU 的 Channel Id、Timestamp(us)、Max/Min/Avg Bandwidth(MB/s)。 |
| `ccu_mission` | Stream ID、Task Id、Instruction ID、Instruction Start Time(us)、Instruction Duration(us)、Notify Instruction ID、Notify Rank ID、Notify Duration(us)。V6.2 另见 [loopgroup、setckb 和通道延迟](https://gitcode.com/Ascend/msprof/blob/master/analysis/msconfig/msprof_export_data_config.py)。 |
| `dvpp` | Dvpp Id、Engine Type、Engine ID、All Time(us)、All Frame、All Utilization(%)。 |

## 系统

| 文件 | 字段与单位 |
|---|---|
| `ai_cpu_top_function / ctrl_cpu_top_function / ts_cpu_top_function` | Function、Module（TS 可缺）、Cycles、Cycles(%)。 |
| `ai_cpu_pmu_events / ctrl_cpu_pmu_events / ts_cpu_pmu_events` | Event、Name、Count。 |
| `cpu_usage / process_cpu_usage` | Host 或设备的 Cpu Type、User/Sys/IoWait/Irq/Soft/Idle(%)，或 PID、Name、CPU(%)。 |
| `sys_mem / process_mem` | Memory Total/Free、Buffers、Cached、Share Memory、Commit Limit、Committed AS (kB)，Huge Pages Total/Free (pages)。进程 PID、Name、Size/Resident/Shared (pages)。 |
| `host_cpu_usage / host_mem_usage` | Total/Occupied/Recommend Cpu Numbers，Total/Peak Used/Recommend Memory(KB)。时间线按 CPU 看 usage、CPU Freq、Memory Usage。 |
| `host_disk_usage / host_network_usage` | Peak/Recommend Disk Read/Write(KB/s)，Netcard Speed、Peak Used Speed、Recommend Speed(KB/s)。 |
| `PLATFORM_*/platform.db / metrics.csv` | NUMA 本地、远程与总读带宽等 `ts value name`。调度、中断、Host 计数器见 [DB](database.md#host)。 |

[官方案例](https://gitcode.com/Ascend/msprof/blob/master/docs/zh/best_practices/README.md)覆盖下发与编译耗时、同步、缓存、线程切换、GIL、IRQ、锁、GC、系统调用、通信地址对齐及内存碎片与泄漏。
