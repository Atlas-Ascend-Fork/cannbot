# msopprof 原件速查

按 `OPPROF_*` 下目标设备、kernel、launch 目录读取。文件名可有时序后缀，`NA`、缺列或缺轨表示未知。`TOOL_SCRIPT` 取 `report_context.tool_script` 或 [msopprof_tools.py](../scripts/msopprof_tools.py)。

```bash
python "$TOOL_SCRIPT" inspect "$DIR"                       # CSV 表头、行数、逐 launch 记录
python "$TOOL_SCRIPT" inspect "$CSV" --include-data        # 单表原始行
python "$TOOL_SCRIPT" blocks "$DIR/visualize_data.bin"    # 区块索引，不加载正文
python "$TOOL_SCRIPT" blocks "$DIR/visualize_data.bin" --type 12 | jq '.op_detail[].core_detail[] | select(.simt_vf_instructions)'
```

## 上板 CSV

`OpBasicInfo` 每行一个 launch。`Op Name`、`Op Type`、`Device Id`、`Pid`、`Block Dim`、`Mix Block Dim` 标识目标，`Current Freq`、`Rated Freq` 为 MHz。`Task Duration(us)` 覆盖调度、执行和响应。两条以上记录可另有 `summary/summary.csv`，避免重复计数。

七组 PMU 的[实际列][headers]随芯片变化。按 `block_id`、`sub_block_id` 匹配，`ai*` 代表 `aic` (Cube) 或 `aiv` (Vector)，推理产品可只有 `aic`。`ai*_time(us)`、`ai*_total_cycles` 是核级时间和周期，`ratio` 通常以该核总周期为分母，可重叠。下表用 `{a,b}` 表示可选字段片段。

| [表名][csv] | 字段族 |
|---|---|
| ArithmeticUtilization | `aic_cube_ratio`、`aic_cube_{fp,int,fp16,int8}_ratio`、`aic_cube_{total,fp,int}_instr_number`、`aic_cube_fops`。`ai*_vec_ratio`、`ai*_vec_{fp32,fp16,int32,int16,misc}_ratio`、`ai*_vec_fops`。950 有 `aiv_vec_vf_ratio`、`aiv_vec_sfu_ratio`、`aiv_vec_simt_vf_ratio` |
| PipeUtilization | `ai*_{cube,vec,scalar,fixpipe,mte1,mte2,mte3}_{time(us),ratio}`，`ai*_icache_miss_rate`，`ai*_{fixpipe,mte1,mte2,mte3}_active_bw(GB/s)` 按活跃周期。A2/A3 另有 `ai*_scalar_{single,dual,wait,wait_id*,wait_ib,stall_by_ub}_time(us)`（ID 0–15）和 `ai*_scalar_{mte1,mte2,mte3,cube,vector}_stall_time(us)` |
| ResourceConflictRatio | `ai*_{cube,vec,mte1,mte2,mte3}_wait_ratio`，`ai*_vec_{total,bankgroup,bank,resc,mte}_cflt_ratio`，950 用 `aiv_vec_{stu,ldu,sfu}_cflt_ratio` |
| Memory | `ai*_{ub_to_gm,gm_to_ub,l1_read,l1_write,main_mem_read,main_mem_write}_bw(GB/s)` 按总周期。`ai*_{mte1,mte2,mte3}_{instructions,ratio}`，`{read,write}_main_memory_datas(KB)`，`{GM_to_L1,L1_to_GM,L0C_to_L1,L0C_to_GM,GM_to_UB,UB_to_GM}_{datas(KB),bw_usage_rate(%)}`（L1_to_GM 后缀 `(estimate)`） |
| MemoryL0 | `aic_{l0a,l0b,l0c}_{read,write}_bw(GB/s)`，`aic_l0c_{read,write}_bw_cube(GB/s)` |
| MemoryUB | `ai*_ub_{read,write}_bw_{vector,scalar,gm}(GB/s)`，950 有 gm |
| L2Cache | `ai*_{read,write,total}_hit_rate(%)`。950 有 `ai*_{read,write}_{close,far}_{hit,miss,victim}`，A2/A3 有 `ai*_{write,r0_read,r1_read}_cache_{hit,miss_allocate}`，推理产品有 `aic_l2_cache_hit_rate(%)` |

