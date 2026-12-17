# 重复写入按目的地址恢复唯一写者

**证据范围**　作者工程实例

**设计机制**　先判定重合地址是求和、按原顺序覆盖，还是已保证唯一。比较直接写、按目的地址分组后局部归并、稳定选择最后写者。

**改选依据**　把额外索引整理、恢复次序和归并计入。保证唯一时直接写可能更快；要求确定性时按规定顺序验证重复项。

**CANN Scatter 以目的地址分组处理重复写入**　SIMT Scatter 专题，涉及多个输入项指向同一输出地址。对重复目的地不加约束地并行写会丢失接口要求。示例组织准备与按目的地分组的处理；设计者应从接口区分求和、稳定覆盖、输入唯一，分别挑选局部合并、确定最后写者或直接写。分组合法性必须以该算子真实约定为准。若题面保证索引唯一，新增排序或分组准备可能得不偿失；当前记录未给跨 shape 的耗时阈值。

**原始出处**　[CANN SIMT Scatter 示例](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/simt_scatter_story/README.md#L114)

**关联方法**　[按有效记录宽度选择离散访问机制](../methods/memory/gather-access.md) · [复用轴和最终写入轴相异时更换所有者](../methods/parallelism/transfer-ownership.md)
