# 调整私有行距，分别给散写和整段执行定价

**对象与条件**　CANN Samples 的 BF16 RoPE＋ND2NZ，9589 指定仿真场景。

**实现与观察**　先从同时活跃的 lane 推出散写字节地址及 bank/subbank，比较保留布局、调整私有行距和上游直接生成另一布局。案例将私有 UB stride 从 96 改成 97，原来冲突的 scatter 落点错开。示例平均 scatter store 从约 56.93 到 10.05 周期，整个业务 VF 约 993 到 905 周期。

**替代与失效条件**　只改内部存储，GM 接口维持原样，新增容量按活跃行数、每行增加的字节和同时在途的副本计。约 5.7 倍的单指令变化没有按同倍数作用到整个 VF。对于已经把执行空档填满的方案，继续增加独立链可因寄存器或 VF 边界使收益反转。

**证据范围**　作者教程仿真约束；整算子与设备吞吐未由这组数字验证。 [步长和散写仿真](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/vf_data_transform_story/vf_data_transform_tutorials/bf16_rope_nd2nz/README.md#L103) · [相关 VF 收益反转](https://gitcode.com/cann/cann-samples/blob/a1f8eedd7d850480fb07d20951867df9d3e7473a/Samples/2_Performance/softmax_regbase_story/README.md#L97)

**关联方法**　[检查微观冲突是否足以推翻模板](../methods/performance/bank-contention.md)