950 新版 PipeUtilization 加 `aiv_simt_instructions`、`aiv_simt_instruction_per_cycle` 和对应 `aiv_simd_instructions`、`aiv_simd_instruction_per_cycle`。[IPC 分母][ipc]分别是 SIMT VF、SIMD VF 活跃周期。旧版可查下方 12 号块。遇到 MIX 核的 `Has Simt=0`，可用实际 VF 指令计数交叉核对。

## visualize_data.bin

可导入 MindStudio Insight，或用 `blocks 文件 --type N` 流式输出该类型全部原件，跳过其他内容。[Linux 格式][bin]按 12 字节头和填充长度定位。1 号块为源代码文本，其余已知块为 JSON，按 [type][types] 选择。

| N | 内容和查询路径 |
|---|---|
| 2 | `traceEvents[]`，同 `trace.json` |
| 3 / 4 | [源码行与指令][hot]。`Files[].Source`、`Files[].Lines[].{Line,Address Range}` 对应 `Instructions[].{Address,Source,Pipe,AscendC Inner Code}`。看 `Cores`、`Instructions Executed`、`Process Bytes`、`GPR Count`、指令 `GPR Status`。字段可见性查 `Files Dtype`、`Instructions Dtype` |
| 5 | 基础信息、`block_detail` 各 block 核类型与时长 |
| 6 / 7 | 计算负载图和表，`subblock_detail[]` 的 `block_id,block_type,name,value,unit` |
| 8 / 9 | 访存热力图 `core_memory_map[].memory_unit[]` 和 `table_per_block[].table_detail[]`。按 `table_name,header_name,row` 取方向、请求数、带宽、利用率和命中 |
| 12 | [Occupancy][occ] 按物理核汇合。`op_detail[].core_id` 下 `core_detail[]` 给 `subcore_type,subcore_id,cycles,throughput,L2cache_hit_rate`，可有 `simt_vf_instructions.{instructions,instruction_per_cycle}` |
| 13 | Roofline 的 `multiple_rooflines[].rooflines[]`，`point` 为 Ops/Byte、TOps/s，`computility,bw,ratio` 及 `advice` 定位瓶颈 |
| 14 | A2/A3 的 `Cacheline Records[]`，按 `Cacheline Id` 查 `Hit,Miss` 的 `Value,Address Range`，行/指令 `L2Cache Hit Rate` 为模拟值 |
| 15 | 950 的 `top_stall_reason_table`，八类 Warp 等待采样汇总 |

上板 GM 搬运量 `Process Bytes` 依赖 MemoryDetail，-1 表示无可用值。950 的寄存器状态依赖 SIMT 调试信息。

950 PCSampling 在 3/4 号块按行或 PC 读 `Stall Sampling(Not Issue).Details` 的 `IBuf_Empty,Nop_Cycles,Scoreboard_Not_Ready,Register_bank_conflict,Resource_conflict,Warp_Level_Sync,Divergence_Stack_Spill,Others`。`Stall Sampling(All Samples)` 另含成功发射样本 `Active`。`Percent` 是该行或 PC 占对应总样本的比例 (0–1)。样本数不能换算为精确周期或活跃线程数。

## 上板流水

`trace.json` 或 2 号块的 `traceEvents[]` 中，`ph=X` 给 `pid,tid,name,ts,dur,args`，时间按 μs 读取，`displayTimeUnit` 控制显示。`M` 为轨道元数据，`B/E` 成对标记区间，按 `id` 关联同步流事件。

