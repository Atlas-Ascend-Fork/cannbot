# 复用高精度行或重读片上低精度行

**证据范围**　源码可见机制

**设计机制**　高精度输入被多次消费时，比较一直在片上保留转换结果，与在所需阶段重读原低精度输入、重新转换。逐个标注最后读者和活跃时间。

**改选依据**　比较节省的转换与额外高精度驻留是否迫使 tile 变小、减少在途数或增加 GM 流量。重读必须仍能取得规定的原输入，且转换的舍入点满足契约。

**来源记录**　DeepInfer 的 Ascend fused_transform 特化分支分别保留 FP32 输入和重读 UB 内低精度输入。源码可检验这两种驻留机制，未给出它们跨 shape 的速度比较，也未证明其他环境的相同数据通路。

**原始出处**　[DeepInfer 的 fused_transform.py](https://github.com/deepseek-ai/DeepInfer/blob/68f0edbe7f273b2465303b014a5b763b0d3643df/deepinfer/model_executor/layers/tilelang_ops/asc/fused_transform.py#L64-L180)

**关联方法**　[由累加器最后读者决定后处理所处通路](../methods/memory/accumulator-handoff.md) · [由同次访问的地址映射选择片上步幅](../methods/memory/bank-stride.md)
