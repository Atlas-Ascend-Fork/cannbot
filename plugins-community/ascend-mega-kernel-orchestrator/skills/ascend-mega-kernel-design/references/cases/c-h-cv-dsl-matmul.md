# 矩阵乘后的逐行加权沿独立输出行交接

**证据范围**　固定版本 DSL 源码

**设计机制**　对逻辑 [M,N] 结果按 M 切分，两个私有 UB 各接完整有效行及其权重、行偏移和最终写地址。逐个证明目标地址唯一；多个来源路由到同一目的地址时，给出合并顺序或唯一写者。

**改选依据**　同一行分工可用一次双目的搬运，或两次分别定向的搬运。以实际视图、输出布局、精度转换、源/目的类型、对齐校验两条通路并分别计发射与 ready/free。整块定向到一侧、相邻整块轮流定向是另外两种时间安排。行过少、共享出口饱和或某侧另有独立工作时重排。

**来源记录**　GroupedMatmulFinalizeRouting 在 L0C→UB 使用 `partition(dim=0)`，按各自的子核编号与行偏移消费。所引 CANNBot DSL 版本以 `dim=0/1` 表示物理 M/N；整块、未覆盖定向选项时默认目的为 AIV0，双目的选项要求源、目的 dtype 一致。具体复制还受随路转换及封装继承参数影响。本例为双侧分片的源码证据，没有单双侧耗时或共享带宽倍数的测量。

**原始出处**　[生产、分片与消费](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/samples/matmul/grouped_matmul_finalize_routing/grouped_matmul_finalize_routing.py#L618-L650) · [DSL 分片语义](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/data-structures/tensor/partition.md) · [复制选项与目的子核](https://gitcode.com/cann/cannbot-dsl/blob/e2f51efbaebbe46fe67af6244d6ee1af431fd1ec/docs/zh/api/data-movement/copy-options.md)

**关联方法**　[为异构核组择定相同分片或按阶段分工](../methods/parallelism/heterogeneous-roles.md)
