# objdump · 设备镜像与指令

反汇编或定位 PC 时，可按需加载 cannbot-skills 的完整 `tool-npu-objdump` Skill（与 prof 同级的 `tool-npu-objdump/SKILL.md`）。未安装也可用 CANN 直接查原镜像。

- **宿主程序、库或封装对象**　`npu-objdump --list-elf "$BINARY"` 查设备成员，改用 `--dump-elf "$BINARY" --verbose` 查核类型、AIV 模式、UB 和栈。直接用 LLVM 可能只见宿主代码。
- **独立设备 ELF**（如 `dump/aicore_binary.o`）可用 CANN 的 LLVM 按函数截取。采样 PC 对应原镜像，运行时绝对 PC 可能含加载基址。

Ascend 950 的 `hiipu64` 样本中，`$x`、`$k`、`$t` 分别标记标量、SIMD（4 字节）和 SIMT（8 或 16 字节）解码区间。映射缺失或从长指令中间开始时，即使退出码为 0 也可能出现 `<unknown>`、`FAKEISA` 或错分，指令数不可靠。

```bash
llvm="$ASCEND_HOME_PATH/bin/llvm-objdump"
"$llvm" -t "$ELF"
"$llvm" -d -l -S -j .text --start-address="$START" --stop-address="$END" "$ELF"
```

按符号表取 `START` 为函数起址，`END` 为起址加函数大小（右端不含），排除标签间的填充。SIMD 的 `.vector.thread`、SIMT 的 `.vector_simt_entry` 或 `__simt_entry` 可辅助定位，函数名和行表无法替代映射符号。

`npu-objdump --sass "$BINARY" --lineinfo --source`（选项见本机 `-h`）显示行号需行表，穿插源码还需源文件。重编译加 `-g` 或 `-lineinfo` 可能改变指令。

`--sass` 经 PATH 调用 LLVM，可用 `readlink -f "$(command -v llvm-objdump)"` 核对后端。兼容名 `msobjdump` 指向同一程序时，换名不增加解码覆盖。

[逐 PC 采样与执行记录](../../references/offline-views.md#指令热点与执行记录)可核对运行情况。用户明确启用 [compiler-report](../tool-compiler-report/TOOL.md) 时可用 [asm-summary](../tool-compiler-report/tools/asm-summary/README.md) 做函数统计与对比。
