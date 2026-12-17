# 环形窗口更新前后的读者和覆盖顺序

**证据范围**　固定版本源代码

**来源与观察**　DeepInfer Ascend compress 的 prefill 和 decode 路径处理旧尾、新增 token、追加后窗口。两种调用的时序不同。

**对手与变化**　对每个读者写出所需输入是 `old`、当前新增的 x、还是更新后的 `new=append(old,x)`。要求旧值时可先读后覆盖，或仅复制未被消费的旧尾。要求新值时可先发布或从 x 旁路。三条路线都要恢复公开末态，并计入额外复制和在途代次数。

**解释和适用边界**　同一缓存名不能说明逻辑代次相同；跨分片、跨批和环绕尾部会使只改读写次序的移植算错。单项提速未从该源码推出。

**原始出处**　[追加前后历史窗口的读者与发布顺序](https://github.com/deepseek-ai/DeepInfer/blob/68f0edbe7f273b2465303b014a5b763b0d3643df/deepinfer/model_executor/layers/tilelang_ops/asc/compress.py#L59-L204)

跨步状态和模型边界　[CANN Recipes Kimi K3](https://github.com/hicann/cann-recipes-infer/blob/master/docs/models/kimi_k3/kimi_k3_inference_guide.md#L75-L109) · [Kimi K3 调用边界](https://github.com/hicann/cann-recipes-infer/blob/master/docs/models/kimi_k3/kimi_k3_inference_guide.md) · [模型公式与分派](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/docs/models/kimi_k3/kimi_k3_inference_guide.md#L94)

**关联方法**　[分离结构与数值，判断准备工作能摊销几次](../methods/decomposition/preparation-reuse.md) · [对每个输入读者区分新旧代次](../methods/synchronization/versioned-reads.md)
