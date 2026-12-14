# 运行记录检查工具 · run-observability

本工具仅供维护者按需检查宿主已有的 Agent 运行记录，不参与常规编译诊断，也不作为答复的前置条件。没有这套记录不影响编译问题的诊断，不要求主工作流为此新增记录流程。

工具读取运行记录，检查文件是否齐全、格式和哈希是否一致，再输出文字概览或 JSON。它不运行模型、不改写记录，也不判断答案是否正确、权限隔离是否有效。

## 使用

从仓库根运行：

```shell
python -B tools/run-observability/run_observability.py --help
python -B tools/run-observability/run_observability.py "/path/to/run"
python -B tools/run-observability/run_observability.py "/path/to/run" --json
```

输入目录中的必需文件为 `execution.json`、`input-snapshot.json`、`prompt.txt`、`events.jsonl`、`stderr.txt`、`actions.txt`；`answer.txt`、CLI 版本和帮助记录按实际情况保留。输入需由宿主按此格式提供，本仓库不提供记录生成器。

- 默认输出 Markdown 概览到标准输出；`--json` 输出结构化检查结果。
- 缺失、格式错误或哈希不一致等记录问题返回 `status=invalid`，退出 1。
- 即使文件检查没有发现问题，也返回 `status=warning`，退出 2。这表示记录仍需人工判断，**不是模型通过评测**。自动调用时，不要把这个非零退出码当作工具崩溃，也不要把它改成“通过”。
- CLI 事件仅是部分动作记录；未记录到动作不等于没有其他动作。请求的只读配置不等于系统限制已经验证。

## 怎么看结果

1. 先读 `status`、`execution_status` 和 `semantic_grade`，再看 `problems` / `warnings`。
2. `execution.json.command` 与提取出的 `declared_configuration` 仅表示请求的配置；事件、stderr 和进程状态表示实际观察，二者要分开看，不能互相替代。
3. 对照原始答复与事件。`actions.txt` 只是事件行号索引，动作覆盖仍为 partial；没有记录不证明没有动作。

检查包括必需文件、输出哈希、提示词和输入快照哈希、JSONL 格式、完成/错误事件及动作覆盖声明。未知事件保留索引，不自动改成人工语义判分。工具只输出检查结果，不补写原始记录。失败和超时记录也可检查；答案和实际行为是否符合要求，仍需使用者判断。

[[返回工具入口]]

## 文档链接

[返回工具入口]: ../../TOOL.md
