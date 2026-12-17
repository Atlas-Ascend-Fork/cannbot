# 从有序键边界恢复分组计数

**证据范围**　固定版本性能故事及数据生成器

**来源与观察**　CANN MoE Init Routing 先排序紧凑记录，再从有序专家 ID 的边界取得每个专家计数，按记录中的原位置读取特征。演示生成器的每行 K=E 且互异。

**对手与变化**　若键已排序，可按半开区间的终点减起点得到组计数，再按记录的原下标恢复特征。若键无序，保留直接直方图，或先排序并让多处消费者共用结果。稳定顺序的分桶还要计算片间偏移和片内序。用空组和相同键跨两个 tile 检查。

**解释和适用边界**　核对映射是从原位置到排序后位置还是反向。生产输入可能集中在少数键，空组也不应从输出中消失。重新计入排序、热点、恢复顺序及空组初始化的代价。

**原始出处**　[有序专家 ID 的边界计数](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/moe_init_routing_story/README.md#L658) · [演示数据的分布约束](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/moe_init_routing_story/scripts/gen_data.py)

有序输入与反向恢复的应用　[昇腾 MoE 重排与反重排](https://www.hiascend.com/zh/developer/techArticles/20250702-1)

**关联方法**　[由重复写契约推导唯一结果所有者](../methods/parallelism/conflicting-writes.md) · [利用已成立的顺序或边界消去搜索](../methods/decomposition/ordered-metadata.md)
