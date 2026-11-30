# 瓶颈分类

## 1. 先按实际分支

不要假设所有算子都有 resize 的 path2/path3。按目标算子真实的：

- kernel 分支；
- 模板实例；
- dtype/shape/attrs 条件；
- 上/下采样或对应算子特征；
- 尾块/边界/最大 shape。

每个用例的 trace 都应该能确认它实际走哪条分支；分类结果写入逐个用例表。

## 2. 再按主要 pipe

| 证据形态 | 判断 | 优先方向 |
|---|---|---|
| `scalar_blocked` 高、`PUSHQ` 接近满、vector busy 低 | 标量/发射瓶颈 | 减少逐行标量决策、批量向量调用、轴表批量化 |
| `vec_busy_ratio` 高、gap 小，且 `RVECEX` 占比高 | 向量计算瓶颈 | 减少向量指令/字节量、改布局、减少 gather/pack/mask |
| `PUSHQ` 接近满、`RVECEX` 占比不高 | 向量发射瓶颈 | 减少每行 vector 调用数、合并调用/批处理 |
| MTE2/MTE3 高、gap 大 | 访存/写回瓶颈 | DMA 合并、双缓冲、写回批量化 |
| 启动/尾部占比高 | 初始化/收尾 | 表构建、warmup、输出 batch、同步 |
| 多条 pipe 都低、总 span 大 | 依赖/同步/控制流 | 查 idle-while-busy、依赖链、同步点 |

`vec_busy_ratio` 是 RVECEX/RVECLD/RVECST/RVECSU 四类 vector 执行阶段的 cycle 并集（不含 PUSHQ），不等于计算占比。判断 vector-exec bound 时使用 `compute_share_report.py` 的 `EX/span%` / `EX/vec%`，并与 `PUSHQ/vec%` 比较；`vec_busy_ratio` 高只能说明 vector 侧忙。

`IPC_vf` 是每 VF 的整个执行窗口 IPC（含 VF 内 RVECSU/LD/ST，排除 PUSHQ 与排队），仅 RegBase/VF-style 代码记录；MemBase-style 代码或无 VF 事件记 `ipc_unavailable`。`IPC_vf < 0.6` 只作诊断信号，不表示性能目标不达标，也不单独触发失败或退回（见 `SKILL.md` §6）；它不是一种独立的硬件 pipe，可能来自依赖链空泡、VF 调用碎片、非 EX 阶段占比高，或 PUSHQ/标量 issue 挤压。必须结合 `vf-ipc.json` 的 per-VF/group 分布和 trace 证据说明原因，不要直接把 `<0.6` 写成“vector 计算瓶颈”。

### 2.1 带宽 / Tiling / VF 规模的补充判断依据（可选）

仅在 `MTE2/MTE3` 高、gap 大、startup/tail 高，或 `IPC_vf` 低且 VF 指令数小时使用：

- `MTE2/MTE3` 高且有效带宽远低于 DDR 参考带宽：优先查 128B 包数、每请求包数、tile 大小、总线 latency、burst/stride；
- `MTE2/MTE3` 已接近 DDR 参考带宽：更可能是带宽饱和，优先 DMA 合并、对齐、double buffer；
- startup/tail 高、头尾开销占比大：查 tiling data 搬运、scalar 解析、buffer 申请、表构建；
- `IPC_vf` 低且 VF 指令数少：先怀疑 VF 头尾开销，不要直接判为“向量计算瓶颈”；
- `scalar_cycle_per_loop > max(mte2_cycle_per_loop, vector_cycle_per_loop)`：scalar bound，优先减少标量编排或增大 tile；
- tile 增大后 UB/double buffer 压力、MTE3 启动开销反超：不要继续盲目增大 tile。

详细公式、数据来源、脚本和平台限制见 `references/bandwidth-and-tiling.md`。所有结论只作诊断/预测，不替代 camodel/trace 实测。

## 3. 阅读 trace 的方法

1. per-pipe `util %`：谁忙、谁闲；
2. 最大 gap 的 `before/after`：等数据、等同步、还是标量编排；
3. `idle while busy`：目标 pipe 空闲时谁在占用时间；
4. overlap：load/compute/store 是否真的并行；
5. Top opcodes / PC 热点：定位到具体指令/函数；
6. 时间分桶：启动、稳态、尾部。

## 4. 典型模式

以 v6 resize 为例（只作为例子，不外推到其他算子）：

- path3 通用路径：`SCALAR` 约 68%、`PUSHQ` 约 95%，`RVECEX/RVECLD/RVECST` 只有 18%–38% → 标量/发射瓶颈；
- path2 2x 路径：vector pipe 约 50%，`PUSHQ` 约 94% → 同样有发射压力，但向量工作更重；
- 向量侧热点：`RV_VGATHER2`、`RV_VPACK`、`RV_VLD`、`RV_VSHRI`；
- 标量侧热点：`MOV_XD_IMM`、`LD_XD_XN_IMM`、`SHL`、`ADD`、`INSERT_XD_XN`、`CMP`。

结论必须写：

- 主要瓶颈；
- 证据（用例、pipe、指标、trace 片段）；
- 目标差距；
- 为什么是这个方向，不是别的。

## 5. 静态检视

在需要时加载 `ascendc-performance-review`：

- 只在 trace/camodel 指向需要源码确认的模式时；
- finding 标 `adopted/refuted/deferred`；
- 由 camodel/trace 或隔离 probe 验证；
- 不作为性能结论。

Kirin9030（DAV_3113）是 SIMD-Regbase，兼容 MemBase API；MemBase-style 代码按 MemBase 指标分析，RegBase/VF-style 代码按 VF/IPC 指标分析；SIMT 专用检查点不适用；KirinX90 与 Kirin9030 不自动等同。
