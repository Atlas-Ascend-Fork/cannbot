# 用保序键和粗细分桶定位第 k 项

**证据范围**　固定提交的 Ascend 代码

**来源与观察**　DeepSelect 的 Ascend BF16 核心通过保序变换与高、低字节桶计数定位截止分数。该版本对按值排序、按下标排序另有限制，原实现的并列及返回顺序须按所引版本解读。

**对手与变化**　先定义比较顺序，包括 NaN、±0、并列下标及输出顺序。把值映为该顺序下的整数键，计数高位桶直到累计数覆盖 k。接纳严格领先的桶，只细分跨过 k 的桶。阈值相等的记录按契约补足，再恢复全局下标和次序。与全排序、各分块保留前 k 后归并作比较。

**解释和适用边界**　按键分桶可用专用直方图或普通向量分块计数。比较计数暂存、未决桶的再读及最终重排。若所有记录的高字节相同，首遍没有筛除效果。若要求返回全部并列，固定 k 个位置可能不够。源代码支持机制，其他分布或 SKU 的收益待证。

**原始出处**　[截止桶计数和细化](https://github.com/deepseek-ai/DeepSelect/blob/e90f113014a2b8ad49082ecc4829c4511b1e9c13/csrc/ascend_kernels/bf16/kernel_body.h#L326-L449) · [返回下标与次序约束](https://github.com/deepseek-ai/DeepSelect/blob/e90f113014a2b8ad49082ecc4829c4511b1e9c13/README.md)

选择结果的接口限制　[接口与基准](https://github.com/deepseek-ai/DeepSelect/blob/e90f113014a2b8ad49082ecc4829c4511b1e9c13/README.md#L13-L59)

**关联方法**　[把全排序缩为可证明安全的淘汰](../methods/algebra/selection-pruning.md)
