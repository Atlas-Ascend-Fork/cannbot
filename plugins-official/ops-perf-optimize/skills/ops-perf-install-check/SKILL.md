---
name: ops-perf-install-check
description: 检查 ops-perf-optimize 工作流是否安装完整，核对各客户端的 Skills、Agent 入口、本地知识库和可选 OpModel。用于安装后验收或排查安装缺项。
---

# 检查性能调优工作流安装

使用安装时的目标项目根目录。当前客户端已知时，传入 `--tool`，可选 `opencode`、`claude`、`codex`、`dsh`、`pi`、`hermes`、`trae`、`codearts`。省略 `--tool` 时，脚本检查目标项目中能识别的客户端。若只有共享 Skills 目录，按脚本提示明确客户端。

从本 Skill 所在目录定位脚本，并使用目标项目的 Python 运行。安装本 Skill 前也可以从插件源码运行同一脚本。

```bash
python3 "<本 Skill 目录>/scripts/check_installation.py" --target "<目标项目目录>"
```

向用户报告客户端、目标目录、安装是否完整，以及 Skills、Agent 入口、知识库、OpModel 各项状态。有缺项时列出具体文件或诊断。插件 Skills 包括 `ops-opmodel-toolkit`，OpModel wheel 是可选运行时。文件清单来源不明时将 Skills 完整性标记为待确认。

检查只验证目标项目的安装资产和本地依赖。验证到此结束，无需启动调优工作流。
