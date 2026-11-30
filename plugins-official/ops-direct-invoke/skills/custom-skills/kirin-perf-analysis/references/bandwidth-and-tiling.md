# 带宽与 Tiling / VF 规模诊断

> 本文件是**可选诊断参考**，用于 `MTE2/MTE3` 高、`gap` 大、startup/tail 高，或 `IPC_vf` 低且怀疑 VF 太小的场景。  
> 不作为每次必做项，也不作为 PASS/FAIL 的判定条件；最终结论仍由 camodel span、逐个用例目标和证据一致性决定。

## 1. 适用性

满足任一条件时加载：

- `MTE2`/`MTE3` 利用率高，或 trace 中访存 gap 明显；
- startup/tail 占比高，怀疑表构建、tiling 解析、buffer 申请或写回；
- `IPC_vf` 低，且 VF 内指令数很少、循环次数少；
- 设计阶段需要评估 tile 大小、double buffer、burst 对齐。

不适用：

- MemBase-style 或无 VF 事件的代码：不套 VF 周期模型，记 `ipc_unavailable`；
- 只有理论模型、没有当前版本的用例/周期证据时，不得把模型值写成实测；
- 不使用 roofline/MBU/MFU 作为判定条件。

## 2. 数据搬运与计算强度

```text
总 bytes = 读 bytes + 写 bytes
Arithmetic Intensity = 总 bytes / 计算量
```

`计算量` 可以使用 EX 指令数、输出元素数或已确认的算子操作数；必须在报告中写明统计方式。

AI 只用于初判 compute-bound / bandwidth-bound，不直接判性能达标。

## 3. DDR / 总线有效带宽

### 3.1 128B 包与请求批量

```text
128B 包数 = ceil(总 bytes / 128)
每请求包数 = ceil(tile_bytes / 128)
```

硬件侧要点（平台相关，需按目标确认）：

- MTE2 的多个 burst 最终会转换为 128B 总线数据包；
- 一次请求可携带多个 128B 包，资料示例上限为 128 包 = 16KB；
- 在达到 DDR/总线真实上限前，增大每请求字节数可以摊薄固定 latency；
- 连续访问对 burst 配置不敏感；非连续访问优先 128B 对齐，其次 32B。

### 3.2 瞬时与平均带宽

```text
瞬时带宽(byte/cycle) = 该窗口 bytes / 该窗口 cycle
瞬时带宽(GB/s) = byte/cycle × NPU频率(MHz) / 1000

平均带宽(GB/s) = 总 bytes / (task_total_cycle / NPU频率)
```

与 DDR 参考带宽比较时，必须记录：

- NPU 频率；
- DDR/SC 配置与延迟；
- 目标 DDR 带宽来源；
- 采样窗口和 cycle 来源。

## 4. Tiling / VF 规模

### 4.1 VF IPC 与指令数

```text
IPC_vf = instr_num / (instr_num / IPC_max + vf_latency)
=> IPC_max / IPC_vf = vf_latency / instr_num + 1
```

- `instr_num`：VF 内实际指令数；
- `IPC_max`：该计算模式在完全流水时的上限，依赖指令组合、依赖链和双发能力；
- `vf_latency`：VF 头尾固定开销（周期）。

资料中的示例是“最小 VF 头尾约 33 cycle、IPC 上限约 1.5、VF 指令数 >100 最好 >140”，但这是特定平台 + Add 用例的数据，**只能作为示例，不能写成 Kirin9030 的通用阈值**。

### 4.2 Scalar bound 与 tile 大小

需要同时检查：

- 每循环 `scalar_cycle`、`mte2_cycle`、`vector_cycle`；
- 若 `scalar_cycle > max(mte2_cycle, vector_cycle)`，存在 scalar bound；
- 每一次循环的 MTE2/vector cycle 应大于 scalar 开销，否则 tile 太小；
- VF 指令数过小，头尾开销占比高，IPC 低；
- tile 过大可能挤压 UB、破坏 double buffer/融合，并增加 MTE3 启动开销。

资料示例（Changsha/Add）：

- 每循环 scalar 约 450 cycle；
- 算子头开销约 2690 cycle，尾开销约 500 cycle；
- 每循环 MTE2 数据量约 15KB 以上才不易 scalar bound；
- MTE3 随 tile 增大有 DDR 启动开销；
- 同一 kernel 多次执行 MTE2 cycle 有约 7.8% 波动。

这些数字只用于说明趋势，不得直接作为目标平台阈值。

### 4.3 Burst 对齐

- 非连续访问：`burst_len` 优先 128B 对齐，其次 32B；
- 连续访问：burst 配置对有效带宽影响小；
- 小 `blockLen` + 大 `srcStride` 的跨步 DataCopy 容易退化为低效小包；
- 需要从 kernel DataCopy 参数或 trace 事件确认实际 `blockLen/blockCount/stride`，不能只看代码意图。

## 5. 自动计算脚本

```bash
python3 "$STAGE_SCRIPTS/compute_bandwidth_tiling.py" \
  --cases "$OUTPUT_DIR/analysis/bandwidth-tiling-input.json" \
  --vf-ipc "$OUTPUT_DIR/analysis/vf-ipc.json" \
  --out-md "$OUTPUT_DIR/analysis/bandwidth-tiling.md" \
  --out-json "$OUTPUT_DIR/analysis/bandwidth-tiling.json"
```

输入 JSON 顶层可以提供平台参数，单个用例内也可以覆盖：

```json
{
  "soc": "Kirin9030",
  "npu_freq_mhz": 540,
  "ddr_bandwidth_gbps": 43.0,
  "bus_latency_cycles": 300,
  "vf_latency_cycles": 33,
  "ipc_max": 1.5,
  "cases": [
    {
      "case": "36",
      "bytes_read": 65536,
      "bytes_write": 65536,
      "cycles": 26340,
      "task_total_cycles": 26340,
      "compute_ops": 131072,
      "tile_bytes": 8192,
      "instr_num": 120,
      "scalar_cycle_per_loop": 450,
      "mte2_cycle_per_loop": 500,
      "vector_cycle_per_loop": 420,
      "head_cycles": 2690,
      "tail_cycles": 500,
      "burst_len_bytes": 128,
      "burst_num": 64,
      "ub_bytes": 122880,
      "trace_status": "complete",
      "trace_scope": "full"
    }
  ]
}
```

缺少的字段输出为 `-` 或 `unavailable`，不得猜测。`--vf-ipc` 可选，用于合并实测 `IPC_vf`、`EX instr` 与 VF 周期。

## 6. 判定与报告要求

- 所有平台参数都要写明来源和目标 SoC；
- 资料中的 43GB/s、540MHz、300 cycle、33 cycle、450 cycle、15KB、IPC 1.5 均带平台/用例条件，不得写成通用阈值；
- 带宽低、AI 低、IPC 低都只是诊断信号，不能单独判 PASS/FAIL；
- 报告必须区分实测值、设计推导和待验证假设；
- 优先使用 camodel/trace 实测；理论模型只用于解释瓶颈、形成 expected_effect 和可验证或可推翻的条件。
