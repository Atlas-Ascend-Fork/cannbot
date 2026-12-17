# L1、UB 和跨单元预发射分别改变深度

**证据范围**　Host 容量检查、设备地址与作者测量

在 BF16 基础 Matmul 示例，一份 L0A、L0B 分别是 32 KiB，两侧各两份；两代 A/B 面板合计 512 KiB L1，L0C 累加只有一份 256 KiB。真实地址和末读信号可以证明这些代数。FlashAttentionLite 的对照则改变跨单元在途 item 深度：基础 VF 的 R3→R4 约降 0.08%，另一 VF 的 R4→R5 约降 0.38%；R5 在此实现仍用四份 L0C，五份超容量。两个例子说明逐层计算持有对象和提前距离的必要性。[分配与末读](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/1_Features/instruction_optimization/n_buffer/main.asc#L126) · [预发射深度的修改](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/flash_attn_lite_story/README.md#L543) · [第五个在途 item 的 L0C](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/flash_attn_lite_story/README.md#L674)

Grouped MXFP8 的 split-M 三份 L1 分支把第三份 A/B 放到两个半区，逐半检查 A1+B1+2scale+A3、A2+B2+2scale+B3 均不超过 256 KiB。这一实现有固定输入转置条件。W4A8 的另一分支将 Vector 权重在 UB 中分四代、L1 权重仍为双代，4-bit 和 8-bit 两组数据按不同地址和硬件末读轮换。[三份 L1 的前提](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/grouped_matmul_story/grouped_matmul_recipes/examples/quant_grouped_matmul_mxfp8/quant_grouped_matmul_mxfp8_split_m_3buffer.asc#L140) · [UB 四代与 L1 两代](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/grouped_matmul_story/docs/weight_quant_grouped_matmul_mxfp8fp4_performance.md#L235) · [物理地址与分区](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/grouped_matmul_story/grouped_matmul_recipes/include/prologue/weight_quant_grouped_matmul_mxfp8fp4_block_prologue_split_m.h#L188)

Matmul＋LeakyReLU 的 910B4、4096³ 模板中，step07 两份 L1 为 1.604 ms、四份 1.43 ms。重新做 bank 分组的下一版为 1.38 ms。step09 另用固定 M128、N256、KL1=128、KL0=64 接收多种 M/N/K，尾块与对齐按实际边界处理。这些值只用于已有实例。[比较的版本、机制与计时](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/matmul_leakyrelu_fusion_story/fusion_tutorials/README.md#L27) · [固定 tiling 的泛化模板](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/matmul_leakyrelu_fusion_story/fusion_tutorials/step09_general/step09_matmul_leakyrelu_fused_general.asc#L23)

即使给了两份地址，若下一块的 MTE2 排在长串当前指令之后也可能迟到。基础样例在首轮预发射，接近当前输出最后一块 K 时显式处理下一输出的首 K 和末尾越界。[MTE2 预加载的跨块逻辑](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/1_Features/instruction_optimization/mte2_preload/main.asc#L209)

轮换地址与有效尾部　[环形缓冲](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/data-structures/storage/ring-buffer/RingBuffer.md) · [尾部掩码](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/compute/vector/reg_mask/update-mask.md)

**关联方法**　[逐层绑定输出、传输、运算与交接块](../methods/tiling/tile-hierarchy.md) · [由各存储域的同时存活量反解 tile](../methods/tiling/live-set.md) · [用两代和首次复用检查主引擎节拍](../methods/tiling/steady-state.md)
