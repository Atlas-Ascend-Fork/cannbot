# 按最终可消费结果界定通信与收尾时间

**对象与条件**　DeepEP-Ascend README（2026-12-06 查阅），950DT、外部克洛斯网络 PoC，多卡 EP 通信。

**实现与观察**　作者在 EP≤32 的 dispatch 测试中报告约 90–95% 有效载荷带宽上限；列出的曲线计 issue 和 drain，未纳入 epilogue。combine 又含本地归约，HBM 流量随之变化。

**替代与失效条件**　比较整批收齐后归约与分片可见即局部归约时，逐片标记源端发出、目的端到达、下游可见和最终重排或归约完成。两案都用最后一个公开结果可读作为终点，并计入跨执行序列同步以及与通信争用的 HBM 字节。异步句柄返回时刻只标发起侧进度。跨卡拓扑、负载分布和收尾边界不相同则不外推数值。

**证据范围**　版本随主分支，源作者测量和条件声明。 [DeepEP-Ascend 的性能口径](https://github.com/deepseek-ai/DeepEP-Ascend#performance)

**关联方法**　[把在途请求上限加入供数候选](../methods/performance/inflight-requests.md) · [分别定义通信发出、完成和下游可消费](../methods/synchronization/communication-completion.md) · [按方向调整通信与计算的首尾切块](../methods/tiling/asymmetric-chunks.md)
