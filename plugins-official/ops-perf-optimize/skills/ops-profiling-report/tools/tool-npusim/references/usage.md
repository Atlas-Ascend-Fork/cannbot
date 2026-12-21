# 录制和报告

使用任务 CANN 的 `set_env.sh`，在独立仿真进程清除板卡可见性映射。用 `npusim record --help`、`npusim report --help` 看实际参数。例中 `TOOL` 取绑定的 `report_context.tool_script`，输出用新目录。

```bash
python "$TOOL" inspect --soc "$SOC"
python "$TOOL" record --soc "$SOC" --case-id "$CASE" --cwd "$WORK" \
  --model ca --cores 0 --timeout 180 \
  --golden-marker "$PASS_LINE" --out "$CAP" -- "$APP" "${ARGS[@]}"
python "$TOOL" inspect --record "$CAP"
python "$TOOL" report --record "$CAP" --select "$DB_NAME" --basis "$MATCH" \
  --cores 0 --out "$RESULT"
```

- CA 默认只取基础特性（支持 `--feature-list` 且未显式设采集环境时）。需要归因再加 `--features vec-ipc,bubble` 等。核实实际日志核、指令数与 Golden。特性停滞时可退回最小集或缩减核范围。
- `inspect --soc` 显示同项目同工具的近期耗时和成败。可选 `--workload simt|vector|cube|mix`、`--size micro|small|large` 记录或筛选。
- `$SOC` 是目标型号。0.8.0 的两种模型参数 `Ascend950`、`Ascend950DT` 分别使用 9589、9599 目录。保留实卡 SKU 与模型身份，核配额可能不同。新型号查所装版本，缺模型或入口不支持时注明缺口，继续可用的板上分析。
- 可执行程序自带单次直调及输出检查。注册算子可用加载自定义包的单次 AscendCL runner，传真实 ELF、key、tiling、动态 UB、workspace、调度和输入。`--object-file` 为报告提供设备 ELF，不能直接执行裸 .o。Python 脚本传解释器和参数，框架受限时用[已核验的具体入口](../../../references/ascend950-dsl-simulation.md)。
- 原生 `record` 支持命令字符串或可执行文件配 `-u`，单卡用 `--chip 1`。新版本 `--sim_mode ca|pv`、`--timeout`（秒）、`--feature-list`。旧版默认 CA、`--pv` 切换，省略不支持的选项，必要时外层限时。同为 0.8.0 也有差异。
- 原生 `-n` 可取 `0`、`0-2,5`、`all`。record 指定日志核，report 指定已有记录的解析核。少量 block 也可能分布在不连续物理核，优先按 DB 选核。小样已减核而分配未知时可录 all。
- 从名册按实际调用顺序、KernelInfo、设备符号或 PC 确认 DB。准备核也可能有指令。多个目标重复 `--select`。仅有原生录制时传 `--record <归档>`、`--case-id`、`--soc`、`--model`。已有报告可用 `--existing-report` 离线导入。`--golden-marker` 匹配去除首尾空白后的完整日志行。录制可用 `--identity` 绑定实现、输入和分块 JSON（含 `case_id` 和原件 `evidence`）。外部校验用 `--golden` 提供含 case_id、status 和 evidence 的 JSON。
- `record -g` 返回成功时报告仍可能失败。原始 SQLite 只读，report 在新副本上执行。上游检查 Python SQLite、helper 和数据契约版本，重解析用匹配的环境。分开检查程序退出、输出、录制和解析，超时或失败片段只用于排障。

对 Python 的 ctypes 启动程序，若 helper 报 RTLD_NEXT 找不到 aclrtLaunchKernelWithHostArgsImpl，可在单独的重放进程尝试用 `ctypes.CDLL("libascendcl.so", mode=ctypes.RTLD_GLOBAL)` 加载模型运行库。先核对加载来源，再验证输出和指令记录。

若 Golden 通过但没有指令，查 `record/cannsim_helper.log` 的注册延迟和 `start_events`。短程序在回调注册前结束时，可在确认 helper 支持后仅对子进程设 `CANNSIM_HELPER_REGISTER_DELAY_MS=1`，重新录制并检查事件。无有效目标时检查核范围和入口。采集停滞可用 `--features ''` 仅录基础事件，核对其覆盖。仅解析失败时复用原件。

[上游指南](https://gitcode.com/cann/npu-simulator/blob/ae61299826a436971b0c4ddc3983f95a6fe154b3/docs/zh/user_guide/01_user_guide.md)
