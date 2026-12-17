# 同一核组内比较单侧供数、双侧分片与整 tile 轮转

**证据范围**　固定版本内核、JIT 选择器和发布环境

**设计机制**　V→C 可由一侧解码并整理完整权重面板，也可由两侧各在私有 UB 解码部分行，再写入同一代 L1B 的不同偏移。Cube 按所需区间等待实际写者，取入 L0 后在最后一次需要 L1 源数据的读完成时向相应写者释放。若另一路需要向量后处理，将其时间窗、写出路径和冲突计入单侧方案。

**改选依据**　C→V 也可每次只交付一块完整乘积，跨 tile 交替定向给两个 AIV。核对每侧 UB 能否容纳整 tile、消费者能否换序以及相邻独立 tile 数。只有一个重 tile 时轮转无法平摊。把可分摊的查表、解码和布局工作与共享 UB→L1 总字节分开定价，只把未被 Cube 和共享搬运覆盖的工作计入暴露时间。

**来源记录**　DeepGEMM-Ascend FP8×FP4 GEMM 将权重按 LUT 解码为 NZ。1C2V MIX 中，单侧 V0 写 L1B 或 V0/V1 写不同偏移，Cube 经 MTE1 取入；需要向量后处理时保留 V1 承担 epilogue。此版本双侧解码要求 Cube 可以直接写出结果。选择器以 `max(0, T_decode − max(T_cube, T_store_L1))` 近似暴露解码，UB→L1 按共享带宽计；主分支要求双侧估计严格较低，另有特定多波次修正。通用 epilogue 的 FIX 每次关闭双目的，轮流把完整 MAD tile 交给指定 AIV。项目所列基准为 950DT、CANN 9.20、冷 L2，未单列本项单双侧收益。

**原始出处**　[反量化与按行写入](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/fp8_dequant_gemm.hpp#L360-L438) · [Cube 收齐与释放](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/fp8_dequant_gemm.hpp#L283-L341) · [代价项](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristics.hpp#L527-L538) · [配比选择](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristics.hpp#L587-L592) · [多波次修正](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/csrc/jit_kernels/heuristics.hpp#L750-L761) · [目的 AIV 与 buffer 选择](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/deep_gemm/include/deep_gemm/epilogue.hpp#L24-L50) · [项目基准口径](https://github.com/deepseek-ai/DeepGEMM-Ascend/blob/fd5d22d85e17d6b47bab5587a53cde4a7c3c7cf7/README.md#L102-L113)

**关联方法**　[为异构核组择定相同分片或按阶段分工](../methods/parallelism/heterogeneous-roles.md)
