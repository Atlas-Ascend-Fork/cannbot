# 张量分块反传决定融合的驻留层

**对象与条件**　OSDI 2023，Welder 的 GPU 编译框架，实例涵盖多算子计算图。

**实现与观察**　作者算法先假设两个算子在选定层共享一块数据，再从输出 tile 沿表达式逆推各上游输入区域，估算流量和片上活跃占用。多输出在共有祖先处的形状要求若不一致，可放弃此次连接。

**替代与失效条件**　融合前后要算遍历整个输出空间的总流量。稀疏或带步幅时给覆盖区保守包围可夸大实际需求；并行度或容量不足也会让省流量的 tile 不可用。论文方法并未给本题的 NPU 成本常数。

**证据范围**　代码框架的作者论文，算法机制与目标平台上的预期收益分别记录。 [Welder §4，tile propagation 与流量/驻留估算](https://www.usenix.org/system/files/osdi23-shi.pdf#page=5)

作者实现　[复现分支](https://github.com/microsoft/nnfusion/tree/osdi2023welder)

**关联方法**　[从消费者反推生产覆盖区](../methods/decomposition/consumer-coverage.md) · [保持公式固定只改变交接位置](../methods/memory/handoff-location.md) · [让共享的物理操作数跨两个消费者保活](../methods/memory/shared-operand.md)
