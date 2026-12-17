# 共享投影合批后按样本分配状态

**证据范围**　设计文档和固定实现

**同一形状可以走不同工作路径。** 对同一 B、相同输入长度，构造所有样本均触发更新及少数样本触发两种输入。分别计算无条件预备和只为活跃样本准备的工作；若 Host 拿不到逐样本状态，设备内判断、或统一入口内的条件分工，就是两条仍可实现的对手。

**设计机制**　投影可沿样本轴合批以复用权重。按样本生成状态地址、更新判定与唯一写者，给每个正在更新的样本标出旧态最后读与新态首次写。

**改选依据**　检查压缩触发信息在哪个阶段可见。如果只有少数样本更新，给所有样本预先准备状态可能延长关键路径。

**Recipes Compressor 在共享投影后按样本拥有状态**　ratio=4、rotate=false 等配置，代码含 B=64 调度示例。两路投影将多个 batch 合在 M 维以摊权重读；start_pos、压缩触发与状态地址则逐样本变化，后续按样本处理。DeepInfer 的另一压缩实现也可对照 prefill/decode 的旧态读、新态写次序。由源码观察出分工，未从端到端模型数值反推单项收益。若只有少数样本触发，批量准备可能浪费；调用前是否可知道触发标记也影响可行分派。

**原始出处**　[DeepSeek V4 PyPTO 算子指南](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/docs/models/deepseek_v4/deepseek_v4_pypto_operator_guide.md#L325) · [cann-recipes-infer 的 compressor_pypto.py](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/ops/pypto_python/impl/compressor_pypto.py#L496) · [DeepInfer 的 compress.py](https://github.com/deepseek-ai/DeepInfer/blob/68f0edbe7f273b2465303b014a5b763b0d3643df/deepinfer/model_executor/layers/tilelang_ops/asc/compress.py)

分区轴与调用配置　[CANN Compressor 设计与适用配置](https://gitcode.com/cann/cann-recipes-infer/blob/9b11c052947939818123a2ea1b6c9789af9f3e5b/docs/models/deepseek_v4/deepseek_v4_pypto_operator_guide.md)

**关联方法**　[复用轴和最终写入轴相异时更换所有者](../methods/parallelism/transfer-ownership.md) · [把部署阶段或负载分布翻译为真实分派谓词](../methods/decomposition/dispatch-predicate.md)
