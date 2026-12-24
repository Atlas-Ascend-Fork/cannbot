# msopprof 参数

`msopprof` 也可从 `msprof op` 进入。按当前 SoC 和版本查 `-h` / `--help`、`-V` / `--version`、`--list-sets`。以下按 [GitCode 上板指南][board]，950 指 PR/DT 系列。

950 及后续平台仿真见 [npusim](../../tool-npusim/TOOL.md)。`msopprof simulator`、`TimelineDetail` 和 `--config` 的 `ca` 模式见[旧平台与历史原件](#旧平台仿真与历史原件)。以下命令分别采集 950 上板指令流水和 SIMT 等待样本。

```bash
msopprof --output="$OUT" --kernel-name='add*' --launch-count=1 --aic-metrics=InstrTimeline --instr-timeline-pipe='mte2|vector|mte3' ./app
msopprof --output="$OUT" --kernel-name='add*|mul*' --launch-count=2 --aic-metrics=PCSampling ./app
```

## 输入和范围

参数放在应用前。`--output=目录` 默认当前目录，下建 `OPPROF_*`。避免同设备并发采集和跨流依赖，见[运行与资源限制][limits]。

| 入口 | 取值和作用 |
|---|---|
| `./app [参数]` 或 `--application=路径` | [直调、单算子 API、PyTorch、Triton、CATLASS/DSL、MC2 示例][usage] |
| `--config=JSON` | 代替应用。按[配置表][ext]给 `kernel_name,kernel_path` (.o)、`mode` (上板 `onboard`，旧平台仿真 `ca`)、`magic` (`RT_DEV_BINARY_MAGIC_ELF` 加 `_AICUBE` 或 `_AIVEC`，MIX 和推理型号见表)，可给 `blockdim` (1)、`device_id` (0)、动态 `tiling_key` |
| `test_cases[]` | 配置中单例 `case_name,param_desc[]`。按参数顺序给 `param_type`。input/output 用 `name,type,shape`，input 另给 `data_path`。workspace 用 `user_workspace_size`，tiling 用 `tiling_data_size,tiling_data_path`，fftsAddr 用 `data_size` |
| `--launch-skip-before-match=N` | 上板匹配前跳过 0–1000 个 launch，默认 0 |
| `--mstx=true`、`--mstx-include='a\|b'` | 默认关闭。启用 `mstxRangeStartA/mstxRangeEnd` 或 Python `mstx.range_start/range_end`，可按 message 限定范围 |
| `--kernel-name='a*\|b'` | 应用运行时名称前缀或 * 通配，可多选。`--kernel-id='0:3:add*:2\|:5::1'` 按设备、流、名称、第几次匹配（从 1，空位任意）优先筛选，仅新版上板应用 kernel replay |
| `--launch-count=N` | 匹配上限 1–5000，默认 1。只限制采集的 launch 数，不改变单次调用的循环或指令数。上板 `--kill=true` 达量提前终止，默认 false，可能丢失末尾通算流水 |

### 容量

- **应用上板**　Pipe / Instr 未给出统一的输入输出字节上限。kernel 重放会为跟踪到的在用 GM 分配创建[等大快照][snapshot]。把输入、输出、workspace、其他在用分配、快照和插桩缓冲一起计入显存预算。
- **直载 .o**　[配置校验][config-size]要求 JSON ≤10 MiB，每个必需参数大小在 (0, 30 GiB]。input/output 按元素数乘 dtype 字节数计算，workspace、tiling、fftsAddr 分别检查。单个输入或 tiling 文件还须小于等于[主机 MemFree 的一半][free]，打不开 `/proc/meminfo` 时按 1 GiB。
- **转储到仿真器**　`TimelineDetail` 将[输入、输出和 workspace][params]逐项转储，[每项上限][dump-size]为 50 GiB。上板数据存在时仍可能因转储失败缺少仿真结果。

## 上板

`--replay-mode=kernel` 默认逐 kernel 重放。`application` 重启整个程序，不主动清 L2，多卡多算子不支持，部分可视化需补 Default。`range` 以同流、成对且不交叉的 `--mstx=true` 区间重放，保留区间内算子间缓存关系。kernel / range 在重放前尝试清 L2，检查告警，预热次数不代表清理次数。`--warm-up=N` 默认 5，0–500，range 至少 1。application、基于 AICPU 通信的 MC2 和 LCCL 不按该次数预跑目标 kernel。

`--set` 与 `--aic-metrics` 互斥，均省略时按 default。`default` 为七组 PMU，`detailed` 增加 Occupancy、Roofline、950 PipeTimeline。`full` 在 default 上增加 Occupancy、Roofline、MemoryDetail、Source，950 再加 PCSampling 和 InstrTimeline。950 的 full 未包含 detailed 中的 PipeTimeline，实际预设展开见当前环境的 `msopprof --list-sets`。range 与 set、kill、MemoryDetail、TimelineDetail、Source、AICPU 通信 MC2、LCCL 不兼容，950 还排除 PCSampling、Roofline 和两种上板 Pipe/指令流水。

set、range、KernelScale、Occupancy、MemoryDetail、Source 适用于 A2/A3 和 950。

| `--aic-metrics` 用逗号组合 | 作用和条件 |
|---|---|
| `BasicInfo` | 仅算子基本信息 |
| `Default` 或单项 | ArithmeticUtilization、PipeUtilization、ResourceConflictRatio、Memory、MemoryUB、MemoryL0、L2Cache。见[字段](results.md) |
| `KernelScale` | 用 `MetricsProfStart/MetricsProfStop` 圈定 kernel 内区段，可追加 PMU 组，缺省全组 |
| `Occupancy` / `Roofline` | 核间负载 / 算力与带宽瓶颈，后者含 Default |
| `MemoryDetail` | 含 Default，细化访存、活跃带宽。A2/A3 可看 Cache 热力图，加 Source 与 `-g` 可跳指令 |
| `Source` / `PCSampling` | 源码与指令热点 / 950 SIMT 按 PC 等待样本，PCSampling 同时开启 Source。源码映射需 `-g`，无 MC2/LCCL 热点 |
| `PipeTimeline` | 950 通路活跃区间。用 `asc_mark_stamp` 标点 0–4095（`MarkStamp` 依 SDK 约束，SIMT 函数内不支持），或用 `TRACE_START/TRACE_STOP` 标区间 0–1023，避免混用 |
| `InstrTimeline` | 950 指令时序，`-g` 加 PC、调用栈。`--instr-timeline-pipe='mte1\|vector'` 可选 cube、fixp、vector、mte1、mte2、mte3。无 Scalar 或 SIMT/SIMD VF 内部指令 |
| `TimelineDetail` | kernel 重放后[另起仿真](#旧平台仿真与历史原件)生成流水和热点，限 PyTorch 内调单算子 API。排除二级指针、Triton、通算融合和非 aclgraph 多流整网。加 Default 得 PMU CSV |

## 上板流水

950 的 Pipe 与 Instr 互斥。两者最多采样 [6 个物理核组][groups]（`core0`–`core5`，每组至多一个 Cube 和两个 Vector 子核），不能按逻辑 block 0–5 解释。`--core-id` 只筛仿真解析，不能切换采样组。全核负载看 Occupancy 和分核 PMU。

- **Instr** 每条通路最多 [1024 个静态 PC][dfx]。同一二进制少跑几轮循环只会减少动态事件。若指令密集，先限定目标 pipe。若静态 PC 超限，减少该通路的代码展开或精简诊断内核后重新编译，另记二进制差异。
- **PCSampling** 在 950 SIMT 上与流水共用[采样通道][channels]，另一次重放按 PC 汇总等待与发射样本。[Warp 轨道][warp]由工具在检测到 SIMT 时自动插桩，独立重放，range 不采。实采轨道和时钟见[结果与排障](results.md#上板流水)。
- **通算流水** 由 AICPU 通信 MC2、LCCL 或 `PrintTimeStamp` 产生，与 Pipe / Instr 择一展示。Warp 可与其中一种并存。

`--custom-input=JSON` 支持 `mc2_trace_config.{enable_block_time,descid_display}` 配置 block 耗时与打点 ID 映射。MC2/LCCL 可自动合并多卡通算流水。显式合并配合 MSTX 使用 `timeline_merge_config[]`，每项含 `kernel_name,mstx_name,rank_count` (2–64)、`launch_count` (1–50)，输出 `summary/名称/执行编号/`。

## 旧平台仿真与历史原件

以下保留[原生参数][sim]，按 `msopprof simulator --help` 核对。A2/A3 应用可用 `msopprof simulator --soc-version="$SOC" --core-id='0|1' --timeout=2 --output="$OUT" ./app`，config 模式用 `LD_LIBRARY_PATH` 指定仿真库。

- `TimelineDetail` 原生支持 A2/A3 和 950。在本工作流仅对 A2/A3 启动，`--dump=true` 限单进程。950/960 既有 simulator 记录可按 `--soc-version` 核对实际型号，多个型号可共享仿真器，原应用还可能传入动态 UB。
- `--aic-metrics` 默认 `PipeUtilization,ResourceConflictRatio`（指令、同步事件）。单选 PipeUtilization 可省去同步细节。A2/A3 可加 `PMSampling`（全核内存吞吐波形）或 `Overhead`（Scalar 的 `cache_time,ccu_time`）。`TRACE_START/TRACE_STOP` 搭配 `-DASCENDC_TRACE_ON` 可标区段。
- `--core-id='0|31'` 选解析的逻辑核（0–49），不缩减实际运行的 block，PMSampling 仍读全核。`--timeout` 仅适用于 simulator，1–2880 分钟。超时会导出片段，缺平台 ini 可能无数据，两者均可能返回 0，结合日志与实际 trace 判断覆盖。
- `--dump=true` 保留原始数据，默认 false，历史 950/960 为指令回调 dump。`--export=目录` 替代应用或 config，离线解析已有单算子 dump，目录内加含调试信息的 `aicore_binary.o` 可映射源码。
- [解析上限][limits]按单文件检查，kernel 二进制 10 GiB、仿真 dump 1 GiB、热点源码 10 MiB。超限可能中止解析或跳过该文件。MTE 吞吐图每个算子最多展示 6000 万个时间点。

[流水重叠、SIMD VF、MSTX 示例][cases] · [参数校验源码][checker]

[board]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/msopprof_user_guide.md
[sim]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/msopprof_simulator_user_guide.md
[limits]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/attention.md
[ext]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/extended_functions.md
[usage]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/msopprof_usage.md
[cases]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/best_practices/typical_cases.md
[warp]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/profiling/device/run/device_task.cpp#L97
[checker]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/op_profiling/argparser/arg_checker.cpp
[snapshot]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/runtime/inject_helpers/MemoryContext.cpp#L115
[config-size]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/utils/cpputils/json_parser.cpp#L370
[free]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/csrc/utils/cpputils/filesystem.cpp#L563
[params]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/runtime/inject_helpers/KernelMetaDataParser.cpp#L98
[dump-size]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/runtime/inject_helpers/ArgsContext.cpp#L67
[groups]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/example/sample_simt_simd_fused_bias_silu/README.md#L172
[dfx]: https://gitcode.com/Ascend/msopprof/blob/c58b84d631202e0f619dd57c68ee04b0d733c0c4/docs/zh/user_guide/msopprof_user_guide.md#L653
[channels]: https://gitcode.com/Ascend/msopcom/blob/af3fb2c49af13082bf66cd7410c53aea619bd969/csrc/runtime/inject_helpers/ProfTask.cpp#L749
