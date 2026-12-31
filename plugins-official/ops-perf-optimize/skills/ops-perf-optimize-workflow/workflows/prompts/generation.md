# 基线内的用例生成

只有基线评估需要生成库存时才使用。复用已确认的输入、算子语义、接口和原测试。按[用例设计](../../../ops-perf-baseline-evaluate/references/case-generation.md)保留稳定 case ID、覆盖说明、可信 golden、比较器和阈值。原子保存库存和 `functional-generation.json`。

- `standard` 仅在 `FUNCTIONAL_MODE=generate` 时结合 `performance-full-cases.csv` 生成功能库存，调用 `attach-functional`，不得重选或缩减验收子集。
- `generalization` 缺库存时生成 `generalization-full-cases.csv`，每条同时具备性能输入和功能判据。满足目标数量与覆盖后调用 `attach-generalization`，两类验证使用同一库存。

把更新后的 manifest 交回主 Agent。已初始化状态时由主 Agent 同步。
