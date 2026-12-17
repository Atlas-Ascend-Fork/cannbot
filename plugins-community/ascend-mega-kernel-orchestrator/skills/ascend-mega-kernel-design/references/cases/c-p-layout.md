# 按下游短轴归约选择上游投影布局

**对象与条件**　CANN Recipes Infer 固定 DeepSeek V4 PyPTO 指南，hc_pre 的前级矩阵与后级小矩阵处理。

**实现与观察**　消费端的轴顺序、连续存取和向量化需求反过来影响投影阶段的排列。新方案需同时追踪 bias、原始投影读者和最终输出的物理位置。

**替代与失效条件**　可在生产侧按消费布局输出，也可在本地重排。多读者偏好相反时，强行统一布局会使另一读者受损；公开接口布局不能随之改变。

**证据范围**　设计指南中的真实场景；这里提出的两案是可迁移对照，未给同条件独立消融。 [固定版本 hc_pre 指南](https://gitcode.com/cann/cann-recipes-infer/blob/3dba36afe20bc8b9ab55c04010282f31aebd6c8c/docs/models/deepseek_v4/deepseek_v4_pypto_operator_guide.md#L200)

**关联方法**　[移动格式转换到能够摊销它的边界](../methods/memory/layout-conversion.md)
