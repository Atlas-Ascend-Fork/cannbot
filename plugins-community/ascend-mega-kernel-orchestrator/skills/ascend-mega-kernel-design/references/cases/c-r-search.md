# 按骨架搜索并由输出区约束输入

Ansor 将结构骨架与族内采样分开；Welder 用 tile 依赖决定相邻算子的覆盖和内存访问。迁移时先保持两个不同的边界状态或所有者，对其再挑有限 tile。按相同输入列工作量、驻留、重复读取和最慢组的开销。若区间重叠，保留两案及其翻转条件。实测排名还需要同口径设备计时。覆盖区若有重叠，融合可能造成重复计算。

[OSDI 2023 论文与演讲材料](https://www.usenix.org/conference/osdi23/presentation/shi)

**关联方法**　[从不可区分的输入扩展摘要](../methods/algebra/summary-refinement.md)
