# 可选的静态检视

## 1. 它是什么

`ascendc-performance-review` 是**只读源码检视**，不运行代码、不采集性能。它按 PRC 检查点找“可能影响性能的代码模式”，输出 finding，供分析阶段作为**待验证假设**。

本 Skill 不加载 `ascendc-performance-review`；只可读取已有 finding 文件作为待验证假设。

## 2. 何时加载

只在 camodel/trace 指向需要源码确认的模式时：

- 标量/发射占比高，想确认逐行 `GetValue`/分支/状态机；
- trace gap 重复，怀疑 `bufferNum=1`、重复建表、同步方式；
- 怀疑冗余 Cast/Gather/`MOVEMASK`；
- 方案需要核对公开接口/dtype/非目标分支是否被改。

不是每次必做项，也不是独立阶段。

## 3. 典型检查点

| 类别 | 例子 |
|---|---|
| PRC-ARCH | 多架构宏门控、平台参数写死（核数/UB/L2/频率） |
| PRC-MEM | 双缓冲、DMA 合并、UB 切分、buffer 复用、同步、burst_len/stride、128B/32B 对齐 |
| PRC-VEC | 向量链融合、向量长度、Cast/Pack/Mask 开销 |
| PRC-SCA | 标量热循环、`GetValue`/`SetValue`、地址计算、tiling 解析/建表开销 |
| 安全/接口约定 | 公开接口、dtype、非目标路径 |

Kirin9030（DAV_3113）是 SIMD-Regbase，兼容 MemBase API；MemBase-style 代码适用 PRC-MEM/PRC-VEC/PRC-SCA；RegBase/VF 检查点只作为备选检查项，需要按 DAV_3113 确认 API、编译和实测结果；SIMT 专用检查点不适用；KirinX90 不自动等同。带宽/Tiling 的量化诊断见 `references/bandwidth-and-tiling.md`，只作待验证假设。

## 4. 使用规则

- finding 标 `adopted/refuted/deferred`；
- 每条 finding 必须由 camodel/trace 或隔离 probe 验证；
- 不能拿 finding 直接当性能结论；
- 不能因为静态检视没发现问题就停止分析；
- 不能因为静态 finding 就跳过 camodel/trace。

## 5. 输出

- 在 `analysis.md` 中记录加载了哪些检查点、finding、处置；
- 不单独生成“静态检视报告”阶段；
- 不修改源码。
