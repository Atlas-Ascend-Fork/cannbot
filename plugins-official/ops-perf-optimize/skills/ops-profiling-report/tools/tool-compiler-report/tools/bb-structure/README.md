# 基本块控制流结构

`bb_structure.py` 使用与设备对象同套 CANN 工具链的 `bisheng-tune` 重建 ELF 中的函数与基本块关系，输出块偏移、指令数、对齐、前驱和后继。用于将编译器 CFG 与源码、静态指令摘要对齐；它不提供运行频次或热点判断，需结合同一构建的 profiling 证据。

## 使用

Python 3.10+，支持保留函数符号的设备 ELF、ET_REL 设备对象，以及 section 中含完整设备 ELF 的受支持 wrapper。ET_REL 输入还需兼容的 `ld.lld`。

```bash
# TOOL_DIR 为 tool-compiler-report 目录
python "$TOOL_DIR/tools/bb-structure/bb_structure.py" kernel.o --out-dir bbstruct
python "$TOOL_DIR/tools/bb-structure/bb_structure.py" kernel.o --function '完整函数名' --out-dir one-function
python "$TOOL_DIR/tools/bb-structure/bb_structure.py" kernel.fatbin --device-section .aicore_binary --out-dir bbstruct
```

`bisheng-tune` 与 `ld.lld` 可通过 `--tune`、`--ld-lld` 指定，也可使用 `BBSTRUCT_TUNE`、`BBSTRUCT_LD_LLD` 环境变量或 `PATH`。已链接 ELF 无需 `ld.lld`。

成功输出 `bbstructure.json`、原始 `cfg.txt` 和命令记录 `commands.json`；wrapper 输入另存提取的 `device.o`，ET_REL 输入另存 `linked.elf`。完整选项见 `--help`。

块标签是 tune 生成的临时标识，不应用于跨构建匹配；按函数内相对偏移及边关系比较。结果来自最终二进制的 CFG 重建，不保证保留编译中间阶段全部块边界；对齐填充可能计入块大小。已 strip 函数符号的对象无法恢复完整结构。工具不会覆盖已存在的输出目录。

每个函数包含 `name`、`address`、`sizeBytes`、`unknownCF`、`blocks`。块字段为 `label`、`start`、`end`、`sizeBytes`、`instrCount`、`alignment`、`entry`、`successors`、`predecessors`；偏移相对函数起点，末块终点取 CFG 中声明的函数大小。仅输出 simple 函数，显式未知控制流通过 `unknownCF` 标记。

诊断阶段优先分析同次构建的已链接 ELF。ET_REL 自动链接会生成新产物，需要时交由实施 Agent 准备，再返回分析；无需设备执行。已知 m200/m200-vec ELF 会在调用外部工具前拒绝。退出 0 表示成功，退出 2 输出含 `error`、`message` 的 JSON；已创建输出目录时失败也会保留命令记录。
