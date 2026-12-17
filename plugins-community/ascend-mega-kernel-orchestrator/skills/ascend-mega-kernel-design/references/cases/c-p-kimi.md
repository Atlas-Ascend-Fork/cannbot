# 将共享准备移出串行状态链

**可在映射单元前提出的公式分支。** 对每个块用两种入口状态做替换，检查哪些中间表达式保持相同。若某项只读块输入，再问多少个独立状态分片会重复消费它，分别登记现场计算和一次计算多处分发。这个判据先给出可比的依赖图，随后才决定准备放在哪个单元、是否分两次启动、物化如何计时。

**对象与条件**　CANN Samples 的 Kimi Delta Lite 固定实现。默认 B=32、H=1、S=65536、D=128、块长 32，逐通道门控、零初态。

**实现与观察**　先按是否读取串行入口状态将每块的工作分成两组。输入独立的准备可由一名写者先算并向读者发布，或由各读者在取得状态时各自计算。具体案例中四个值维分片共享 W。作者把相应准备前移，状态路径同时改了发射、写回与每块矩阵乘数。由 v2 到 v3，Prepare 的中位数约 4766→4951 µs，StateOutput 约 9559→6544 µs，两个 kernel 的中位数相加减少约 19.8%。

**替代与失效条件**　每位所有者自己计算可少一个共享对象的发布，却增加状态关键链；全量前移增加的准备时间在此例可接受。不同输入契约、末态精度或限定一次启动时必须重算。多项同时变化，不能将 19.8% 单归因于 W。

**证据范围**　作者条件测量与实现解释；无同一改动在当前新题上的测量。 [版本演进与测量](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/kimi_delta_attn_lite_story/README.md#L1279) · [分片与存活资源](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/kimi_delta_attn_lite_story/README.md#L1128)

**关联方法**　[保持公式固定只改变交接位置](../methods/memory/handoff-location.md) · [把只有输入依赖的重活移出最晚到达的链](../methods/scheduling/hoist-independent-work.md)
