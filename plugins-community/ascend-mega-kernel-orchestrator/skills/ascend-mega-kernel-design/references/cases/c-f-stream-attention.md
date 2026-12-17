# 用共同参照合并归一化权重与加权分子

**证据范围**　昇腾固定版本实现及性能故事

**来源与观察**　CANN FlashAttentionLite 样例以分块得分计算每行最大值、指数和，并在线更新由权重乘 V 得到的输出分子。全量得分作为私有中间；公共输出是归一化后的加权值。

**对手与变化**　直接写全量得分再取出消费，与保存每行最大值、指数和以及输出向量的路线竞争；合并非空块时，令 M 为两块的最大得分。每块的分子和分母各乘 `exp(m块−M)` 后再分别求和，最后仅作一次除法。

**解释和适用边界**　分子宽度随着值维增加而增加，需检查同一时刻片上存活量。资料包含多版优化，单独算法改写的净收益应另证。

**原始出处**　[分块权重与加权分子的合并](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/flash_attn_lite_story/README.md)

分块流量推导　[FlashAttention 的 IO 分析](https://proceedings.neurips.cc/paper/2022/hash/67d57c32e20fd0a7a302cb81d36e40d5-Abstract.html)

**关联方法**　[让局部统计在共同参照下合并](../methods/algebra/merge-statistics.md)
