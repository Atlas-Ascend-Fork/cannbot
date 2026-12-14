# 摘要字段与分类

| 字段 | 含义 |
|---|---|
| `version` | 工具版本。 |
| `filename` / `filesize` / `filemd5` | 原始输入的绝对路径、字节数、MD5。 |
| `restime` / `restimeUnit` | 本次分析耗时，单位 `ms`。 |
| `deviceFile` | 实际设备对象的路径、大小、MD5；`kind` 为 `device_elf` 或 `elf_section`，后者另含 `section`。 |
| `mappingSymbols` | 设备对象的 mapping symbol 信息。 |
| `instructionRules` | 使用的规则文件路径及其 `complete` 设置。 |
| `disasmbleResult` | 指令统计对象，字段拼写固定为此形式。 |

### 总体统计：disasmbleResult

| 字段 | 含义 |
|---|---|
| `totalinst` | 所有函数的静态指令条数之和，不是运行时执行次数。 |
| `kernelnumber` | kernel 函数数量。 |
| `simdvfnum` | SIMD VF 数量。 |
| `simtvfnum` | SIMT 入口与 SIMT 子函数数量之和。 |
| `simtentrynum` / `simtsubfuncnum` | SIMT 入口数量 / SIMT 子函数数量。 |
| `subfuncnum` | scalar 子函数数量，不含 kernel、SIMD VF、SIMT 入口或 SIMT 子函数。 |
| `functionData` | 按完整函数名索引的函数统计对象。 |

### 单个函数：functionData[函数名]

| 字段 | 含义 |
|---|---|
| `functype` | `kernel`、`scalarSubfunc`、`simdvf`、`simtvf` 或 `simtsubfunc`。 |
| `device` | `vector`、`cube`；仅由入口特征识别且模式不明的 kernel 为 `vector/cube`；其他模式不明的 scalar 子函数为 `null`。 |
| `instructionDomain` | 实际使用的指令规则域：`scalar`、`simd` 或 `simt`。 |
| `pc` / `pcHex` | 函数起始 PC，分别为整数和十六进制字符串。 |
| `section` / `size` | 函数所在 section / 函数范围的字节数。 |
| `aliases` | 同地址函数符号的其他名称；没有时为 `[]`。 |
| `instnumber` | 函数的静态指令条数。 |
| `categoryCounts` | 按 JSON 原始类别名统计，保留 SIMD 的 `_s`、`_p`、`_v` 分类。 |
| `ldinst.instnum` / `stinst.instnum` | load / store 指令条数。 |
| `ldinst.ldstackinst` / `stinst.ststackinst` | 其中使用栈基址的 load / store 条数，是上一项的子集。 |
| `instructionCounts` | 按实际助记符统计的条数。 |
| `classification` | 分类覆盖情况：`complete` 是否全部匹配，`classifiedInst` 已匹配条数，`pendingInst` 待分类条数，`pendingMnemonics` 待分类助记符及条数。 |

其他分类计数字段由规则文件决定：类别 `mte` 输出为 `mteinstnumber`，其余非 load/store 类别输出为“类别名 + `inst`”，例如 `arithmeticinst`、`register_moveinst`、`branchinst`、`syncinst`。SIMD 的同类 S/P/V 计数会汇总到这些字段，原始分组仍在 `categoryCounts` 中。

规则中未提供的非 load/store 类别不生成对应字段；load/store 类别未提供时，对应计数为 `null`，不要当作 0。输出不包含 `registerBanks`。

## 4. 函数与指令如何分类

函数判定按以下优先级进行：

| 特征 | 函数类型 | 指令规则域 |
|---|---|---|
| 名称以 `_mix_aic` / `_mix_aiv` 结尾 | kernel，device 分别为 cube / vector | scalar |
| 名称含 `.vector.thread` 模式段 | SIMD VF | simd |
| 名称含 `simt_entry` 模式段 | SIMT 入口 | simt |
| 未命中以上特征，第一条指令长度 ≥ 8 字节 | SIMT 子函数 | simt |
| 名称含 `.vector` / `.cube` 模式段 | 对应编译模式的 scalar 子函数 | scalar |
| 其余函数 | scalar 子函数，可用 `--device` 补充模式 | scalar |

对尚未认定为 kernel 的 scalar 函数，从入口扫描到第一条 scalar `branch` 类指令之前；若遇到 `ADDI X30, X29, #立即数`，则识别为 kernel。立即数可为十进制或十六进制。此规则不覆盖已识别的 SIMD/SIMT 类型。cube 模式与 SIMT 子函数特征冲突时直接报错。

指令只在所属规则域内，按助记符开头做不区分大小写的前缀匹配，长前缀优先，不跨 scalar/SIMD/SIMT 匹配。JSON 设为 `complete: true` 时，未匹配指令会使分析失败；设为 `false` 时，未匹配项计入 `classification`，不会随意塞进其他类别。

栈访问按 load/store 操作数中的**内存基址**识别：scalar 使用 `X30`，SIMD 使用 `S95`，SIMT 使用 `R2`。这是静态栈访问条数，不代表所有访问都是 spill，也不估算访问字节数。

解码前会检查 mapping symbols（包括 `$t`、`$x`、`$k` 代码映射和 `$d` 数据映射）及函数范围；不是要求每个文件同时具备所有类型。缺失或冲突时拒绝分析。函数内无法完整解码或出现 `<unknown>` 时不生成摘要；函数范围外的对齐填充不计入指令统计。