- **Pipe / Instr**　按同一 launch 的 `pid=coreN.cubecore`、`coreN.veccore0` 或 `coreN.veccore1` 分组。只在同一 `pid` 内比较不同通路 `tid` 的先后和重叠。解析器[忽略起始时间戳，各通道从零累计][clocks]。即使在同组，Cube 和 Vector 的 `ts` 也不能直接相减来算等待。需要同一时钟时核查 [msprof BIU](../../tool-msprof/references/data.md#biu)。
- **通算与 Warp**　通算看 BLOCK、AI CPU、TURN、HCCL、HCCL TASK。[Warp][warptrace] 按 `pid=warp.core…` 和 `args.{block_id,core_id,core_type,warp_id}` 读 SIMT 入口区间。每个块的同一 Warp [复用一对首尾时间][warp-slot]，各 `pid` 起点另行对齐，不能与其他重放对时。要逐次关联 VF 与 Warp，可查 [npu-compute](../../tool-npu-compute/TOOL.md)。

### 缺失与超时

先核对目标设备、流、kernel、launch 和[采集项](cli.md#上板流水)。退出码为 0 或 `trace.json` 非空也要查目标轨道。[合并逻辑][merge]允许只留下通算或 Warp。缺轨记为未知。

| 现象或日志 | 处理 |
|---|---|
| `no matching launch`、`No profiling data matched` | 按运行时名称核对筛选、跳过次数和 MSTX 范围。 |
| 缺 Instr 名称、PC 或调用栈 | 查同次 `dfx_region_map.txt`、`-g` 和源码映射。需要 VF 内部时序时改看[仿真原件](#仿真原件)。 |
| 缺 PCSampling 样本或 Warp | 核查工具是否识别到 SIMT 符号。PCSampling 在 `pcSampling.bin.*` 缺失时会关闭。Warp 的[插桩记录][warp-limit]最多容纳 108 个映射子块，每块 64 个 Warp，超限可能缺记录。 |
| `all dfx ids consumed`、`more than 1024 instructions` | 受影响的 pipe 缺少静态 PC。按[静态上限](cli.md#上板流水)处理，或用 Pipe 看活跃区间。 |
| [`InstrProf channel … has data loss`][loss]、`dfx point … miss` | 动态事件可能丢失。限制目标 pipe，减少每核循环或打点密度。仅缩 shape 却未减少每核工作量时仍可能丢点。告警可见性取决于驱动和日志级别。 |
| `unpaired or overwritten`、标记缺失 | 检查 `-DASCENDC_TRACE_ON`、同核同 pipe 同 ID 的成对 TRACE 标记，避免在闭合前复用 ID。相邻 VF 融合也可能消掉 [MarkStamp][mark]。 |
| `failed to create memory snapshot`、`exceeds dump size limit` | 分别核对 GM 快照余量和[转储容量](cli.md#容量)。减少在用分配或单个参数的大小。仅快照不足且允许整应用重放时，可评估 `--replay-mode=application`，注意缓存条件改变。 |
| `Profiling channel start failed` | 核对同卡其他采集及上次超时进程是否退出。确认通道空闲后分项重采。 |
| `Synchronize device before profiling failed`、`for instr prof failed` | 核对原应用和设备错误。该版[设备和流同步][sync]部分调用设 10 秒，报错也可能来自 launch 失败。上板没有 `--timeout`。外层超时另查退出状态和最后一条日志。 |

排障时可临时用 `MSOPT_LOG_LEVEL=0` 看解析日志并保留 DFX 映射，`INJ_LOG_LEVEL=1` 看采集端调试日志。中断留下的 [`dump/timeline.bin.*`][biu] 和 [`pcSampling.bin.*`][hot] 仅供排障。2 MiB 是数据块大小，1 GiB 是分卷上限。PC 样本定位还需同次起始 PC 与插桩偏移。

## 仿真原件

以下适用于[旧平台或历史 msopprof 原件](cli.md#旧平台仿真与历史原件)。950 及后续平台的新仿真见 [npusim](../../tool-npusim/TOOL.md)。

- [仿真][simcsv] 在 `simulator/trace.json` 看 `tid=WARP_n` 的 `ph=X` 事件。单核 `simulator/core*/trace.json` 按 `process_name` 的 `args.name=WARP_n` 关联同 `pid` 的[逐指令事件][simwarp]。历史 950 原件可看 `args.pc_addr,code,process_bytes`，解码 `args.detail` 取 `warp_id,sch_id`。带谓词的访存按 `popcount(exec_mask & prdct_mask)` 统计活跃线程，结合反汇编核对。用 `ub_bank_conflicts,ub_bank_conflict_locations` 查竞争次数、对端 PC 和 bank，注意不完整警告。内存波形看 `ph=C`、`args["throughput(MB/s)"]`。
- 每核 `*_code_exe*.csv` 以 `code`（文件和行号）定位，`*_instr_exe*.csv` 给 `instr,addr,pipe,detail`，均有 `call_count,cycles,running_time(us)`。仿真 3/4 号块还可见 `Cycles,Vector Utilization Percentage,UB Read Conflict,UB Write Conflict`，指令按配置有 `RealStallCycles,ICacheCycles,CcuCycles,ScalarCycles`。

仿真 `detail` 中的 JSON 可能带未转义引号。`inspect --include-data` 按完整字段读取。无 BasicInfo 的指标 CSV 可独立生成或合并诊断报告，`measurements=[]`。关联仿真和板上 PC 时，先核实设备代码与函数位置。若仿真给绝对地址，用 `pc_addr` 减去同次 `dump/pc_start_addr.txt` 的基址，再核对反汇编。

## 计时接口

`env` 查上板 CLI，`command --output "$OUT" -- ./app` 仅生成 argv，额外选项用 `--option=--name=value` 或 context 的 `extra_options`。适配器默认 BasicInfo、kernel replay、预热 3、采 1 个 launch。

`report "$DIR" --case-id ID --out "$OUT"` 从计时 CSV 生成诊断报告，可加 `--op-name`、`--device`（原始编号）、`--basic-info "$CSV" --line N`。正式报告用 `report "$DIR" --plan "$PLAN" --attempt "$ATTEMPT" --out "$OUT"`。采集过滤用 `protocol.kernel_filter`，报告用 `report_op_name` 精确匹配 `Op Name`，可按 `block_dim,mix_block_dim,occurrence`（从 0）选择。已隔离的唯一 launch 可用 `{"kernels":"all"}`。

[csv]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/msopprof_performance_data.md
[simcsv]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/msopprof_simulator_performance_data.md
[headers]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_parse/metric_csv_header.h
[ipc]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_parse/pmu_formulator.h#L309
[bin]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/common/visualize.cpp
[types]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/common/visualize.h
[hot]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_parse/hotspot_function_generator.cpp
[occ]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_visualize/occupancy.cpp
[warptrace]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_visualize/warp_timeline_visualize.cpp
[biu]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_visualize/biu_timeline.cpp
[clocks]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/test/ut/op_profiling/profiling/test_biu_timeline.cpp#L104
[warp-slot]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/plugin/warp_timeline/recorder.h#L31
[warp-limit]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/include/opprof/DbiDefs.h#L26
[merge]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/data_visualize/data_visualize.cpp#L117
[loss]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/runtime/inject_helpers/ProfTask.cpp#L778
[sync]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/runtime/inject_helpers/ProfDataCollect.cpp#L1062
[mark]: https://gitcode.com/cann/asc-devkit/blob/81d68a2ae7dd826e6d7dd90bef496c37f5ce7f82/docs/zh/api/Utils-API/tuning_interface/asc_mark_stamp.md#L51
[simwarp]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/parse/data_visualizer/timeline_visualizer/subcore_timeline/subcore_timeline_visualizer.cpp#L151
