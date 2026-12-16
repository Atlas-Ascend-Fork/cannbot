## 2. 启动配置与输入冻结

用户提供并沿用的请求文件通过 `validate-request` 后直接复用。创建、修复或修改请求时，统一按下表收集输入。

常规启动按行序用原生表单询问「必须与用户确认」为「是」的项目。提示词已给出的值也回显供确认或更正。「按需」仅在行内条件成立时询问，「否」按取值规则收集。用户明确委托本次全自动执行时，沿用其指定值、约束和保留的确认点，按工程证据和表中默认值补齐其余项目，说明推断依据后继续。仅补问缺失、冲突或无法可靠判定的必需输入。无交互时报告阻塞项。

单独启用 `codex --yolo` 或 OpenCode `--auto` 仍按常规启动。Codex 用 `request_user_input`（或 `request_user_input_async`）按表序每批最多三题，收到答复后再发下一批。OpenCode 用 `question` 按表序提交。题目和选项用中文，脚本值仅用于写请求。表单待答、取消或答案不完整时停在接入阶段。只补问未定或受更正影响的项目。常规启动无法显示表单时，提示使用交互客户端或提供已确认的请求文件。

| 配置 | 必须与用户确认 | 取值与规则 |
|---|---|---|
| 算子代码目录（`CODE_DIR`） | 是 | “本次要修改哪个算子的代码？” 回显目录的绝对路径，允许更正。非 Git 目录按 `GIT_INIT` 处理。 |
| 优化目标（`OPTIMIZATION_OBJECTIVE`） | 是 | “这次优化做到什么程度算完成？” 固定轮数（`fixed_rounds`，默认 5 轮），或达到性能指标（`target`，写明指标、比较方向、数值、单位及逐条或整体达标，可选最大轮数）。 |
| 优化用例（`PERFORMANCE_CASES`） | 是 | “这次要优化哪些性能用例？” 展示文件路径和范围。标准调优需要实际的性能用例 CSV，仅选部分用例时传入对应子集。泛化调优还可选择“自动生成本次泛化用例”。 |
| 功能用例模式（`FUNCTIONAL_MODE`） | 是 | “用哪些用例验证修改后的结果正确？” 选“自动生成功能用例”（`generate`）、“复用性能用例作为功能用例”（`reuse_performance`）或“提供外部功能用例”（`existing`，需文件或目录路径）。全自动时优先沿用工程中适用的功能用例，其次复用具备正确性校验的性能用例，否则生成。泛化调优固定复用性能用例，若要独立功能用例，需确认是否改为标准调优。 |
| 严格精度（`strict_precision_mode`、`strict_precision_level`） | 是 | 常规启动分两张独立问卷。第一张只问是否开启：「关闭（推荐）」「开启」。开启会增加与原始基线的精度对比，可能缩小可选优化方案的范围。收到开启答复后，先展示下方[等级表与算法](#严格精度等级表)，再发第二张问卷：「L2（默认）」「L1」「L0」「自定义」（按钮不足时在题干列全，支持自由填写）。关闭则继续下一配置项。全自动未指定时关闭，已指定开启且未选等级时用 L2。 |
| 代码检视 | 是 | “优化完成后，是否检视本次代码修改？” 全自动未指定时跳过。 |
| 知识回流 | 是 | “是否保存本轮优化经验供后续调优使用？” 需要（建议）／不需要；预计额外耗时约半小时。全自动未指定时采用需要；已有选择直接复用。 |
| `DIRTY_POLICY` | 按需 | 检测到未提交/暂存区改动时，常规请求询问用户，全自动执行未指定处置时采用 (b)（基线 = 原工程已提交状态，脏改动不进基线）：`(b)` 留在用户工作树（默认，附"脏文件 ∩ 算子闭包"交集警告；优化任务在自己 worktree 内进行，绝不使用用户工作树）/`(d)` 存 patch 后丢弃全部更改 /`(c)` 终止；随 request 冻结 |
| `GIT_INIT` | 按需 | `code_dir` 非 git 仓时必问：是否允许原地 `git init`（只新增 `.git`，可逆）；同意则基线评估定稿时初始化并首 commit 作基线，拒绝则直接终止流程 |
| `BACKEND` | 否 | ascendc（旧请求默认）或 cannbot_dsl；输入身份，不以文件后缀推断 |
| `DSL` | 否 | DSL 必选 repo_root、entrypoint=module:callable、execution_mode=jit或aot；默认 workload_scope=network_cases |
| `TARGET_SOCS` | 否 | 本次实际用于验证的 SoC 列表；识别现有目标设备的 `NpuArch` 和具体型号，在可用设备上验证，代码按同族泛化，不得新增具体型号专属门禁 |
| `SCHEDULE_POLICY` | 否 | **按需开启**（默认不冻结）：仅当候选方案涉及跨 tile、多 engine 或异步缓冲复用时，经 `create-request --schedule-policy` 或 request 字段显式启用；历史缺字段保持旧协议，不在恢复时偷偷升级。适用性与证据见 [调度契约](../../ops-perf-acceptance-criteria/references/async-schedule-contract.md) |
| `TUNING_MODE` | 否 | `standard`（默认）或 `generalization`；属于输入身份 |
| `SEARCH_POLICY` | 否 | 新请求默认 `{"id":"architecture_search_v1","version":1}`；每轮一个方案，测量驱动参考晋升与架构重规划，见 [搜索决策](../../ops-perf-acceptance-criteria/references/architecture-search.md)。搜索不改变用户目标或轮数 |
| `PERFORMANCE_REFERENCE` | 否 | 每 case 对标来源与目标比例，见 [基线评估](../../ops-perf-baseline-evaluate/references/baseline-evaluation.md)；通过 `--performance-reference <json>` 固化，旧任务保留原始实现对比 |
| `REFERENCE_PERF` | 否 | 可提供同算子、同族更优实现或竞品的 `case_id,ref_total_us` CSV，也可提供参考实现工程供同协议采集。分析时以实测与参考的差距为锚点，缺省使用算子内在最小成本 roofline。 |
| `PYTHON_ENVIRONMENT` | 否 | Python 可执行文件及可选激活命令；创建 request 时记录实际版本 |
| `CANN_ENVIRONMENT` | 否 | 环境加载命令；用户选择当前环境，或全自动执行已核实当前 CANN 环境可用时，写 `inherit` |
| 竞品性能来源（`COMPETITOR_PERF`） | 按需 | 泛化调优缺少竞品性能文件时询问来源。全自动执行可沿用已配置且可用的竞品采集环境。CSV 支持 `case_id,gpu_total_us` 或 `testcase_name,gpu_time_us`，允许在泛化用例接入后用 `attach-competitor` 补交。 |

泛化用例与竞品数据接入时，脚本仅机械校验 ID 精确覆盖与数值为正，**不校验参考实现的语义正确性**：接入前必须对采样 case 做 golden 链数值交叉验证（掩码方向、单位、重复计算等语义误读会把整个优化方向带偏），交叉验证证据随 request/manifest 归档。

用例与竞品 CSV 的 `case_id` 约定：优先读 `case_id`/`id`/`case`/`name` 列；均缺失时按数据行位置编号 `row-{Excel 行号}`（首个数据行为 `row-2`，表头占第 1 行）。该约定在 freeze（`prepare_case_sets.case_id`）、搜索（`search_policy.case_ids`）等所有模块一致生效，不要自造 `row-1` 起数或其他编号。

泛化模式固定记录默认目标 1000 条、geomean ratio ≥ 1.0、min ratio ≥ 0.6、内层最多 3 轮和外层最多 2 次；这些值进入 request/manifest，不能只留在对话中。

`fixed_rounds` 执行写入请求的轮数。`target` 按 `metric + comparison(ge/le/eq) + value + unit` 判断达标，指标必须能从本工作流的落盘性能证据计算；可选 `max_rounds`，不提供时不设隐式轮次上限。达到目标即结束性能循环；目标未达时，只有所有仍可能填补差额的合法方向均有不可行证据，或显式停止条件到达，才能结束。零方案、连续无收益或未能外推的诊断仿真不满足这一条件，具体判定以 [workflow-contract.md](workflow-contract.md) 为准。性能轮次或目标不会截断尚未完成的精度诊断。

**验收口径（scope）按用户目标冻结，禁止隐式改写**：`target` 目标必须携带 `scope: per_case | aggregate`。用户给出逐 case 底线（如逐 case `gpu/npu ≥ r`、逐 case 目标耗时）时，`scope` 必须为 `per_case`：达标判定以 `performance-targets.json` 的逐 case 目标为准（机器按收敛账本核对），`metric/value` 只是对底线的描述性记录，不得把逐 case 缺口几何平均反推成聚合 geomean 目标。改用 `aggregate` 必须向用户说明差异并获得显式确认；无 scope 的旧请求按 `aggregate` 解释（兼容条款见 [migration.md](migration.md)）。

精度诊断不是用户输入项，固定持续执行，没有工作流级总时长、轮次、Agent turn 或 token 上限。命令级防挂死 watchdog 可以识别单次编译/执行的 Hang，但不得被解释成精度诊断总预算。

知识回流选择通过 `create-request --knowledge-reflux`（默认开启）或 `--no-knowledge-reflux` 保存，分别冻结 `experience_policy={"id":"evidence_lessons_v2","version":2}` 或 `{"id":"disabled","version":1}`。后处理按[知识回流](../../ops-perf-postprocess/SKILL.md#知识回流按启动时的用户选择)执行；历史缺字段保持缺省，不自动升级。

输入齐备后，将确认的 `--code-dir`、目标、用例来源和 `--functional-mode` 显式传给 `$WORKFLOW_SCRIPTS/prepare_case_sets.py create-request`，写入 `optimization-request.json`。选择代码检视时追加 `--code-review`；脚本按后端写入对应的检视 Skill。未选的字段省略，复用请求时沿用文件中的选择。表单答复使用 `--confirmed-by user`，受用户全自动指令委托时使用 `--confirmed-by 'Agent（用户授权全自动执行）'`。该文件只保存请求意图和环境，不保存输出目录、冻结 artifact 或阶段状态，因此可以跨 run 复用。下例选择了代码检视。

DSL 创建时追加 `--backend cannbot_dsl --dsl-repo-root <领域仓库> --dsl-entrypoint <原module:callable> --dsl-execution-mode jit|aot`。默认 standard + 用户网络 case；选择“提供外部功能用例”时可接入原 pytest 库存，库存目录提供 cases.csv、测试 nodeid 映射及测试/golden 资产。只有原测试缺口才补必要边界，不默认生成泛化全集。身份切换需更新请求并失效旧证据。

```json
{
  "schema_version": 2,
  "operator": "maximum",
  "tuning_mode": "standard",
  "target_socs": ["Ascend950"],
  "code_dir": "/abs/path/to/operator",
  "performance_cases": "/abs/path/to/performance.csv",
  "functional": {"mode": "existing", "cases": "/abs/path/to/functional.csv"},
  "optimization_objective": {"mode": "fixed_rounds", "rounds": 5},
  "performance_reference": {"kind": "baseline", "target_ratio": 1.0},
  "generalization": null,
  "schedule_policy": {"id": "schedule_contract_v1", "version": 1},
  "search_policy": {"id": "architecture_search_v1", "version": 1},
  "code_review_skill": "ascendc-code-review",
  "environments": {
    "python": {"executable": "/abs/path/to/python", "version": "Python 3.x", "activation_command": null},
    "cann": {"setup_command": "source /abs/path/to/setenv.bash"}
  },
  "confirmation": {"status": "confirmed", "confirmed_by": "user"}
}
```

### 严格精度等级表

开启后，候选除了满足原精度要求，还要与优化前的版本对照，用同一份 CPU 参考检查误差增长。等级越严，一些更快但误差更大的方案可能被淘汰。

| 严格精度等级 | 最大相对误差比上限（MARE） | 平均相对误差比上限（MERE） | 均方根误差比上限（RMSE） |
|---|---:|---:|---:|
| **L2（最严格，开启时默认）** | **2.0 倍** | **1.2 倍** | **1.2 倍** |
| L1（适中） | 5.0 倍 | 1.5 倍 | 1.5 倍 |
| L0（宽松） | 10.0 倍 | 2.0 倍 | 2.0 倍 |

逐用例、逐适用输出比较候选和原始 baseline，两者使用同一份输入和 CPU golden。除近零和特殊值外，对每个实现的输出 `x` 与参考值 `g` 计算：

- 逐点相对误差 `r = abs(x − g) / (abs(g) + 1e-7)`。MARE 取 `max(r)`，MERE 取 `mean(r)`，RMSE 取 `sqrt(mean((x − g)²))`。
- 三项分别计算 `候选误差 / max(基线误差, dtype 对应的小值阈值)`，均须 ≤ 所选上限。两边误差均为 0 时比值记为 1。
- 近零区统计绝对误差超限的点数，要求 `候选点数 / max(基线点数, 1) ≤ 2`。遇到 NaN 或 Inf，候选须与基线或 golden 之一一致。

开启时传 `--strict-precision-mode --strict-precision-level L2|L1|L0|CUSTOM`。自定义时按表头顺序一次收齐三个有限倍率（每项 ≥ 1.0），用 `--strict-precision-limits MARE MERE RMSE` 写入请求的 `strict_precision_limits`（`mare_ratio`、`mere_ratio`、`rmse_ratio`）。无效项请用户更正；若某项高于对应的 L0 上限，列出该项数值和 L0 参照值，请用户确认沿用或修改。确认沿用后追加 `--confirm-loose-precision`。
