---
name: ops-direct-invoke-kirin-perf-baseline-evaluate
description: 当需要为 Kirin 端侧直调算子建立性能基线、固定性能用例、构建 _sim、采集 camodel/trace 或生成版本标识时使用。
allowed-tools: Bash, Read, Write, Grep
---

# 基线评估（Kirin）

## 0. 使用方式与加载原则

本 Skill 只在 `ops-direct-invoke` workflow 的节点 8「性能分析」中使用，由节点 8 在开始时加载；完成后把基线交给 `ops-direct-invoke-kirin-perf-analysis`。节点提供 `$OUTPUT_DIR`、`$OPERATOR_DIR`、SoC/CANN/Python、构建/测试入口和已确认的 `kirin-request.json`（`writeback.mode=none`）。

`SKILL.md` 只保留流程和约束；命令、检查清单和模板放在 references 中，按当前步骤按需加载，不要一次性全部读取：

| 步骤 | 按需加载 |
|---|---|
| 3.1 | `references/preflight-and-runner.md` |
| 3.2 | `references/case-freeze.md` |
| 3.3–3.5、3.8 | `references/identity-and-functional.md` |
| 3.6–3.7 | `references/measurement-and-trace.md` |
| 3.8 报告 | `references/baseline-report.md` |
| 5–6 完整清单 | `references/gates-and-routing.md`（正文仅摘要） |
| 请求/配置 | `references/request-and-config.md` |

下文 `baseline/...` 均指 `$OUTPUT_DIR/baseline/...`。可选输入见 §2；复用条件见 §3.5。执行范围以本 Skill 和节点 8 为准；不启动其他 workflow 阶段，也不进入 implementation/final 阶段或写回原工程。

## 1. 职责

只做 baseline 阶段：

1. 预检 Kirin Simulator 环境；
2. 确认并固定性能/功能用例和源码/构建版本标识；
3. 验证工作区自包含，保存源码快照；
4. 构建 `_sim` 并记录构建信息；
5. 建立功能基线；
6. 为每个性能用例采集 camodel（单次运行）；
7. 为每个性能用例导出/分析 trace；
8. 生成版本标识，写 `性能基线.md`、`阶段总结.md`，记录状态。

不优化、不改源码、不更换用例、不采集真实 NPU。

## 2. 输入

- 已确认的 `kirin-request.json`；
- `$OPERATOR_DIR`：直调算子工程（只读）；
- `scripts/cases.yaml`、`golden.py`、`run.sh`、`scripts/run_tests.py`、`scripts/verify_result.py`；
- 可选：ops-direct-invoke 功能轮的全量回归报告与源码 SHA（复用条件见 §3.5）；
- mobile-station CANN、`msopprof`、Simulator 库。

## 3. 流程

### 3.1 预检

运行 `scripts/preflight_kirin.py`，输出 `baseline/preflight-report.json`。

- 失败 → 停止；修好环境后重新运行。
- 警告 → 在 `$OUTPUT_DIR/baseline/环境检查报告.md` 写明理由。
- 不检查 NPU/msprof/TTK。

完整命令和检查清单见 `references/preflight-and-runner.md`。

### 3.2 确认并固定用例

运行 `scripts/freeze_kirin_cases.py`，从 `scripts/cases.yaml` 选择 5–9 个性能用例，覆盖实际分支和代表性 shape。

- 确认并固定功能全集和验收子集；
- 不满足覆盖或数量要求时，返回调用节点确认。

具体覆盖维度、完整命令、manifest 字段和覆盖检查见 `references/case-freeze.md`。

### 3.3 工作区自包含 + 源码快照

> §3.3–3.5 的完整约束、字段和复用条件见 `references/identity-and-functional.md`。

- 检查 `run.sh`、CMake、`scripts/gen_data.py`、`verify_result.py`、`run_tests.py`、`cases.yaml`、`golden.py`；
- 自包含验证：在不设置 `PYTHONPATH`、不引用原仓库 `include/lib` 的干净环境中执行 `run.sh -r sim -v $SOC` 或等价构建命令；`preflight_kirin.py` 只检查文件是否存在，不替代这一步；
- 直调 launch ABI（kernel 启动参数约定）、kernel/tiling 入口、公开接口不变；
- 保存原工程源码快照到 `baseline/source-snapshot/`；
- 写 `source-compatibility.md`（SoC、直调入口、构建入口、接口/dtype/shape 约束、cases/golden、已知限制、自包含验证结果）。

不做 kernel/仓库剥离；不构造注册工程；不引入 TTK。

### 3.4 构建 `_sim`

- 使用工程自带构建入口（`run.sh -r sim -v $SOC` 或已验证的 CMake 命令）；
- 记录构建命令、完整日志、`_sim` 路径/SHA、SoC/CANN/Python/ext_lib；
- 功能基线见 §3.5；版本标识在 §3.8 统一生成。

### 3.5 功能基线

- 优先复用上游有效的全量回归报告；核对源码 SHA、cases/golden 和报告中的版本标识；
- 否则运行 `scripts/run_tests.py` 执行全量功能回归；
- 逐字节 `np.array_equal`，uint8 `atol=0.0, rtol=0.0`；strict/conditional 分类；不删用例、不放宽阈值、不换 golden；
- 输出 `functional-acceptance.md`。

