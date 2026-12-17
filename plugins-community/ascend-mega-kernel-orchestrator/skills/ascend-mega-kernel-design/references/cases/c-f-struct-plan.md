# 为稀疏索引映射确定复用期和失效条件

**证据范围**　官方 API 版本约束

**来源与观察**　cuSPARSE SpMM/SpMV 的部分算法可在重复计算相同稀疏结构时复用预处理，不同接口各自规定结构、workspace 与可变参数。

**对手与变化**　先列出映射所依赖的索引内容、形状、布局、操作方向及工作区代次，确定谁能保证有效期。只变数值且映射与数值无关时可复用。比较直接计算、每次重建、缓存至结构失效三案。准备耗时 p、每次校验 v、使用映射每次节约 Δt，R 次有效使用需满足 `R·(Δt−v)>p`。

**解释和适用边界**　同一 shape、同一地址上原地改过索引，旧映射仍会错。若并发调用复用工作区，旧读者完成前应保留其代次或独立分配。缺少结构版本或有效期保证时，比较重新检查、重建和直接遍历的代价。目标型号的存储占用、并发约束和耗时需独立确认。

**原始出处**　[稀疏矩阵乘的预处理条件](https://docs.nvidia.com/cuda/archive/13.1.0/cusparse/index.html#cusparsespmm) · [稀疏矩阵向量乘的复用条件](https://docs.nvidia.com/cuda/archive/13.4.2/cusparse/index.html)

**关联方法**　[利用已成立的顺序或边界消去搜索](../methods/decomposition/ordered-metadata.md) · [分离结构与数值，判断准备工作能摊销几次](../methods/decomposition/preparation-reuse.md)
