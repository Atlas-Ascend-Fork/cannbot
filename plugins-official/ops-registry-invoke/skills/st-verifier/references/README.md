# st-verifier · 原生校验入口

`st-verifier` 子agent 直接调用已安装 `ascendc-whitebox-design` 的公开脚本，不再加载旧 `whitebox_designer.py`。
`WHITEBOX_SKILL` 为该 skill 目录，`WB_DIR` 为本阶段白盒产物目录；以下白盒章节仅适用于白盒；黑盒仍按自身生成技能执行 QA/CSV 校验，其冻结前调用校验见文末对应章节。

## 依赖预检

生成前执行；任一脚本缺失、接口不兼容或非零退出均停止并报告依赖失败：

```bash
test -r "$WHITEBOX_SKILL/scripts/ttk_validate_csv.py" || exit 1
for script in check_s2p1.py s5_check_mapper_outputs.py ttk_generate_kernel_csv.py; do
    python3 "$WHITEBOX_SKILL/scripts/$script" --help || exit 1
done
```

## 产物校验

```bash
python3 "$WHITEBOX_SKILL/scripts/check_s2p1.py" --whitebox-dir "$WB_DIR"
python3 "$WHITEBOX_SKILL/scripts/s5_check_mapper_outputs.py" --whitebox-dir "$WB_DIR"
python3 "$WHITEBOX_SKILL/scripts/ttk_validate_csv.py" "$WB_DIR/ttk_design_doc_cases.csv"
```

各命令均须退出 0，保留原始输出及 `S2P1_postcheck_report.json`；必需用例集为空仍判 FAILED。
这些脚本只检查产物结构、Schema 和 CSV 格式，**不提供旧 `build_model` 的独立覆盖重算**。
必须继续按 SKILL.md 对照源码/设计逐项核对覆盖，并对照接口/spec 逐例核对 shape 合法性；缺证据或违规均判 FAILED。

## 原生 CSV 导出

需要导出或仅重导出时，在独立输出目录执行：

```bash
python3 "$WHITEBOX_SKILL/scripts/ttk_generate_kernel_csv.py" --op-name "$OP_NAME" \
    --low-cases "$WB_DIR/S5_cases_low.json" --high-cases "$WB_DIR/S5_cases_high.json" \
    --low-csv "$EXPORT_DIR/low.csv" --high-csv "$EXPORT_DIR/high.csv"
```

按阶段设计选取并整合为 `ttk_design_doc_cases.csv`，保留所有必需场景（包括设计要求的 high/特殊值）和原有精度标准。
导出会重新编号 `testcase_name`，用源文件及 `remark` 中的源 ID 核对逐例对应；合并时保持执行 ID 唯一。
复用仍遵守工作流的完整记录多重集、超大 shape 侧表和生成输入指纹规则，导出后重新执行 CSV 校验。

## 其它检查（见 SKILL.md）

用例符合设计、用例全部纳入执行、框架正确性与执行结果，仍由 st-verifier 按原检查清单逐项核对。

## 黑盒 ACLNN 用例冻结前的调用校验

工作流冻结 ACLNN 主表前，用本任务已验证的 TTK 对所有可执行用例运行 `--validate`（不执行设备测试，也不需要安装最终接口库）：

1. **准备头文件与待验套件**（校验临时目录建在当前节点允许写入的目录内，如 `$WORK_DIR/op/tests/blackbox/` 下）：
   - 头文件目录 `$HEADERS` 须包含本阶段选定的公开接口声明：默认接口用本次自动生成的头文件（如 `$WORK_DIR/op/build/autogen/`）；自定义公开接口尚未实现时，按 `$WORK_DIR/requirements/REQUIREMENTS.md` 已冻结声明在校验目录准备临时头文件（黑盒生成阶段不得读取 `$WORK_DIR/design/*.md`），并核对 TTK 解析出的函数名、参数顺序和类型与声明一致。
   - 从已加载 `blackbox-tester` 的 `SKILL.md` 定位 `merge_cases.py`，将三个标准主表合并转换到校验目录，保留 `*_oversized.csv` 旁表不纳入执行套件。
2. **执行校验命令**（对合并后的正向、负向套件分别执行，变量均为本任务绝对路径）：

```bash
TTK_OP_API_HEADER_PATH="$HEADERS" TTK_OP_API_SO_PATH= PYTHONPATH="$TTK${PYTHONPATH:+:$PYTHONPATH}" \
  "$PY" -m ttk aclnn -i "$SUITE" --validate --pc=1 --plat "$SOC" -o "$VALIDATION"
```

3. **逐行判定**：
   - 不能只看命令退出码——TTK 报告 `INVALID` 时命令仍可能退出 0；必须逐行检查 `$VALIDATION` 中的 `status`，并核对用例名与条数和输入一致。
   - 每条可执行用例都必须能按目标接口完成调用组装；出现缺行、用例重名、接口解析失败或参数绑定失败时，返回对应行与原因并修正生成输入后重生成。
   - 测试空指针的负例须保留对应参数位置与原定非法值，待上板阶段验证算子是否正确拒绝。
