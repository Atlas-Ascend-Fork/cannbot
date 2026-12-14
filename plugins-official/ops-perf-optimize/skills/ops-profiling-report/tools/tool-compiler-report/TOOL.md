---
name: tool-compiler-report
description: ops-profiling-report 的私有编译诊断工具，查询编译记录、对齐源码与设备指令并交付专项报告。
---

# 编译诊断

当前阶段 Agent 使用本轮显式启用 `compiler-report` 的 context。已有编译报错、源码、IR、对象或 JSONL 均可单独分析；新编译及设备验证由执行阶段负责。[生成报告](references/collection.md)

## 查一个函数

`TOOL_DIR` 为本目录。先用简称找出完整符号，再对选定实例取字段：

```bash
python "$TOOL_DIR/scripts/report_query.py" index "$JSONL" --context "$TASK_CONTEXT" --function-contains "$HELPER" --exposure spillcount
python "$TOOL_DIR/scripts/report_query.py" query "$JSONL" --context "$TASK_CONTEXT" --function "$SYMBOL" --exposure spillcount --field spills --field spill_bytes
```

`matched=0` 表示未命中。核对文件、模板实例和 exposure；寄存器压力另查 `pressuremap`。分页用 `--offset/--limit`，截断的字段用 `--value-offset` 续读。完整索引用 `--out` 存盘。

`--field` 只从记录行的 `args` 里选字段。`exposure`、`pass`、`status`、`status_title`、`function`、`loc` 是行级字段，默认投影就会返回，不要写进 `--field`——写进去会出现"记录里有值、`missing_fields` 里又列同一个字段"的矛盾输出。要看原始 `args` 用 `--field '*'`。

行族（`exposure`）取值以 `index` 输出的 `exposures` 直方图为准：不带 `--exposure` 先跑一次 `index`，就知道这份报告有哪些行族、各多少条。工具不校验 `exposure` 取值，写错只会 `matched=0`，不会报错。知识卡按行族组织，名称取自各卡标题：`optimization`（VAG、融合与机会范围事件）、`pressuremap`、`spillcount`、`opcount`、`costmap`、`membytes`、`semantics`、`legalization`。

排查"为什么没融合""压力为什么高"时，先索引再按函数与行族查：

```bash
python "$TOOL_DIR/scripts/report_query.py" index "$JSONL" --context "$TASK_CONTEXT"
python "$TOOL_DIR/scripts/report_query.py" query "$JSONL" --context "$TASK_CONTEXT" --function "$SYMBOL" --exposure optimization
```

第一句给出 `exposures` 与函数清单，第二句取该函数的优化事件行（`status`、`status_title`、`pass` 默认就在投影里）；要看具体参数再加 `--field '*'`。

查询返回 `partial` 时，沿用可读记录，从 `files[].issues` 和 `missing_fields` 标明缺口。退出 2 有两种形态：① 输出 JSON 为 `partial`、`evidence=[]`，改查已有源码、IR 或设备对象；仍无可验证观察时，交付带 `limitations` 的 `incomplete` 专项并继续汇总。② 没有任何 JSON 输出，通常是 `--context` 缺失或其中没有登记 `user_requested_tools`，按下面离线用法补一个 context 再跑。其他错误按具体原因处理。

## 离线最小用法

没有 CANN 或 NPU 时，`report_contract.py --prepare` 的表现取决于所选工具：只选 `compiler-report` 时可以正常返回就绪绑定（它不依赖设备），默认选择 msopprof/msprof 时才返回 `unavailable`。成功返回时，绑定（或 `bindings`）不含 `user_requested_tools`；`unavailable` 时不产出绑定文件。查询仍要用调用方自己的任务 context，已有 JSONL 的离线路径是手写 context 文件后直接查询：

```json
{"user_requested_tools":["compiler-report"],"tools":["compiler-report"],"compiler_reports":["/abs/run/kernel-vec.jsonl"]}
```

把它存为 `task-context.json` 即可作为 `--context` 使用；`compiler_reports` 可省，路径也可在执行时以位置参数传入。

已有设备摘要可直接按 `disasmbleResult.functionData[完整符号]` 读取静态计数。源码归因先核对 case 所选模板及分支，再对齐该构建的基本块或指令。

## 按问题深入

| 问题 | 使用 |
|---|---|
| 解释字段、优化机制或特定 case 的代码路径 | [领域分析](references/analysis.md)、[检索知识卡](references/mechanisms.md) |
| 对比源码、日志、IR 或 JSONL | [文本 diff](tools/compile-feedback/README.md) |
| 对齐静态控制流、块偏移与前后继 | [基本块 CFG](tools/bb-structure/README.md)；仅作静态证据，不代表运行频次 |
| 读设备 ELF、选 fatbin 成员、比较函数指令统计 | [反汇编与摘要](tools/asm-summary/README.md) |
| 冻结证据、逐项校验引用或跨轮复查 | [交接协议](tools/interaction-protocol/README.md) |
| 应维护者要求检查已有宿主记录 | [运行记录检查](tools/run-observability/README.md) |

按[专项交付格式](references/report.md)写 JSON 并生成 Markdown。给出原件支持的最细位置、适用 case、可验证的动作及缺口。入口启动记录只证明入口，内部指令执行需要同镜像的 PC 证据。
