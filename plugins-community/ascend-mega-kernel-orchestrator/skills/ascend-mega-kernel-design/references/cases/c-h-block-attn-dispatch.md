# 同一公式先登记纯向量与矩阵混合两种可行模板

**证据范围**　CANN Samples 作者的 Prepare 与 Update 模板、Host 能力判定和设备调度说明

**从独立输出与收缩生成对手。** 在该实现的 Prepare 中，纯 Vector 沿 (t,s) 分工，D 在核内切 tile，workspace 为零。Mixed 在 1 AIC + 2 AIV 上把两段收缩交 Cube，并为中间量设置 workspace；平方和等 Vector 工作可与独立的矩阵乘并行。两条路计算相同的公开结果。登记时先看 T、S 是否能提供足够的独立任务与有效矩阵尺寸，以及是否允许临时存储。若后续 Update 的独立 token 很多，且完整 D 行可双缓冲驻留，每个 AIV 可独占一行，一并完成 RMS/dot，省去跨核 partial。[作者的各模板分工](https://raw.githubusercontent.com/hicann/cann-samples/master/Samples/2_Performance/block_attn_res_story/docs/block_attn_res_performance.md)

**区分合法域、优先域和已部署规则。** 对通过该样例 Host tiling 的 Prepare，Vector 可作为一般对手。作者文档的 auto 在可用 AIV 数恰为 AIC 的两倍、T≥32、S≥16、D≥256、T×D 落在当前 Mix 索引范围，且具体 tile 满足 L1/L0/UB、workspace 和负载要求时选择 Mix。记录这些条件的来源与版本。对满足 Mixed 条件且两案都可行的固定输入，保留两者，用相同基线比较多出的 workspace、收缩的有效填充、最慢 AIV 和收齐。作者给出的模板与分解基线的耗时，仅支持对应的配置和对手。

**分派谓词何时可见。** Host 可以用形状及容量上限选择入口，实际有效块数由设备读取。有效块较少时，设备可在已分配 workspace 和列跨度允许的范围内调整 token 分组。若新任务想在 Host 按实际有效数切分模板，须说明信息来源或统计/同步代价。文档 master 核对日 2026-12-08，具体阈值限定于所读实现。[auto 判定及强制模板对照](https://github.com/hicann/cann-samples/blob/master/Samples/2_Performance/block_attn_res_story/docs/block_attn_res_performance.md#L470-L507) · [设备侧有效块与分组](https://github.com/hicann/cann-samples/blob/master/Samples/2_Performance/block_attn_res_story/docs/block_attn_res_performance.md#L350-L379)

按输入选择模板并兑现执行参数　[BlockAttnRes 小规模与大规模输入](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/block_attn_res_story/docs/block_attn_res_performance.md#L384) · [候选筛选代码](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/block_attn_res_story/block_attn_res_recipes/include/tiling/block_attn_res_prepare_tiling.h#L138) · [CANNBot DSL 实现](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/recipes_ops/cannbot_dsl/block_attn_res_prepare.py#L123)

**关联方法**　[分派谓词和可见时刻](../methods/decomposition/dispatch-predicate.md) · [窄收缩的填充与异构分工](../methods/parallelism/narrow-contraction.md)
