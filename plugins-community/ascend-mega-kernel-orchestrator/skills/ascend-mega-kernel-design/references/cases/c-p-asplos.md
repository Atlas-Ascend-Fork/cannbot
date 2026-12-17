# 用独立地址解除假依赖，并移出循环不变量

**对象与条件**　相邻 tile 的临时地址发生复用，同时有一份输入与循环索引无关。来源为 ASPLOS 2025 Ascend 架构研究 §5.1 的 Add–ReLU 实例，适用芯片代际随原研究。

**实现与观察**　前后轮使用相同 UB 地址会限制异步搬算。分置临时缓冲解除地址依赖，再把与循环迭代无关的数据搬出循环。前一动作改变可流水性，后一动作减少工作量。

**替代与失效条件**　独立地址需要额外容量，加载提前仍应保证数据没有别名写入。两个动作填同一空档时收益无法逐项相加；作者的加速范围不能替代目标 950PR 实测。

**证据范围**　论文作者的实现与实验讨论。 [原论文 §5.1](https://grace-liu.github.io/static/papers/25-ASPLOS-ascend.pdf#page=9)

**关联方法**　[把局部发布和最终释放分成两个事件](../methods/synchronization/partial-publication.md) · [检查微观冲突是否足以推翻模板](../methods/performance/bank-contention.md)
