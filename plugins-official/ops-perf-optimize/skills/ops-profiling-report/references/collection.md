# 子工具与报告流

`profilers.json` 的 `tools` 是当前接入列表，每项包含 `id`、私有指导文档 `guide`，以及可选的 Python `adapter`。

纯诊断工具用 `kind=diagnostic` 和 `report_adapter` 注册。计时工具也可提交 `diagnostic_only=true` 的专项报告，如 msopprof 仿真 CSV。两者均引用 `evidence` 原件，设 `performance_eligible=false`、`measurements=[]`，可单独或与计时报告一起展示。

准备器 context 可用 `tools` 选择子集，用 `per_tool` 分别传入各工具参数。单工具也可直接传其 context。单个绑定可冻结进测量计划，多个绑定分别使用，不能混为同一统计样本。

Markdown 和 JSON 分别发布，以最后出现的 `profile-report.json` 为完成标志。中断若只留下 Markdown，可用原采集在新目录重新生成两份文件。

## 公共字段

| 字段 | 内容 |
|---|---|
| `provider/case_id/status` | 已接入工具 ID、目标、专项报告状态 |
| `identity/protocol/conditions` | 版本及输入身份、计时口径、warmup/清 L2/NPU 占用证据。未知如实保留 |
| `measurements` | 逐 kernel/launch 的 `kernel/device/pid/duration_us/evidence/line`，耗时统一微秒 |
| `evidence` | 原件的 `{path,sha256}` 列表 |
| `observations/limitations` | 专项发现、缺失项及适用边界 |

## Kernel 对照

`--analysis` 可附同一 case 的 kernel 对照，每个工具使用自己报告中的精确原名。

```json
{"kernel_alignment":[{"case_id":"single","names":{"msprof":"aclnnAdd_AddAiCore_Add","msopprof":"Add_FLOAT32_high_performance_8"},"basis":"同一 single runner 只执行一次 Add，两份采集各有一个目标 launch。"}]}
```

同一 runner 和用例已经由 agent 核实时，可直接让脚本展开观察到的精确对应。母报告按首采的设备、stream、task、开始时间查到运行时名称，再核对另一份报告。唯一名称覆盖该实体的全部首采 launch 且精采中确有该名时才展开。报告表格链接两侧首行及中间任务原件。

```json
{"kernel_alignment":{"case_id":"repeat","runtime":"msprof","detail":"msopprof","basis":"已核对两次使用相同 runner、输入和构建。"}}
```

未精采或待区分的一侧填 `null`，在 `basis` 说明。对照记录每个实体在各份报告中的次数与首条原件位置，跨进程比较实现时，PID、task ID 和发生序号仅在各自的采集内有效。

## 首采和恢复

首次计时前选一个代表例，在实际性能入口运行一次：

```bash
python "$REPORT_SKILL_DIR/scripts/report_contract.py" --initialize --inventory-only --context "$CONTEXT" --out "$FIRST"
```

context 提供 `runner`（绝对可执行路径与参数数组）、`cwd`、`case_id`、`application_device`。读取 `kernel-inventory.json` 的 `kernel_alignment`，根据源码、运行符号、流和调用次序给每行填写 `scope`（target、setup、excluded）及 `basis`。保留原件行引用，将副本用同一命令加 `--analysis <JSON>` 离线复核。在 `reviewed=true` 后按 `target_layout` 选择计时方式。

- `single` 或 `one_of_many` 用 `kernel_timing`。后者需精确限定目标符号和出现序号，避免默认取第一条。
- `multi_kernel` 表示一次调用的多个目标，用 `invocation_timing`，保留同名重复项。比较任一侧为多目标时，两侧统一口径。
- 仍有歧义时去掉 `--inventory-only`，同目录复用 l0，仅补采 msopprof BasicInfo，按 `profile-report.json` 核对两侧。以往已验证的隔离目标仍可在独立目录用 `known_target`（report_op_name、basis）直接精查。

清单只用于归属和量级。全任务复用，调用组成改变才补查。每次独立进程复核实际设备、PID 和目标。

采集失败时可查阶段目录的 `command.json`、`run.log`、`raw/`。原件足够时直接重解析。手动补采只替换原命令输出位置，将原件和日志放入该阶段的 `recovered/raw/` 与 `recovered/run.log`，`recovered/command.json` 保存实际 argv、cwd、returncode 和等价依据 basis。再运行原初始化命令导入。

## 经验

`CANNBOT_PROJECT_ROOT` 指定同项目根，缺省查当前目录向上的最近 `.cannbot`。本地 `profiling-history.jsonl` 可清空。用 `python "$REPORT_SKILL_DIR/scripts/capture_history.py" --tool msopprof` 查看近期耗时，追加 `--operation PipeTimeline --status timeout --seconds 100 --workload mix` 可记录一次观测。只填类别，历史用于选参，不能作为实测成绩。
