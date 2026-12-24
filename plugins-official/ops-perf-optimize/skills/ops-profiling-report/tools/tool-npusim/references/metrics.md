# 指标与原件

`python scripts/prof.py inspect "$DATA" --view sim-coverage --table` 按 launch 查 `record/*.db`、CSV 目录或仿真归档。用 `KernelInfo` 的 `name` 和 `launch_id` 区分同名调用，`--member` 选库或目录，`--core 0` 选核。

- 去掉 `--table` 可查指令样例和关联限制。JSON 的 `tables` 中 `rows/valid_rows` 计整表，`selected_rows` 和 `facts` 按选中核统计，无归属的事件不分摊。
- `analyses` 中 `recomputable` 表示可在匹配版本的[录制副本上尝试解析](replay.md)，`events` 只证实观察到事件。`outputs` 列已有派生表，无法据此反推原始事件。
- `missing`、`empty`、`unknown` 分别表示缺表、空表或证据不足。`not_collected` 需对应录制日志明确排除。缺项不能当零开销，仿真覆盖也不能推出实机提速。

`KernelInfo(KernelInfoAttr, KernelInfoVal)` 还可查 arch、helper_version、contract_version、frequency_ghz、exec_time_ticks、exec_time_ns。模型时间按 `ticks / (GHz × 1000)` 换算为 µs，缺频率保留 tick。

| 分析 | 数据与入口 |
|---|---|
| 基础时序 | `ExecutedInstructions` 的 ExecInstrId、ExecInstrCoreId、CoreTypeId、InstrTypeId、ExecInstrTickStart/End、ExecInstrName、SourceInstrAddr、SourceInstrEncoding、ExtendParams |
| SIMT | 按核、子核、VF、warp_id 和 sch_id 找动态指令，缺 Warp ID 时保留 RVEC 粒度。核对 PC、分支和 `exec_mask & prdct_mask`。合并访存还需按 `ExecInstrId` 关联 `SIMTRegisterRead` 的线程地址 |
| `scalar-ipc,vec-ipc,vf-report-json` | 标量 IPC、VfIPC/VfSimtIPC 的计算、访存和分支 IPC。VF JSON 的 VF 汇总不能证明逐 Warp 覆盖 |
| `simd-perf,simd-sampling` | pmu 事件的 VF 指标及 simd 采样停顿，区分 SIMD 和 SIMT |
| `memory-utilization,roofline,sol` | mem 的局部地址热力图，ub 的访存和冲突，ddr 采样与计算吞吐上限 |
| `smart-pipes,critical-path,bubble` | 计算和同步队列、依赖与关键路径线索、气泡及取指分类。等待归因需同指令的 `DispatchTime`，队列满看 `QueueFullEvents`，取指看 `ICacheEvents.HitStatus`。关键路径功能仍在完善 |
| `call-stack` | 按安装版支持情况使用，依赖匹配 ELF、调试信息与源码。同步检测和数据竞争报告提示潜在问题，需回看实际地址和事件 |

`--feature-list` 替换默认功能，空字符串仅基础分析。基础类别 `instr,ccu,simt,spr`。显式 `CANNSIM_COLLECT`（含空值）优先，`BIPROF_OPTS` 也可能改变默认行为。报告无法补录缺失事件。0.8.0 当前契约未启用旧 Warp Occupancy、live-register 分析器。[完整功能与依赖表](https://gitcode.com/cann/npu-simulator/blob/ae61299826a436971b0c4ddc3983f95a6fe154b3/npusim/prof/docs/command_line_features.md)

逐 launch 查看 `results/*_reports/` 下的 summary.json、aicore_utilization.json 和 `core_*/trace_core*.json[.gz]`。分片按序读取，普通、smart-pipe、汇总视图各算一次。模型 .npu-rep 与板上同扩展名，按来源、内部清单和录制证据区分。

上游 summary 的 pipeline_overlap 可能覆盖整库，仅计双方有活动的核，按交集和除以并集和计算，VEC 映射 PUSHQ。部分版本的 AIV1_SCALAR_vs_AIV0_VEC 实际计算 AIV1 对 AIV1。核内细节以选中核的指令和轨道为准，注明原始 DB 与后处理修正时刻的区别。
