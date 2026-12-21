# Ascend 950 DSL 单卡重放

通过 [NPUSim](../tools/tool-npusim/TOOL.md) 启动应用，优先使用已验证的单次具体入口。[微缩](pipeline.md)与原规格重放分别标注作用范围。

## 上板保存，单次重放

保存输入、输出、生成代码、设备 ELF、编译参数、入口、tiling、block 数和 stream 配额。原始输入的 dtype、物理布局、storage_offset、stride、别名与输出副作用随快照保留。NZ 保存原 owning storage 字节与格式标识，恢复 storage 后重建 view。先记录 D2H 与同步状态，再执行原 Golden。示例见[身份与重放](identity-and-replay-evidence.md)。

模型默认配额可能与实卡不同。复现原例时从快照恢复实际配额；减核时用独立 runner 在 tiling 前调整配额并复核选路。保留生成 ASC、实际加载对象及设备代码差异。模型型号触发 fallback 时不要将该图归为目标路径。

## 报告失败与目标 DB 选择

准备 kernel 也可含有效指令。结合 launch 名册、KernelInfo 与符号或 PC 选择目标 DB。在工作副本上重做报告，保留原始 SQLite 与日志。索引未生成时查看实际 results 下的逐核 trace。

## `aclprofRangePop failed with status -1`

旧版 DSL 可能在 host profiling callback 或退出阶段失败。核对具体版本和返回码，优先用已验证的直接入口。保留失败阶段，即使有模型图也只用于排障。
