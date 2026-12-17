# 把随权重固定的系数合入投影准备

**证据范围**　固定提交的代码机制

**来源与观察**　DeepInfer 的 mHC 准备路径展示静态参数与投影结合，输出还依赖输入二次统计。代码明确了参数与每个 token 输入的边界。

**对手与变化**　基线逐 token 应用同一权重变换；另一条路线准备时合入随权重固定的系数，并安排投影和统计的读取关系。

**解释和适用边界**　权重可变时必须重做准备。舍入或输出精度要求不允许移动的尺度应另留。此处能支持机制，单项性能收益和作者主观动机均未知。

**原始出处**　[静态系数与投影的准备边界](https://github.com/deepseek-ai/DeepInfer/blob/68f0edbe7f273b2465303b014a5b763b0d3643df/deepinfer/model_executor/models/v4_modules/mhc_ops.py#L87-L129)

**关联方法**　[改变收缩次序，按输入规格比较有效形状](../methods/algebra/contraction-order.md) · [把与迟到状态无关的准备移出关键链](../methods/decomposition/shared-preparation.md) · [把缩放移动到满足精度约束的边界](../methods/algebra/scaling-boundary.md)
