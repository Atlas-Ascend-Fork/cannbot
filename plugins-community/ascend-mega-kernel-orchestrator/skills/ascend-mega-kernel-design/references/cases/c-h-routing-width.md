# 离散记录按行宽选择独立寻址或成批搬运

**证据范围**　性能故事与源实现

**设计机制**　为每个索引标出离散行首和行内连续字节。短记录可让各执行线程独立寻址，宽记录可按行批量搬运。若整理索引能减少请求，同时及早回收原输出顺序。

**改选依据**　比较每个请求的有效载荷、共享地址复用、排序和索引准备。上游已经分组时只计本阶段新增成本。

**CANN MoE 路由的离散小行 gather**　样例 FP32、N=2048、K=8、H=32、8 个专家；行首离散，行内连续。性能故事分别讨论小包 SIMT 离散 gather 与较大行宽的通路，并通过分阶段版本处理紧凑索引、计数和特征搬运。行长改变每次地址计算对应的有效载荷，宽行给批量 DMA 更多余地。输入生成与排序语义决定测试分布。上游若已经排好索引，应重新计准备过程；原核的排序或具体速度不构成陌生路由的必要手段。

**原始出处**　[CANN MoE Init Routing 优化示例](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/moe_init_routing_story/README.md#L797)

索引产生与访问顺序　[LightningIndexer 代码](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/ops/pypto/src/lightning_indexer_pto/op_kernel/lightning_indexer_topk.cpp#L96)

**关联方法**　[按有效记录宽度选择离散访问机制](../methods/memory/gather-access.md)
