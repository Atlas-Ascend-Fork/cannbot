# 生成或对比设备指令摘要

已有摘要时，按完整函数名读取 `disasmbleResult.functionData[符号]`，保留目标成员、PC、静态计数和单位。栈 load/store 表示以栈寄存器为基址的访存；确认 spill 可对齐同函数的分配后编译记录。[特殊字段与分类规则](fields.md)

从设备对象生成摘要需要同套 SDK 的 LLVM：

```bash
python asm_summary.py kernel.o --objdump /sdk/bin/llvm-objdump --out-dir result
python asm_summary.py kernel.fatbin --device-section .aicore_binary --objdump /sdk/bin/llvm-objdump --objcopy /sdk/bin/llvm-objcopy --out-dir member
python asm_summary.py diff before/summary.json after/summary.json --out diff.json
```

输入可以是保留函数与 mapping symbols 的设备 ELF，或 section 内含完整设备 ELF 的容器。单成员自动选取，多成员按错误信息选择 section。工具路径也可通过 ASM_SUMMARY_OBJDUMP、ASM_SUMMARY_OBJCOPY 或 PATH 提供；objcopy 优先查找 objdump 的同级目录。输出使用新目录，包含设备副本、disassembly.txt、summary.json 和 commands.json；容器另存 wrapper-copy.o。解码覆盖不完整时查看错误及 commands.json，使用支持目标的工具和未 strip 对象重新生成。

diff 可离线对比两份相同规则生成的摘要或 disasmbleResult，按完整符号对齐，列出增删、PC 或计数变化；计数相同也可能操作数不同。缺值、null 和零分别保留。成功（包括有差异）返回 0，输入、解码或读写错误返回 2。规则、模式和超时选项见 `--help`。
