# 精度红线与判定

精度等价按原公开语义、冻结 golden/比较器与阈值判定；`implementation_mode=exact` / `substitution_policy=forbidden` 仅约束按冻结方案忠实实现、不替换 route，**不等同于输出逐位一致**——只有用户或算子原契约**显式**要求逐位一致时才须逐位一致，默认不得把逐位一致（`mere==mare==0`）写成隐含门槛阻断精度等价优化。内部乘法 dtype、执行引擎或分解补偿可以调整，不能因此改变公开 dtype、放宽阈值或跳过具有语义的中间舍入边界。低精度补偿只是待验证的实现路径，代数推导或部分样例通过不代表全部 case 达标；`strict_pass` 也不自动表示逐位一致。涉及核内按行/按元素并行改写时，回归验证须同时覆盖“每核工作量等于单核线程数”和“多一行/多一元素”的边界并比较全部输出，避免仅测小样例遗漏整行漏算。

精度 FAIL 不是全局终止信号。先在未改动原始输入上，以同 case、seed、比较器、环境和构建身份复现：

| 对比结论 | 分类 | 工作流动作 |
|---|---|---|
| 原始实现同样失败，候选签名/误差不恶化 | `known_baseline_failure` | 候选 `conditional_pass`，继续 |
| 原始失败、候选改善或通过 | `improved_baseline_failure` | 继续 |
| 原始通过，候选失败；或原始失败但候选恶化 | `new_or_worsened_failure` | 修复或淘汰该候选；其他候选和当前基线继续 |
| 尚未得到可信对照 | `under_diagnosis` | 持续诊断，禁止冒充基线失败 |

`strict_pass` 要求全部 PASS。`conditional_pass` 要求全部原始 PASS case 仍 PASS、每个已证实基线失败不恶化、没有新失败。基线失败始终保留在后续集合中，不得删 case、放宽阈值或换 golden 来制造通过。

AscendC 功能与精度故障用 `ascendc-precision-debug` 定位。DSL 优先核查[编译、布局与同步](cannbot-dsl.md#功能与稳定性)。调优循环中由主 Agent 诊断和归类，每验证一个假设都用 `progress --kind diagnosis` 记录证据、排除项和下一步。

精度诊断没有自动停止预算，只在问题被解释并分类、候选被修复/淘汰或确有外部资源 blocker 时结束。任何候选失败都不得把已经可信的 baseline 或其他候选连带终止。

状态工具同时设置机械护栏：以 `known_baseline_failure` 或 `candidate_precision_regression` 作为 `finish --status failed|blocked` 的原因会被拒绝；前者应继续为 `conditional_pass`，后者应淘汰/修复对应候选后继续。

## 功能验收记录

基线和最终实施可在各自目录登记 `acceptance-run-manifest.json`，分别替代 `functional-acceptance.md` 和 `final-functional-regression.md`。若同时提交含 `execution` 和 `results` 的结构化记录及旧报告，以结构化记录校验为准。原有报告及非此格式的旧日志仍可使用，保留实际测试原件。已证实的基线失败及 `conditional_pass` 等情况只登记原报告与对照证据，不能改填 PASS。

- `command` 记录实际命令。`collection` 在基线为 `functional_acceptance`，最终实施为 `functional_full`。
- `manifest`、`execution` 和逐例 `raw_evidence` 使用含绝对路径 `path` 和内容摘要 `sha256` 的引用。`manifest` 指向本次 `run-manifest.json`。`execution` 对 DSL 指向本阶段 `dsl-compile-evidence.json`，对 AscendC 指向基线的 `execution-identity.json` 或正式候选的符合性门禁。
- `results` 数组逐项记录 `target_soc`、`case_id`、`status`（`PASS`）及 `raw_evidence`，恰好覆盖冻结集合 × 目标 SoC。多例可共用一份非空测试日志，保留原 checker、输入与逐输出判据的对应关系。引用不能指向清单或执行身份文件。启用严格精度时另按[严格精度比较器](strict-precision.md)核验。

## 计算映射变更的精度评估

评估 Vector → Cube 等执行引擎迁移时，按本节比较原路径与候选路径的精度表现，结合运算逻辑和完整调用成本决定是否迁移。原生精度和补偿精度可作为不同实现路径，内部 dtype 不由公开 dtype 机械限定。

对转换前后的路径分别记录两侧操作数的实际 dtype/值域、分解与缩放、乘法和累加精度、归约/乘加顺序、中间舍入及最终输出转换。评估舍入与截断、动态范围、抵消及误差传播对最终输出的影响；不能跳过原计算图中具有语义的 Cast 边界或改变其舍入结果被下游消费的关系，也不能把代数恒等当作浮点等价证明。

复用同身份原路径的精度证据，在同 case、输入和冻结比较口径下，记录原路径与候选路径相对同一 golden 的误差及通过情况；必要时针对小系数、大值、抵消、尾块和舍入边界补充诊断，不改原冻结集合或阈值。候选尚未实现时，区分误差推导、已有实测与待验证风险，不捏造转换后的实测结论。精度结论须说明可行依据、关键未知或不满足原标准的证据；关键未知先做精度探针，已有可行依据的候选可进入实施验证，最终按真实精度验收及上文失败分类判定。

例如，共享 FP32 系数与 BF16 数据的加权组合 `Y = A·B`，可评估将系数拆为三路 BF16 残差：`A0=BF16(A)`、`A1=BF16(A-FP32(A0))`、`A2=BF16(A-FP32(A0)-FP32(A1))`；三次 Cube 乘加复用同一 BF16 的 B，以 FP32 累加后按原输出边界转换。这为“三路 BF16 补偿 + Vector → Cube”提供待验证的精度路径，不能因系数原为 FP32 就直接排除。三路只是可选分解：两侧均为 FP32 时须另行推导交叉项及截断误差；FP16 的指数范围、微小系数、大值及抵消可能要求缩放、更多补偿或原路径回退。不能把单侧分解机械套用于所有 dtype，也不能预设任何三路实现必然通过精度。

## 严格精度模式

`strict_precision_mode=true` 时，候选须同时通过原精度标准和所选等级的三方比较。每轮尽量用逐字节一致的输入重跑原始 baseline 和当前候选，将两份输出与同一输入的 CPU golden 比对。难以核对输入字节时，尽量保持生成代码、参数和随机种子一致。

每轮使用功能验收子集，交付使用两份全集。输入与冻结记录一致时可复用参考输出。数据接口见[严格精度比较器](strict-precision.md)。
