# 版本标识、功能基线与状态

## 1. `kirin-identity.json`

必须记录：

```json
{
  "soc": "Kirin9030",
  "cann": {"version": "...", "root": "..."},
  "python": {"executable": "...", "version": "..."},
  "source": {"code_dir": "...", "source_sha256": "..."},
  "workspace": {
    "invocation": "direct",
    "self_contained": true,
    "source_snapshot": "..."
  },
  "build": {
    "command": "...",
    "log": "...",
    "sim_binary": "...",
    "sim_binary_sha256": "..."
  },
  "cases": [
    {"path": "...", "sha256": "..."}
  ],
  "golden": {"path": "...", "sha256": "..."},
  "functional_baseline": {"report": "...", "status": "...", "sha256": "..."},
  "camodel": [
    {"case_id": "...", "sim_log_dir": "...", "sim_log_sha256": "..."}
  ],
  "trace": [
    {"case_id": "...", "trace_path": "...", "trace_sha256": "..."}
  ]
}
```

## 2. 源码版本标识

- `source_sha256` 由源码树聚合；排除 `build/`、`output/`、`input/`、`test_data/`、`__pycache__`、`.git` 等构建输出目录；
- 原工程在 baseline 阶段只读；
- 同时保存 `source-snapshot/` 供最终 diff。

## 3. 构建版本标识

- 构建命令、日志、`_sim` 路径 + SHA；
- 实际运行必须使用登记的 `_sim`；
- 不跑旧二进制；
- 构建失败时不能进入采集。

## 4. 功能基线

优先复用：

- ops-direct-invoke 功能轮的全量回归报告；
- 核对源码 SHA、cases/golden 和报告中的版本标识；
- 复用后在 `kirin-identity.json.functional_baseline` 记录路径/SHA/状态。

没有可复用证据时：

```bash
python3 $OPERATOR_DIR/scripts/run_tests.py \
  --kernel-bin <_sim> \
  --report <baseline>/functional-baseline.json
```

要求：

- 全部功能用例逐字节通过；
- uint8 `atol=0.0, rtol=0.0`；
- strict/conditional 分类；
- 已知基线失败不恶化；
- 不删用例、不放宽阈值、不换 golden；
- 输出 `functional-acceptance.md`。

## 5. 生成版本标识与状态

所有采集完成后，生成 `kirin-identity.json`：

```bash
python3 "$STAGE_SCRIPTS/record_kirin_identity.py" \
  --project "$OPERATOR_DIR" \
  --soc "$SOC" \
  --cann-root "$CANN_ROOT" \
  --python "$PYTHON" \
  --build-command "<build command>" \
  --build-log "$OUTPUT_DIR/baseline/build.log" \
  --sim-binary "$KERNEL_BIN" \
  --cases "$OUTPUT_DIR/baseline/cases/perf-cases.yaml" \
  --golden "$GOLDEN" \
  --functional-baseline "$OUTPUT_DIR/baseline/functional-baseline.json" \
  --source-snapshot "$OUTPUT_DIR/baseline/source-snapshot" \
  --camodel-root "$OUTPUT_DIR/baseline/camodel" \
  --trace-root "$OUTPUT_DIR/baseline/trace" \
  --out "$OUTPUT_DIR/kirin-identity.json"
```

如果 `kirin-state.json` 已由调用节点初始化，则跳过 `start`，不要重置已有状态：

```bash
python3 "$OPS_DIRECT_INVOKE_ROOT/tools/kirin_state.py" start \
  --manifest "$OUTPUT_DIR/kirin-manifest.json" \
  --state "$OUTPUT_DIR/kirin-state.json"
```

记录 preparation 合并状态：

```bash
python3 "$OPS_DIRECT_INVOKE_ROOT/tools/kirin_state.py" progress \
  --state "$OUTPUT_DIR/kirin-state.json" \
  --kind stage \
  --message "preparation: merged_into_baseline"
```

记录 baseline 阶段的完成状态（保存点）：

```bash
python3 "$OPS_DIRECT_INVOKE_ROOT/tools/kirin_state.py" mark \
  --state "$OUTPUT_DIR/kirin-state.json" \
  --stage baseline --status complete \
  --artifact "$OUTPUT_DIR/baseline/preflight-report.json" \
  --artifact "$OUTPUT_DIR/kirin-manifest.json" \
  --artifact "$OUTPUT_DIR/kirin-identity.json" \
  --artifact "$OUTPUT_DIR/baseline/camodel-summary.json" \
  --message "baseline 完成"
```

其中 `--artifact` 是 `kirin_state.py` 的参数名，用于登记输出文件路径。

## 6. 失败

- 源码/`_sim`/cases/golden SHA 不一致：重建/重跑；
- 功能失败：路由精度问题，不进入性能分析；
- 没有有效功能基线：baseline 阶段不能标记完成。
