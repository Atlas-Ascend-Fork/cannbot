# baseline（基线）报告模板

## 1. `环境检查报告.md`

```markdown
# 环境检查报告

## 1. 平台

- SoC：Kirin9030
- CANN：<version> / <root>
- Python：<executable> / <version>
- Simulator 库：<path>
- msopprof：<path>

## 2. 检查结果

| 检查项 | 状态 | 说明 |
|---|---|---|
| CANN | PASS/FAIL | |
| Simulator 库 | PASS/FAIL | |
| msopprof | PASS/FAIL | |
| run.sh | PASS/FAIL | |
| scripts | PASS/WARN | |
| cases/golden | PASS/FAIL | |
| ext_lib | PASS/WARN | |

## 3. 警告理由

- ...

## 4. 结论

- 没有失败；可以开始采集。
```

## 2. `性能基线.md`

```markdown
# Kirin 性能基线

## 1. 输入与版本标识

- operator：<name>
- code_dir：<path>
- source SHA：<sha>
- _sim SHA：<sha>
- CANN/SoC：
- cases SHA：
- golden SHA：

## 2. 用例

| 用例 | shape | attrs | 分支 | 选择依据 |
|---|---|---|---|---|

## 3. 协议

- 每个用例单次运行，span_cycles 取该次实测值
- 每个用例使用独立 CAMODEL_LOG_PATH
- 每个用例都有 trace 结果（complete/partial/unavailable）
- total tick 仅交叉记录

## 4. camodel 基线

| 用例 | span_cycles | vec_busy | vec_gap | scalar_blocked | issque_full | trace_status |
|---|---:|---:|---:|---:|---:|---|

## 5. 功能基线

- 全量用例数：
- PASS/FAIL/SKIP：
- strict/conditional：
- 已知基线失败：

## 6. 结论

- 覆盖类别（分支和 shape 覆盖）：
- trace 覆盖：
- 未决项：
```

## 3. `阶段总结.md`

```markdown
# baseline 阶段总结

## 1. 做了什么

- 预检、用例确认、构建、功能基线、camodel、trace。

## 2. 获取了什么成果

- 关键指标：
- 关键输出文件绝对路径：
- 与目标差距：

## 3. 未决项与下一动作

- ...
```

## 4. 输出文件树

```text
$OUTPUT_DIR/
├── kirin-manifest.json（运行级）
├── kirin-identity.json（运行级）
├── kirin-state.json（状态，3.8 初始化）
├── 性能调优报告.md（由状态文件生成）
├── 性能基线.md
└── baseline/
    ├── 环境检查报告.md
    ├── preflight-report.json
    ├── cases/
    │   ├── perf-cases.yaml
    │   ├── functional-full.yaml
    │   └── functional-acceptance.yaml
    ├── source-snapshot/
    ├── source-compatibility.md
    ├── functional-acceptance.md
    ├── functional-baseline.json
    ├── camodel/<case>/sim_log/、camodel/<case>/run.log、camodel/<case>/result.json
    ├── camodel-summary.json/csv
    ├── trace/<case>/OPPROF_*/simulator/trace.json
    ├── trace-analysis/<case>.md/json
    └── 阶段总结.md
```
