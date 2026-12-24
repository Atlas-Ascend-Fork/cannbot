# 子工具与报告流

[工具目录](caller-contract.md)介绍可用工具、参数和绑定。读取已有原件可直接用 [prof.py](offline-views.md)，无需生成子报告。

纯诊断工具用 `kind=diagnostic` 和 `report_adapter` 注册。计时工具也可提交 `diagnostic_only=true` 的专项报告，如 msopprof 仿真 CSV。两者均引用 `evidence` 原件，设 `performance_eligible=false`、`measurements=[]`，可单独或与计时报告一起展示。

## 汇总与复用

`python scripts/profile_report.py --report "$CHILD" --out "$OUT"` 汇总工具生成的专项 `profile-report.json`。可重复传 `--report`。首采对照和母报告同名，前者描述目标归属，后者已有 `children`，两者都不作专项输入。可选 `--analysis` 接受 `findings`、`recommendations` 数组及 [kernel 对照](#kernel-对照)。汇总用户明确启用的编译器专项时附 `--context "$TASK_CONTEXT"`。

母报告的 `overlap` 分列报告引用、测量引用与选中引用。对比 `selected_refs` 和 `distinct_selected_rows` 可见选中行是否交叠，`shared_rows` 指回原件。同一原件可用于多个分析视角。文件内容相同也可能是不同执行，独立计时样本数看采集证据。

报告默认不覆盖。msprof、msopprof 的 `report` 和母报告可加 `--reuse`，重新核对原件、选取条件和输出。`--reuse` 返回 `publication.status`，首次生成是 `created`，匹配时为 `reused`。改选、人工修改、旧格式无法核对或只有 Markdown 时保留现场。退出码非零时，输出冲突的 `reason` 会提示差异和可用的新目录。完整输出包含 Markdown 和最后发布的 JSON。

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

[正式计时](../../ops-perf-acceptance-criteria/references/performance-collection.md)用代表例核对目标组成。以下命令在新目录只运行 msprof l0 一次，生成清单。省略 `--inventory-only` 时，未知目标还会运行 msopprof BasicInfo，必要时扩大窗口。

```bash
python "$REPORT_SKILL_DIR/scripts/report_contract.py" --initialize --inventory-only --context "$CONTEXT" --out "$FIRST"
```

context 提供 `runner`（绝对可执行路径与参数数组）、`cwd`、`case_id`、`application_device`。`ready` 表示清单可读，目标归属看 `reviewed`。读取 `kernel-inventory.json` 的 `kernel_alignment`，根据源码、运行符号、流和调用次序给每行填写 `scope`（target、setup、excluded）及 `basis`。保留原件行引用，将副本用同一命令加 `--analysis <JSON>` 离线复核。在 `reviewed=true` 后按 `target_layout` 选择计时方式。

- `single` 或 `one_of_many` 用 `kernel_timing`。后者需精确限定目标符号和出现序号，避免默认取第一条。
- `multi_kernel` 表示一次调用的多个目标，用 `invocation_timing`，保留同名重复项。比较任一侧为多目标时，两侧统一口径。
- 仍有歧义时去掉 `--inventory-only`，同目录复用 l0，仅补采 msopprof BasicInfo，按 `profile-report.json` 核对两侧。精查的 `reviewed` 和已有清单的 `inventory_reviewed` 各自表示该份归属的复核状态。已验证的隔离目标可在独立目录用 `known_target`（report_op_name、basis）直接精查。

清单只用于归属和量级。全任务复用，调用组成改变才补查。每次独立进程复核实际设备、PID 和目标。

`launch_error` 表示启动失败，`missing_output` 表示采集无可用原件。可查阶段目录的 `command.json`、`run.log`、`raw/`。原件足够时直接重解析。手动补采只替换原命令输出位置，将原件和日志放入该阶段的 `recovered/raw/` 与 `recovered/run.log`，`recovered/command.json` 保存实际 argv、cwd、returncode 和等价依据 basis。再运行原初始化命令导入。

## 运行进度与历史成本

已确认的环境和已有可比数据通常可直接沿用。[设备样本视图](samples.md)可查各次耗时、范围和条件。结合任务所需精度判断波动是否影响结论，不设统一阈值。新增指标、验证新假设与复测同一指标的目的不同。用户指定的次数及[正式计时协议](../../ops-perf-acceptance-criteria/references/performance-collection.md)仍适用。

`python scripts/prof.py status "$DIR" --log "$LOG" --pid "$PID"` 可观察原生 CLI 和工作流采集。日志、PID 可选，加 `--wait 30` 等待变化，最多 30 秒。默认访问 512 个目录项，`--limit` 可调整范围。日志标记取最后 64 KiB。应用打印 PASS 后仍可能等待导出。进程状态、日志、文件变化和报告完整性分别解读，短暂无增长无法单独证明挂死。

`python scripts/prof.py history --tool msopprof --operation BasicInfo` 查项目内历史，可按版本、SoC、规模和特性等筛选。以往耗时仅反映已有观测。直接启动的原生命令不会自动登记。

`CANNBOT_PROJECT_ROOT` 指定同项目根，缺省查当前目录向上的最近 `.cannbot`。本地 `profiling-history.jsonl` 可清空。用 `python "$REPORT_SKILL_DIR/scripts/capture_history.py" --tool msopprof` 查看近期耗时，追加 `--operation PipeTimeline --status timeout --seconds 100 --workload mix` 可记录一次观测。只填类别，历史用于选参，不能作为实测成绩。
