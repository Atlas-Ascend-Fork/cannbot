# 按阶段区分成本模型覆盖与整条通路可行性

把两条候选拆到至多跨越一次数据交接的阶段。每段列物理单元、输入布局、字节、服务量和模型覆盖范围。对未覆盖的 C↔V 交接保留符号代价，求哪一段效率或哪笔交接开销会翻转排序。单个阶段有模型或两个组成操作各有接口时，整条组合仍需证明地址可达、目标 dtype 与布局、可见范围及末读。若共享 buffer 条件缺失，用显式物化或逐目的地传输作为有代价的对手。

**证据范围**　CANN 理论评估工具文档按纯 Vector 和 OpModel 支持范围分流，适用性取决于设备实现及数据布局。文档提供静态接口和成本覆盖证据。

[cannbot-skills 的理论性能估算技能](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-theoretical-performance-estimation/SKILL.md)

建模入口与性能分析的职责　[OpModel 从公式开始](https://gitcode.com/cann/cannbot-skills/blob/a67d8ae68e431b44accec6882f6b97078c38fa39/ops/ops-theoretical-performance-estimation/ops-opmodel-toolkit/references/agent-dag-opt/formula-entry.md) · [性能优化工作流的分析节点](https://gitcode.com/cann/cannbot/blob/8aee9c7db2f27823562a376e5f054127d976e81a/plugins-official/ops-perf-optimize/skills/ops-perf-analysis/references/analysis-execution.md)

第三方入口与版本固定的实现资料。核对本地安装状态和支持的工作类型后再引用。　[CANN 理论评估 skill](https://gitcode.com/cann/cannbot-skills/tree/master/ops/ops-theoretical-performance-estimation) · [CANN 性能优化插件](https://gitcode.com/cann/cannbot/tree/master/plugins-official/ops-perf-optimize) · [CANN 估算 skill](https://github.com/hicann/cannbot-skills/blob/master/ops/ops-theoretical-performance-estimation/SKILL.md) · [固定提交的 SKILL.md](https://github.com/Ascend/agent-skills/blob/9434ac7976b3a2e19d2063fdab12c75c91b054d7/skills/ascendc-operator-performance-optim/SKILL.md)

**关联方法**　[核对每条通路的执行保证与组合条件](../methods/performance/path-evidence.md)
