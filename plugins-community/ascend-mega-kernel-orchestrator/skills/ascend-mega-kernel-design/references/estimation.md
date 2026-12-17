# 固定工作量的离线估算

估算器给**已固定的物理工作**定价。先从[主树的候选比较](decision-tree.md#compare)确定哪个未知量会改变选择，再[冻结分块、布局和任务归属](delivery.md#frozen-tiling)。只请求能回答该问题的证据。对每个候选，保留模板修订、输入、目标芯片、实际 tile 和物理字节。通过 `kernel-swimlane` 查询调度，回到设计端判断是否需要调整分工、数据路径或算法。

## 选择证据

| 具体问题 | 使用入口 | 可以得到什么 |
|---|---|---|
| 一次搬运或计算要多少周期 | `batch` → `bind` | 单个物理服务的模型结果。逻辑时间轴仍表示顺序 |
| 已有固定物理模型输出，如何回填 | [导入物理证据](#import-physical) | 事件映射、模型覆盖与限制 |
| 已声明的调度是否冲突，当前空档对应哪条边 | [当前计划校验与查询](#schedule-feedback) | 调度约束、声明的时间和局部依赖 |
| 修改 tile 后哪些证据失效 | `check-plan`、`feedback --previous`、泳道 `query … diff` | 局部绑定、修订差异和重新计算窗口的提示 |

使用 Python 3.11 及以上。从任意工作目录指定两个已安装技能的脚本路径。Linux 可直接执行，Windows 通过 WSL 调用 OpModel，Vector 可使用本地标准库。先做离线检查。需要获取工具时再阅读[工具发现和刷新](#tools)。

```sh
EST=/path/to/ascend-mega-kernel-design/scripts/estimate.py
SW=/path/to/kernel-swimlane/scripts/swimlane.py
python3 -B "$EST" --offline doctor vector physical
python3 -B "$EST" --offline batch requests.jsonl --out estimates.json
```

## 描述物理工作

下面的一行 JSONL 描述单 AIV 满块的布局和物理工作。可直接用于独立估算。绑定计划时还需补齐事件引用 `ref`。

```json
{"request_id":"exp-full","scope":"service","hardware":{"variant":"ascend950pr_9589","reference_frequency_mhz":1650},"work":{"kind":"vector","dtype":"fp32","layout":"UB contiguous","partition":"one AIV, full 128","instructions":[{"op":"Exp","dtype":"fp32","elements":128}]}}
```

| 字段 | 语义 |
|---|---|
| `request_id` | 批内唯一，和成本签名解耦 |
| `scope` | `formula`、`service`、`window`、`plan` |
| `hardware` | `variant`、`reference_frequency_mhz`，可指定工具报告的配置 `snapshot` SHA-256 |
| `ref` | 可选的 `template/revision/task/event/core` 对象，绑定时必须使用计划的原始身份 |
| `work` | 按下表声明。附 `dtype`、实际 `layout` 和物理 `partition`，标明满尾。会被重复描述的同一物理事务用 `charge_id` 防止重复计价 |
| `comparison` | 可选的比较组。若同资源同范围落入不同工具口径，按统一口径复估 |

| 工作 | 输入与输出边界 |
|---|---|
| `matmul` | OpModel 0.3.3 固定 MAD 服务。物理 `shape:[M,N,K]`，显式 `k_block`，BF16/FP16 两操作数和 FP32 累加 dtype 数组，尾块来自所给物理 K。排除供数、FIX 和排队 |
| `move` | OpModel 0.3.3 的逐路由 `CycleModel`。传 `route:[src,dst]`、`bytes`，可选 `tier`。仅同 dtype 的局部服务，FIX 转换或共享带宽用匹配的物理模型 |
| `vf_stream` | OpModel 0.3.4.dev2 固定 `predict_stream`。传严格的 `opmodel.vf-instruction-stream/2` 对象 `stream`，指定目标家族、已取得的行内 words/摘要/入口和绑定 workload。由调用方给 `rv_frequency_mhz` 及 `rv_clock_source`，或由原始结果明确提供 RV 频率。可附 `fallback_instructions` 在同一 950PR 配置上使用 Vector。两种证据的时间边界不同 |
| `vector` | 官方 Vector `evaluate_case`。传 `instructions` 数组，每项给 `op`、`dtype` 或 `src_dtype/dst_dtype`、`elements`，可选 `count`。每次评估固定为一侧、一个物理块，启动下限关闭。取未格式化的 `vector_time_us`，包含发射和资源吞吐模型 |
| `formula` | 传 `formula/inputs/outputs`。当前适配器返回 `unknown`，保留工作量与阈值推导，禁止据此声称调用延迟 |
| `physical` | 传 `definition` 的 `operator/dag/split` 和可选 `costs` JSON，固定 `case`、`assignment`、生效 `params`、`backend`、`plan_sha256` 与 `events`。仅内联声明式 `physical_execution` 及 `by_field: owner`。事件映射由 `模板/修订/事件 ID` 指向 `pid/tid/dag_id/occurrence/kind`，其中 occurrence 按同标签 trace 顺序从 0 开始，kind 为 service。完整 trace 会核对 scope、时钟、通过的校验门、分配和参数。仅关键核 trace、未覆盖或控制成本缺项需保留限制 |

结果逐项给出 `ok`、`unknown` 或 `invalid`。成功项自带 tool、原单位和值、参考周期、覆盖及排除项，原始输出 SHA-256 和缓存相对路径在 `raw`。估算循环内按工具版本、硬件和指令表摘要、时钟、物理工作和 scope 去重。事件 ID、局部显示名和事务标识不参加服务签名。物理窗口额外绑定整个计划摘要。源微秒乘参考 MHz，源 cycle 按参考频率与源频率的比值换算。输出中的十进制字符串保存原值和换算结果。没有证据的周期保持未知。公式或单个资源的下界用于阈值比较。

<a id="bind-costs"></a>

## 绑定成本

```sh
python3 -B "$EST" bind plan.json requests.jsonl estimates.json --out handoff
```

在脚本目录中，以 `estimation.records.digest(work)` 计算所绑定服务事件的 `work_signature`，再用同一事件的准确 `ref` 发出成本请求。绑定前核对物理 core、任务、服务、频率、工作和费用归属。局部服务附加证据并沿用原计划的逻辑时刻。固定物理 trace 有独立的映射和覆盖报告。只有完整、已核对且控制已计价的 plan-scope trace，可用 `bind --use-window REQUEST_ID` 填写已有事件的时间，沿用原 ID 和依赖。绑定要求 v3 计划。

有 `tiling_plan` 的计划，单个服务从 `batch` 计价时加上同一份计划：

```sh
python3 -B "$EST" --offline batch requests.jsonl --plan plan.json --out estimates.json
python3 -B "$EST" bind plan.json requests.jsonl estimates.json --out handoff
```

本地适配器从该 op、task、core、event 实际命中的配置生成 `tiling_signature`，纳入缓存键，绑定时从当前计划重算。签名包括目标硬件配置、参考频率、所用层级、实际尾部、关联分配的物理份数、布局、对齐及已声明的事件字节/通路等。当前事件无关的其它配置、模板修订名或发射时刻可以改变，同一物理服务和工具口径仍可复用；新顺序的等待和共享争用另计。若已绑定成本与当前配置脱节，`check-plan` 会给出 `TILING_SERVICE_STALE`，未声明分块时为 `SERVICE_TARGET_STALE`。改变硬件或参考频率后需重新估算。旧记录缺少目标信息时，核实环境后重新绑定。按修改后的真实工作重新提交请求并复算相关服务；搬运请求中的字节数、方向必须与事件已声明字段一致。声明式估算依然要求设计方正确描述实际指令和物理工作。未请求局部定价的事件不需要服务签名；整窗继续绑定完整计划摘要。

<a id="schedule-feedback"></a>

## 校验和查询当前计划

[调度校验](delivery.md#schedule-validation)和成本覆盖分开处理。用 `kernel-swimlane` 的 `swimlane.py` 读取同一份计划。每次绑定、改动或重新导出后重跑校验，避免覆盖前一修订的证据。

```sh
PLAN=handoff/plan.json
python3 -B "$EST" check-plan "$PLAN" --strict
python3 -B "$SW" validate "$PLAN" --out validation.json
python3 -B "$EST" schedule-feedback "$PLAN" validation.json
python3 -B "$SW" query "$PLAN" summary
```

- `schedule-feedback` 核对原始文件的 SHA-256、模板和修订。报告过期或身份不符时停止。多模板可以追加 `--template ID` 定位。若调度为 `invalid`，先按报告中的冲突对象和证据修复，再查时间。若为 `conditional`，记录待验证条件。`valid` 仅证明报告覆盖的调度约束成立。
- `timing_basis` 记录声明的时钟和服务证据。含 `repeat` 的计划以泳道展开后的 `summary` 为准。若是 `logical`、`synthetic`、服务成本有缺口或只覆盖局部，保留顺序、下界或敏感性结论。即使每个服务都有成本，仍需核对控制、同步和共享资源争用。
- 单份报告无法验证跨候选可比性，兼容字段 `eligible_for_verified_ranking` 始终为 `false`。设计者需核对输入、SKU、精度、工作范围、最终输出完成边界、场景、频率与各资源的成本来源。统一口径后再比较端到端窗口，分开标记估算和上板实测。

从 `summary` 选择实际模板和物理核。以下用泳道技能示例中的核与事件 ID 展示查询方式。用当前计划的 ID 替换。默认每页至多 8 行、4096 字节。只在需要时按 `next_offset` 翻页。

```sh
python3 -B "$SW" query "$PLAN" gaps --core AIC3 --sort duration --limit 2
python3 -B "$SW" query "$PLAN" dependencies T2.V06.E1 --direction in --depth 2
python3 -B "$SW" query "$PLAN" event T2.V06.E1
```

比较同一模板、相同时钟、频率和场景的两个修订时，可再执行以下命令。多模板给两条命令追加 `--template ID`。

```sh
python3 -B "$EST" feedback "$PLAN" --validation validation.json --previous previous.json
python3 -B "$SW" query previous.json diff "$PLAN"
```

`feedback` 从当前计划提取未知项与显式事件成本变化，超出摘要的条目数量见 `omitted`。旧命令传入的分析文件将被忽略。以 `query … diff` 查询详细差异、依赖和展开的重复任务。不要把修订间的时长差直接解释成某次改动的收益。若分核、尾块、共享通路或发射顺序变化，重新评估整个窗口。

<a id="tools"></a>

## 工具发现和刷新

`doctor` 是设计启动时的轻量发现入口。Vector 只使用经过校验的模型快照。OpModel 只检查技能缓存中对应版本的虚拟环境和运行本命令的解释器。如需使用已有环境，请直接用该环境的 Python 运行本命令。目录更新查官方目录提交记录，允许文件身份可验证的文档变更。估算脚本、硬件或指令表的变化需复核语义。已验证版本留在缓存中供离线回退。0.3.4.dev2 仅用于固定流。新版包若无已复核的兼容声明，保留现有能力版本。正常批次只在首次缺能力且到期时尝试获取，`--offline` 禁止联网，`--refresh` 主动检查。缓存放在用户缓存目录，可用 `--cache` 创建独立测试目录。wheel 选择使用 Python ABI、架构与 glibc，校验 PyPI 元数据中的 SHA-256 后装到隔离 venv。

遇到 unknown，查 doctor 的硬件和接口、batch 的逐项原因和原始输出。Windows 中若 WSL 失败，先保留可用的本地 Vector 成本。未知指令、RV 时钟、模型控制项或 trace 覆盖需分别报告。不要用其他 SKU、示例常数或全芯片带宽顶替。禁止隐式分核、搜索、Python stage、hook、插件、任意命令、VF 生成或编译。上游默认工作流无需加载。

<a id="import-physical"></a>

## 固定物理证据导入

```sh
python3 -B "$EST" check-plan plan.json --strict
python3 -B "$EST" import-physical plan.json opmodel/result manifest.json --out handoff
```

`manifest.json` 给 `model_version` 及 `artifact_sha256`，覆盖 `result.json`、`trace.json`、`assignment.json`、`params.json`。导入读取冻结的物理产物，沿用设计的事件身份。每条绑定在 `model_selector` 声明原始 `pid/tid/stage/dag_id/tile/coordinates/ptid`。所在实例的 `model_assignment` 原样声明模型对应的完整 tile/owner/role/lane 行，适配器核对参与的物理核。相同名称或时长不足以建立归属。若源版本的 `args.group` 语义不同，先核实适配方式。多个模板时用 `--template` 选择对应模板。

结果 `plan.json` 保留模型原核、原引擎、源周期、时钟和索引。`evidence-index.json` 给原始文件摘要、映射与未映射原因、覆盖核、轨道、校验及费用来源。局部映射沿用逻辑时间轴。采用定量模型窗口时，所有服务须完整对应且绝对边界相同。合成定价写明原因。VEC 可能只是模型设定的整段服务，缺少指令明细时保留局限。通知或发布边以原模型定义和验证记录为证，按事件 ID 通过泳道查询回查执行计划。

查搬运率时从目标 SKU 配置读取 `mov_params` 与 `mov_cycles`，保留源/目的、字节、tier、单次或共享作用域以及证据。OpModel 0.3.3 的示例 950DT 对连续 8192 B，GM→UB 默认值为 205 cycle，GM→L1 分 HBM 与 L2 时为 103 和 82 cycle。该 profile 的 GM→UB 未声明 tier，显式 HBM/L2 会返回缺能力。实际不连续访问、其他 SKU 或不同驻留条件使用各自的证据。
