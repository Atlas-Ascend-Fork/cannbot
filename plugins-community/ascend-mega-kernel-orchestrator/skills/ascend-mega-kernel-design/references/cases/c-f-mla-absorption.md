# 改变线性投影与历史序列的收缩顺序

**证据范围**　模型论文的实数公式、参考代码的缓存分支、固定版本推理后端的分派

**从公开输出造两案。** 设一枚 head 的历史内容表示为 C[L,r]，K=CWk，V=CWv，其中 Wk、Wv 均为 [r,d]。对 q 行查询，展开路径算 QKᵀ，将内容分数和位置分数相加，按契约缩放、施加 mask 并求概率 P，再算 PV。吸收路径分别用 (QWkᵀ)Cᵀ 和 (PC)Wv 替代内容打分与值聚合。两处只在各自线性子图内换括号。解耦的 RoPE 分量保留自己的打分和缓存。若中途 K/V 或概率的舍入对公开输出有约束，验证两种实际累加路径及误差，必要时只保留有数值依据的一支。[V2 论文附录 C](https://arxiv.org/html/2405.04434#A3)

**为重叠负载域登记对手。** 两案均可登记同一 q、L。若本次调用只有压缩历史且全部位置均有效，展开路径每 head 需 2Lrd+2qLd 次 MAC，吸收路径需 2qrd+2qLr。q 增大时可摊薄展开，L 很长且 q 很少时，搬运按头展开的历史可能更贵。因果或稀疏输入按实际 query–key 对重算。若已持有可复用的展开缓存，第一项只计当期新增工作；若计算需读多份缓存、跨多个请求重用同一权重或跨 head 共享 C，另按冷暖状态与真实读者数算物理字节。结果用于选择值得细化的模板，性能分界需要本地证据。

**实现和分派的证据范围。** DeepSeek‑V3 参考实现的 naive/absorb 是配置选择，分别分配每头 K/V 或压缩内容与位置缓存。切换要核对已有历史的表示及迁移成本。vLLM v0.9.2 的该版后端把本轮只调度一枚 token 的请求归到 decode 组，与其余请求分开执行；这个分组包含后端能力限制。代码未给出 Ascend 各 shape 的最快切换点。[V3 两种缓存](https://github.com/deepseek-ai/DeepSeek-V3/blob/main/inference/model.py#L408-L413) · [V3 计算路径，main 核对日 2026-12-08](https://github.com/deepseek-ai/DeepSeek-V3/blob/main/inference/model.py#L437-L462) · [vLLM v0.9.2 分组](https://github.com/vllm-project/vllm/blob/v0.9.2/vllm/v1/attention/backends/mla/common.py#L361-L384)

**关联方法**　[收缩顺序](../methods/algebra/contraction-order.md) · [公开舍入和缩放的边界](../methods/algebra/scaling-boundary.md)
