# 指标与原件

`record/*.db` 按 launch 分库。只读查 `KernelInfo(KernelInfoAttr, KernelInfoVal)` 的 name、launch_id、arch、helper_version、contract_version、frequency_ghz、exec_time_ticks、exec_time_ns。模型 tick 换算为 µs 用 `ticks / (GHz × 1000)`，缺频率保留 tick。

| 分析 | 数据与入口 |
|---|---|
| 基础时序 | `ExecutedInstructions` 的 ExecInstrId、ExecInstrCoreId、CoreTypeId、InstrTypeId、ExecInstrTickStart/End、ExecInstrName、SourceInstrAddr、SourceInstrEncoding、ExtendParams |
| SIMT | 按核、子核、VF、warp_id 和 sch_id 找动态指令。核对 PC、分支及 exec_mask 和 prdct_mask 交集。SIMTRegisterRead 提供线程地址及合并访存分析，缺 Warp ID 时保留 RVEC 粒度 |
| `scalar-ipc,vec-ipc,vf-report-json` | 标量 IPC、VfIPC/VfSimtIPC 的计算、访存和分支 IPC。VF JSON 的 VF 汇总不能证明逐 Warp 覆盖 |
| `simd-perf,simd-sampling` | pmu 事件的 VF 指标及 simd 采样停顿，区分 SIMD 和 SIMT |
| `memory-utilization,roofline,sol` | mem 的局部地址热力图，ub 的访存和冲突，ddr 采样与计算吞吐上限 |
| `smart-pipes,critical-path,bubble` | 计算和同步队列、依赖与关键路径线索、气泡及 ICache 分类。等待归因需 DispatchTime，关键路径功能仍在完善 |
| `call-stack` | 按安装版支持情况使用，依赖匹配 ELF、调试信息与源码。同步检测和数据竞争报告提示潜在问题，需回看实际地址和事件 |

`--feature-list` 替换默认功能，空字符串仅基础分析。基础类别 `instr,ccu,simt,spr`。显式 `CANNSIM_COLLECT`（含空值）优先，`BIPROF_OPTS` 也可能改变默认行为。报告无法补录缺失事件。0.8.0 当前契约未启用旧 Warp Occupancy、live-register 分析器。[完整功能与依赖表](https://gitcode.com/cann/npu-simulator/blob/ae61299826a436971b0c4ddc3983f95a6fe154b3/npusim/prof/docs/command_line_features.md)

逐 launch 查看 `results/*_reports/` 下的 summary.json、aicore_utilization.json 和 `core_*/trace_core*.json[.gz]`。分片按序读取，普通、smart-pipe、汇总视图各算一次。模型 .npu-rep 与板上同扩展名，按来源、内部清单和录制证据区分。

上游 summary 的 pipeline_overlap 可能覆盖整库，仅计双方有活动的核，按交集和除以并集和计算，VEC 映射 PUSHQ。部分版本的 AIV1_SCALAR_vs_AIV0_VEC 实际计算 AIV1 对 AIV1。核内细节以选中核的指令和轨道为准，注明原始 DB 与后处理修正时刻的区别。
