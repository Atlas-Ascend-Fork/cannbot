# 预检与 Runner

## 1. 预检清单

本阶段调用：

```bash
python3 "$STAGE_SCRIPTS/preflight_kirin.py" \
  --cann-root "$CANN_ROOT" \
  --soc "$SOC" \
  --project "$OPERATOR_DIR" \
  --cases "$OPERATOR_DIR/scripts/cases.yaml" \
  --golden "$GOLDEN" \
  --out "$OUTPUT_DIR/baseline/preflight-report.json"
```

`$STAGE_SCRIPTS/preflight_kirin.py` 检查：

| 项 | 要求 |
|---|---|
| CANN | mobile-station 版；`ASCEND_HOME_PATH` |
| Simulator 库 | `$CANN/x86_64-linux/simulator/$SOC/lib/libruntime_camodel.so` |
| `msopprof` | `$CANN/bin/msopprof` 或 PATH |
| `run.sh` | 存在，支持 `-r sim -v $SOC` |
| `scripts/gen_data.py` / `verify_result.py` / `run_tests.py` | 存在（警告） |
| `cases.yaml` / `golden.py` | 存在（失败） |
| `_sim` / `ext_lib` | 存在（警告） |
| 工程可写 | 输出/日志需要 |

不检查 NPU、msprof、TTK、多 SoC。

## 2. `run.sh` 的坑

sim 模式通常：

```bash
rm -rf $CAMODEL_LOG_PATH
mkdir -p $CAMODEL_LOG_PATH
rm -rf build *_cpu *_sim *_npu cceprint npuchk *.vcd
cmake -B build ... && cmake --build build --target ${FILE_NAME}_${RUN_MODE}
```

- 每次调用都会清空 `sim_log`、重新构建 `_sim`；
- 不能逐个用例调用 `run.sh`；
- `run.sh` 只用于构建一次或单次冒烟；
- 逐个用例采集走 `run_camodel_cases.py`，每个用例设置唯一的 `CAMODEL_LOG_PATH`。

## 3. Runner 模板

`run_camodel_cases.py` 接受 shell 模板：

```text
{case_id}    用例 ID
{kernel_bin} _sim 路径
{run_dir}    本轮运行目录
```

### 示例 A：工程自带 `run_tests.py`

```bash
--runner-cmd 'python3 scripts/run_tests.py --case-id {case_id} --kernel-bin {kernel_bin} --report {run_dir}/report.json'
```

如果 `run_tests.py` 在精度失败时退出码非 0，可以省略 `--verify-cmd`；否则提供：

```bash
--verify-cmd 'python3 - <<PY
import json,sys
d=json.load(open("{run_dir}/report.json"))
sys.exit(0 if d["summary"]["fail"]==0 else 1)
PY'
```

### 示例 B：直调 `_sim` + 项目脚本

```bash
--runner-cmd 'python3 scripts/gen_data.py {shape} {attrs} {seed} && ./{kernel_bin}'
```

具体参数由工程决定；runner 必须：

- 在工程目录运行；
- 使用 `CAMODEL_LOG_PATH`；
- 每次只运行一个用例；
- 成功/失败有明确退出码；
- 不删除 `sim_log`。

## 4. 环境

```bash
source $CANN/set_env.sh
export ASCEND_HOME_PATH=$CANN
export LD_LIBRARY_PATH=$CANN/x86_64-linux/simulator/$SOC/lib:$LD_LIBRARY_PATH
export LD_PRELOAD=$OPERATOR_DIR/ext_lib/libstdc++.so.6.0.34   # 如需要
export CAMODEL_LOG_PATH=<case>/sim_log
```

`run_camodel_cases.py` 支持 `--env-script`，会在 runner 前 source。

## 5. 采集后检查

- `<case>/result.json` 存在；
- `median_span_cycles` 非空（单次运行时即为该次 span）；
- `formal_spans` 包含本次运行的值（单次运行只有 1 个值）；
- `<case>/sim_log/` 非空；
- 精度报告 PASS；
- 若 `sim_log` 为空：重跑，不分析空日志。
