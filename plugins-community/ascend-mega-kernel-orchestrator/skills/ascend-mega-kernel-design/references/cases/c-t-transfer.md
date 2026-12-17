# 逐行搬入、合并写出和私有物理 stride

**证据范围**　MoE 总体版本数据、CAMODEL 核内数据与源代码

基础带宽样例按读、读写、读算写分别构造数据流，配对扫描 UB tile 与 2、3、4、6、8 个 buffer 并筛掉超容量的组合。可复用其分流、容量预算和比较方式。文档示例输出用于说明格式，应以可溯源的同平台数据给绝对 GB/s 定价。[成对的扫描空间](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/1_Features/hardware_features/mem_bandwidth/src/bw_common.h#L35) · [读算写的队列](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/1_Features/hardware_features/mem_bandwidth/src/bw_rcw.asc#L47) · [采集范围](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/1_Features/hardware_features/mem_bandwidth/README.md#L3)

MoE Init Routing，N2048、K8、H32、8 expert。Gather 从单 buffer 基准、双 buffer 到按容量增深，整体 158→107→74 µs。随后减队列深度，将离散行汇入 UB、连续多行一次写出，整体 68 µs；SIMT 并行离散行和连续列时 60 µs。作者提醒大 H 下多 buffer MTE 有机会胜出。源码按容量增加，上限八份，各版本总时长无法分离 3 对 4 的净收益。[缓冲搜索](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/moe_init_routing_story/README.md#L504) · [多行写出的对手](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/moe_init_routing_story/README.md#L583) · [SIMT 适用域](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/moe_init_routing_story/README.md#L794)

950PR_9589 npusim，ND2NZ 以 32 B DataBlock 为 stride 单位，固定 192×128 BF16 改 UB stride 192→193，同一条 store 的 8 个目标分散 bank，VF 1672→349 cycles。RoPE＋ND2NZ 的 stride 96→97，Store 均值 56.93→10.05 cycles，整个 VF 993→905 cycles，GM 输出保持紧凑。真实路径、粒度、板上端到端与模拟器核内证据分别登记。[银行映射与局部测量](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/vf_data_transform_story/vf_data_transform_tutorials/bf16_nd2nz/README.md#L103) · [RoPE 融合示例](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/vf_data_transform_story/vf_data_transform_tutorials/bf16_rope_nd2nz/README.md#L114)

SIMT Scatter 的单写者和二维按列并行建立在输入分组与覆盖语义之上；数据无序时排序/归约代价必须补计。[重复目标与连续列](https://gitcode.com/cann/cann-samples/blob/9071fc58c8558b9eb2a49d2363e28c5245b17654/Samples/2_Performance/simt_scatter_story/README.md#L139)

**关联方法**　[按物理跨度和请求批次定价](../methods/tiling/transfer-transactions.md) · [用两代和首次复用检查主引擎节拍](../methods/tiling/steady-state.md)
