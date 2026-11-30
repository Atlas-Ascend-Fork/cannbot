# 基线测量与 Trace

## 1. 协议

每个性能用例单次运行：

1. 使用独立 `CAMODEL_LOG_PATH=<case>/sim_log`；
2. 运行后做精度校验；
3. 记录本次实测 span。

不要：

- 逐个用例调用 `run.sh`；
- 把 total tick 当 span；
- 用空 `sim_log` 分析。

## 2. `run_camodel_cases.py`

```bash
python3 $STAGE_SCRIPTS/run_camodel_cases.py \
  --cases <baseline>/cases/perf-cases.yaml \
  --out-dir <baseline>/camodel \
  --project <operator> \
  --kernel-bin <_sim> \
  --runner-cmd '<runner template>' \
  --verify-cmd '<optional verify template>' \
  --soc Kirin9030 \
  --cann-root <cann> \
  --env-script <set_env.sh> \
  --ld-preload <ext_lib/libstdc++.so> \
  --warmup 0 --formal 1
```

单次运行使用 `--warmup 0 --formal 1`。

每个用例输出：

```text
<baseline>/camodel/<case>/
├── formal_1/...
├── sim_log/
└── result.json       # 本次运行的 span 和精度结果
```

## 3. camodel 指标

```bash
python3 $STAGE_SCRIPTS/camodel_pipeline.py \
  --log-root <baseline>/camodel \
  --out <baseline>
```

输出：

- `camodel-summary.json`
- `camodel-summary.csv`
- `分析报告.md`

每个用例至少看：

- `span_cycles`
- `vec_events` / `vec_busy_ratio`
- `recv_cycles` / `vector_busy_cycles`（`vector.busy_cycles`，RVECEX/RVECLD/RVECST/RVECSU 四类 vector 执行阶段的 cycle 并集，不含 PUSHQ）
- `cube_busy_cycles` / `cube_span_cycles`（cube 核 `CUBE` pipe busy 与 cube 核窗口；无 CUBE 事件时为 `-`）
- `scalar_cycles`（取 `issue_cycles`，`scalar_cycles_source=issue_cycles`）
- `mte1_cycles` / `mte2_cycles` / `mte3_cycles` / `fixp_cycles`（core `instr_log` 的 pipe busy 周期并集；该 pipe 不存在时为 `-`）
- `vec_ex` / `vec_ld` / `vec_st`
- `vec_gap_total` / `vec_max_gap`
- `scalar_issue` / `scalar_blocked_per_issue`
- `scalar_issque_full` / `issque_full_by_name`
- dcache/icache

## 4. trace

批量导出：

```bash
python3 $STAGE_SCRIPTS/export_traces.py \
  --camodel-root <baseline>/camodel \
  --trace-root <baseline>/trace \
  --soc Kirin9030 \
  --cann-root <cann> \
  --env-script <set_env.sh>
```

批量分析：

```bash
python3 $STAGE_SCRIPTS/analyze_traces.py \
  --trace-root <baseline>/trace \
  --out-root <baseline>/trace-analysis
```

每个用例记录：

- `trace_status`: complete/partial/unavailable
- `trace_scope`: full/per_core/cropped
- `trace_reason`（仅 partial/unavailable）

OOM/超时：

- 先试 per-core（如只导出 veccore0）或裁剪；
- 仍失败记录 `unavailable` 和原因；
- 不得静默跳过或用其他用例的 trace 冒充。

## 5. total tick

如果 runner/stdout 有 `task finish total tick`：

- 记录到 `baseline/total-tick.json` 或 `性能基线.md`；
- 只做交叉记录；
- 不作为主要判定依据，也不参与备选方案是否保留或退回。

## 6. 确定性

- 每个用例单次运行，记录该次实测值；
- 单次结果异常时，先核对输入、seed、环境和构建版本标识，再决定是否重跑；
- 需要确认仿真稳定性时，可以人工重复运行同一用例并比较 span。
