# CANNBot-DSL 算子实现参考索引

## 适用范围与使用原则

本文为算子实现阶段提供参考资料索引，适用于不同计算类型、数据访问模式和执行结构。需求与数值契约以本轮规格为准，算法与执行结构以 DESIGN 为准，验证采用已交付的测试工程。本文不新增验收项或固定阅读、探针及报告要求。

根据 DESIGN 中的执行角色、计算与访存特征，选择直接相关的指南、样例和 API。可复用版本与适用条件一致的已有知识和验证证据；涉及多个机制时组合查阅，无需通读全部条目。

路径约定：

- `docs/`、`samples/` 相对本轮 DSL 参考仓；根目录由节点任务或环境报告确定。
- `references/` 相对 `cannbot-dsl-best-practice` Skill 根目录。
- 接口及行为以本轮解释器实际加载的 DSL 版本为准，版本核对遵循《运行工具》。索引与安装版本不一致时，通过当前版本目录定位对应资料。

本文按实现机制组织，条目不构成能力清单。未列出的机制从 `docs/zh/guide/README.md`、`docs/zh/api/index.md` 和当前样例目录检索，不据索引缺项判定能力不支持。

## 执行结构参考

执行角色由 DESIGN 确定。本节用于定位对应编码结构，不重新开展算法选型。

| 执行结构或实现主题 | DSL 指南 | 最佳实践 |
| --- | --- | --- |
| 公开入口、Host、Kernel 与编译组织 | `docs/zh/guide/first-operator.md` | `references/overall-implementation.md` |
| Vector 寄存器向量计算、掩码与类型转换 | `docs/zh/guide/add-simd.md`、`docs/zh/guide/vector-registers.md` | `references/patterns/vf.md` |
| SIMT 线程、动态索引与线程协作 | `docs/zh/guide/gather-v2-simt.md`、`docs/zh/api/simt/index.md` | 按涉及的布局、搬运、同步主题查阅 |
| Cube 分块、K 累加及 Cube/Vector 协同执行 | `docs/zh/guide/cube-and-mix.md` | `references/patterns/cv-fusion.md`（需要 CV 时） |
| AICPU 调度与任务元数据 | `docs/zh/guide/aicpu.md`、`docs/zh/api/aicpu/` | `references/patterns/aicpu-load-balance-metadata.md` |
| 通信与计算协同 | 当前 `samples/mc2/` 下的 README 及其引用接口 | 按当前方案涉及的通信、存储与同步机制定位 |

参考资料中的元数据、通信、kernel 划分或流水策略仅在符合当前设计时采用。

## 计算与数据访问参考

| 实现机制 | 主要参考 | 补充参考 |
| --- | --- | --- |
| 动态 shape、运行期标量、编译特化与程序复用 | `docs/zh/guide/jit-arguments.md` | `references/patterns/compilation-launch.md` |
| Python/DSL 边界、循环、条件和作用域 | `docs/zh/guide/type-system.md`、`docs/zh/guide/control-flow.md` | `docs/zh/api/language/` |
| 广播、转置、分形、stride、切片、尾块 | `docs/zh/guide/data-and-layout.md` | `references/patterns/layout-tail.md`；实际 Tensor/搬运 API |
| GM/片上搬运、gather/scatter、原子写入 | `docs/zh/api/data-movement/index.md`；按实现域查 `docs/zh/api/compute/atomic/` 或 `docs/zh/api/simt/memory/`、`docs/zh/api/simt/atomic/` | `references/patterns/memory_optimization.md`；同访问模式样例 |
| Buffer、RingBuffer、workspace、别名与资源复用 | `docs/zh/guide/onchip-memory.md` | `references/patterns/channel-buffer.md`、`references/patterns/workspace.md` |
| 核内/跨核同步、归约合并、阶段屏障、Cache 可见性 | `docs/zh/guide/synchronization.md` | `references/patterns/synchronization.md`；实际同步 API |
| 归约、扫描、排序/选择、索引等计算原语 | `docs/zh/api/compute/index.md`、`docs/zh/api/simt/index.md` | 按运算与数据依赖检索当前样例的 README |
| dtype、量化、饱和、舍入、pack/unpack、精度链 | `docs/zh/guide/data-types.md`、`docs/zh/guide/vector-registers.md` | `references/patterns/vf.md`；实际转换/计算 API |
| 多阶段融合、循环状态、预取与排空 | DESIGN 的阶段与状态定义；`references/overall-implementation.md` | 涉及 CV 时查阅 `references/patterns/cv-fusion.md`，并结合缓冲/同步主题 |
| Host 输入校验、框架接入、导出与资源释放 | `references/patterns/host-validation.md`、`references/patterns/compilation-launch.md` | 按需查阅 `references/patterns/torch-registration.md`、`references/patterns/aclnn-adaptation.md`；`docs/zh/guide/aot-packaging.md` |

