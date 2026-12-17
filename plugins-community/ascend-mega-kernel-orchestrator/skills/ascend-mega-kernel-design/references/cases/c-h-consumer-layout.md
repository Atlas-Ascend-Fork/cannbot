# 窄投影直接形成短轴归一化的消费布局

**证据范围**　固定设计文档

**设计机制**　为每个投影结果给出逻辑坐标到物理地址的映射。沿下一段归一化的规约轴列举连续读区间，与矩阵结果的自然导出次序比较。可选生产端直接按目标布局导出、片上单独重排、保留原布局分段读取。

**改选依据**　同时统计导出粒度、重排读写字节、消费者跨步读取和活跃 buffer。若中间张量也是公开输出，保留它要求的布局或另计一次转换。目标硬件是否支持这种导出与片上转置分别核实。

**来源记录**　CANN Recipes hc_pre 的多通道窄投影与短轴归一化对布局的偏好不同。原稿解释矩阵结果形状和 stride 怎样影响下游访问，未独立测量各条重排路径的时延。

**原始出处**　[DeepSeek V4 PyPTO 算子指南](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/docs/models/deepseek_v4/deepseek_v4_pypto_operator_guide.md#L200)

下游所需的轴顺序　[K 轴处理](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/ops/pypto_python/impl/hc_pre_pypto.py#L149)

**关联方法**　[让上游直接生成下游的消费布局](../methods/memory/producer-layout.md)
