---
name: tool-npusim
description: Ascend 950 及后续平台单卡功能与指令时序仿真，录制、离线报告、逐核流水和 SIMT 分析。
---

# NPUSim

`npusim record "$APP" -s "$MODEL" -n 0 -o "$OUT"` 录制单卡程序。CA 分析流水，PV 仅验功能。原生 `report` 会修改数据库，使用副本。统一入口返回的 `tool_script` 可分开录制、选取目标和解析。

- [启动与导入](references/usage.md) · 直调、注册算子、DSL、核范围、版本差异、空记录排障
- [能力与字段](references/metrics.md) · 指令、依赖、气泡、SIMT Warp、VF、内存和源码
- [微缩与流水分析](../../references/pipeline.md) · `-n` 限日志或报告范围。真正减核需要重算分块和启动参数。