## 样例选择与复用

1. 优先检索当前 `samples/` 的目录与 README，定位同类运算；缺少同型样例时，依据关键计算、访问模式、状态与同步关系选择相近实现。`vector/`、`matmul/`、`attention/`、`mc2/` 为常见分类入口，不代表完整支持范围；递推、融合、量化或索引机制可能出现在其他类别中。
2. 先读 README 的目标版本、dtype/layout、支持域和调用前提，再读相关源码片段。整体组织问题重点查阅公开函数、Host、Kernel 与编译构建函数；局部机制问题重点查阅相关数据的生产、消费、同步及边界处理。
3. 可以从不同样例分别借鉴搬运、计算或归约，但先核对它们在当前方案中的布局、执行角色、生命周期和同步前提是否相容。样例名称相近不代表整套算法、接口或调度可直接复用。
4. 没有同型样例时，依据对应执行角色的入门指南建立代码结构，再按 DESIGN 和公开 API 组合。保留设计中的计算引擎与执行结构；不得以参考样例的复杂度作为替换既定实现路线的依据。具体缺口在现有实现报告中简记，不新增参考清单或报告。

不直接套用样例公式、tile、核数、缓冲深度、支持域、额外 kernel 或依赖；只采用适用的 API 写法与结构。文档与样例有差异时按实际安装版本核对，组合行为仍未知时才做必要的最小编译或定向设备验证，不要求逐 API 编写独立探针。

## 问题诊断参考

| 现象 | 排查重点 | 参考路径 |
| --- | --- | --- |
| 构图或编译失败 | 类型、作用域、编译期与运行期边界、接口及资源约束 | `docs/zh/guide/debugging.md`、`docs/zh/guide/limitations.md`、`docs/zh/guide/type-system.md`、`docs/zh/guide/control-flow.md` |
| 结果整体错误或仅部分核正确 | 任务映射、有效视图、地址计算及搬运方向 | `docs/zh/guide/debugging.md`、`docs/zh/guide/data-and-layout.md`、`docs/zh/api/data-movement/mem-copy.md` |
| 尾块、特定 shape 或 dtype 错误 | 有效访问范围、mask、对齐与类型转换 | `references/patterns/layout-tail.md`、`references/patterns/vf.md`、`docs/zh/guide/data-and-layout.md` |
| 多核执行偶发错误或状态更新不稳定 | 缓冲生命周期、全部消费方、同步参与集合及 GM Cache | `docs/zh/guide/synchronization.md`、`references/patterns/synchronization.md`、`references/patterns/channel-buffer.md` |
| 数值误差超出容限 | 中间精度、累加次序、cast 和数值相消，按固定参考诊断 | `docs/zh/guide/debugging.md`、`docs/zh/guide/data-types.md`、`references/patterns/vf.md`；具体操作从 `docs/zh/api/compute/index.md` 定位 |
| AIC/AIV 异常 | 异常报告、访问范围、生成代码与源位置 | `docs/zh/guide/aic-error-debug.md`、`docs/zh/guide/ascendc-dump.md` |
| 数值正确但实现不符合设计 | 实际数据流、计算引擎、任务分发和同步是否落实设计承诺 | 本轮 `design/doc/DESIGN.md`；编码结构参考 `references/overall-implementation.md`，涉及 CV 时参考 `references/patterns/cv-fusion.md` |

根据当前版本和具体问题选择诊断工具，诊断代码及临时产物与正式源码分离，交付前清理诊断改动。诊断过程保持已验收测试、Golden 和精度阈值不变；工具列入索引不构成额外测量、导出构建或完整回归要求。

## 单文件代码组织示意

以下为代码职责划分示意，具体实现依据 DESIGN 和当前版本公开接口确定：

```text
模块顶部：所需导入、明确来源的支持域与常量
@kernel：设计中的设备计算、搬运和必要同步，按需用 @jit 分段
@host run(...)：绑定本次参数，在函数体内直接启动 Kernel
build_program(...)：集中构造与 Host 参数对应的编译规格
公开 Python 入口：校验元数据 → 配置 → 分配输出 → 调用编译程序 → 返回结果
@export（沿现有交付契约）：与运行共用构建逻辑
```

公开参数、Host 形参与编译规格应保持对应关系；计算与数据流按设计实现，代码组织在设计授权范围内自主确定。实际编译、设备验证和交付沿用现有流程。
