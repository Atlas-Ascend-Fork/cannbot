# 分别选择归约批次、消费批次和中间值的驻留方式

**对象与条件**　按行依次求统计量、归一化、旋转、量化并更新 cache 时，上游形成统计量的批次与下游逐行消费的批次可以不同。

**实现与观察**　分别选择 RSTD 归约与后续消费的批量，并比较在寄存器保留转换后的行与从原 BF16 行重读。独立记下归一化结果、旋转结果所需的两处 BF16 舍入。按每批有效行检查向量利用率、峰值活跃数据及转换次数。若只有 cache 更新且整片无写者，可以消去该片处理。

**替代与失效条件**　保留 FP32 值会增加寄存器占用，重读可保留更大批次而付出读和转换。某个输出请求原值时禁止把该阶段一并消去。公开代码支持两条路径，缺同形同精度的消融时不标速度。

**证据范围**　DeepInfer 固定源码中的 Ascend BF16 RMSNorm、旋转、量化与 KV cache 写入融合按 head_dim 等参数特化。分支与舍入见源码，设计动机由读写推断。 [固定实现与特化入口](https://github.com/deepseek-ai/DeepInfer/blob/68f0edbe7f273b2465303b014a5b763b0d3643df/deepinfer/model_executor/layers/tilelang_ops/asc/fused_transform.py#L22-L180)

核对系统级口径及模型并发，迁移时重新测量算子边界。　[系统基准范围](https://github.com/deepseek-ai/DeepInfer/blob/68f0edbe7f273b2465303b014a5b763b0d3643df/README.md#performance-benchmarks) · [V4 模型侧并发与复用](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/docs/models/deepseek_v4/deepseek_v4_inference_guide.md#L334)

**关联方法**　[按最后一次读取确定各对象需要的 buffer 数量](../methods/memory/buffer-lifetime.md)