### 3.6 camodel 采集

- 每个性能用例单次运行，`--warmup 0 --formal 1`，记录本次实测 span；
- 每个用例使用独立的 `CAMODEL_LOG_PATH`；不要逐个用例调用 `run.sh`（会清空 `sim_log`）；
- `sim_log` 非空，`camodel/<case>/result.json` 包含本次 span 和 pipe/scalar/cache 指标；
- 运行 `scripts/run_camodel_cases.py` 采集，再用 `scripts/camodel_pipeline.py` 生成 `camodel-summary.json/csv` 和 `分析报告.md`。

完整命令、输出结构和指标说明见 `references/measurement-and-trace.md`。

### 3.7 trace 导出与分析

- 运行 `scripts/export_traces.py` 导出 trace，再运行 `scripts/analyze_traces.py` 生成 trace-analysis；
- 每个性能用例都要尝试导出；记录 `trace_status`/`trace_scope`；
- OOM/超时时先试 per-core/裁剪，仍失败记录 `unavailable` 和原因；
- trace 分析用于后续瓶颈定位，不替代 camodel span 计时。

完整命令和状态字段见 `references/measurement-and-trace.md`。

### 3.8 生成版本标识、写报告与状态

状态机契约：`start` 只在状态文件不存在时执行（调用节点已初始化则跳过）；`progress` 记录 `preparation: merged_into_baseline`；`mark` 将 baseline 标记为 complete，不重置已有状态。

- 所有采集完成后，运行 `scripts/record_kirin_identity.py` 生成 `kirin-identity.json`（版本标识，记录源码/构建/用例/功能基线/camodel/trace 的 SHA）；
- 写 `baseline/环境检查报告.md`、`$OUTPUT_DIR/性能基线.md`、`baseline/阶段总结.md`；模板见 `references/baseline-report.md`；
- `性能调优报告.md` 由 `kirin_state.py` 根据状态文件生成，本阶段不单独采集；
- 初始化/推进/标记 `kirin-state.json`，保持幂等。

完整命令、字段和状态操作见 `references/identity-and-functional.md`；报告模板见 `references/baseline-report.md`。

## 4. 输出文件

本阶段的关键输出：

- 运行级：`kirin-manifest.json`、`kirin-identity.json`、`kirin-state.json`
- 报告：`性能基线.md`、`baseline/环境检查报告.md`、`baseline/阶段总结.md`
- 基线证据：`baseline/cases/`、`baseline/functional-baseline.json`、`baseline/functional-acceptance.md`、`baseline/source-snapshot/`、`baseline/source-compatibility.md`
- 性能证据：`baseline/camodel/`、`baseline/camodel-summary.json/csv`、`baseline/trace/`、`baseline/trace-analysis/`

完整输出树见 `references/baseline-report.md`。

## 5. 通过条件

完整检查清单见 `references/gates-and-routing.md`：

- 预检没有失败；警告都有理由；
- 工作区自包含；直调入口和公开接口约定不变；
- 5–9 个性能用例已确认并固定，覆盖实际分支；
- 功能基线逐字节通过，或复用上游有效证据；
- 每个用例都有 camodel 日志和单次 span 实测值；pipe/scalar/cache 指标齐全；
- 每个用例都有 trace 和 trace-analysis，或者记录了 `trace_status`/`trace_scope`；
- 源码快照、`_sim` 二进制、`sim_log`、`trace` 的 SHA 齐全（记录在 `kirin-identity.json`）；
- 源码、golden、cases、阈值、构建入口未改。

## 6. 失败处理

完整处理表见 `references/gates-and-routing.md`。常见路由：

| 情况 | 处理方式 | 类型 |
|---|---|---|
| 环境/依赖缺失 | 修复后重新预检 | 软重试 |
| 工作区不自包含 | 退回调用节点；不剥离源码 | 硬停止 |
| 构建失败 | 修构建入口/依赖后重建 | 软重试 |
| cases/golden 缺失 | 退回 request/工程输入 | 硬停止 |
| camodel/trace 缺失或异常 | 重新采集；trace 仍失败记录 `unavailable` | 软重试/降级 |
| 逐字节校验失败 | 转精度问题处理 | 硬停止 |
| 版本标识不一致 | 重建/重跑；只作废不一致部分的证据 | 软重试 |
| 环境不是 Kirin | 拒绝，转其他流程 | 硬停止 |

## 7. 禁止

- 不调用 `ops-profiling` / `msprof application` / TTK / npu-smi；
- 不剥离 kernel/仓库，不构造注册工程，不判断 registry/direct；
- 不修改源码/golden/cases/阈值；
- 不要逐个用例调用 `run.sh`；
- 不用 total tick 作为主要判定依据；
- 不在 baseline 阶段做优化。

## 8. 阶段总结

`baseline/阶段总结.md` 固定三部分（模板见 `references/baseline-report.md`）：

1. 做了什么（环境、用例确认、构建、采集）；
2. 成果（基线指标、关键输出文件绝对路径、覆盖类别、trace 状态）；
3. 未决项与下一动作。
