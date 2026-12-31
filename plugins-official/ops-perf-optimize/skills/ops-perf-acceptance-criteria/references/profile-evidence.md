# 报告采集与性能证据

工作流管理身份、采样与验收，测量通过 `ops-profiling-report` 的 [调用契约](../../ops-profiling-report/references/caller-contract.md) 执行。按测量目的请求绑定（context 的 `measurement` 取 `kernel_timing` 或 `invocation_timing`），收到绑定后再冻结计划。

## 采样

使用 `kind=profile_comparison`，按[正式计时](performance-collection.md#正式计时)登记计划。首次只采原版时省略 `candidate_variant` 和候选相关记录。

正式计划沿用 `workflow_state.py inspect` 的 `performance_standard`。通过 `--prepare` 的同名 context 传入。纯统计变化可以引用已有独立样本重新汇总，协议改变只补采不可比部分。用新结果目录保留原件。

大文件在登记前用 `profile_payload.py pack FILE --out STORE` 按原内容去重、无损压缩。输出 JSON 可作 `actual_output` 收据，`verify REF.json` 验证原始摘要，`restore REF.json --out FILE` 按需恢复。压缩成功后仅清理自己生成且无人引用的展开文件。正式 runner 所需输入保持可用。

## plan schema 1

文件收据为绝对路径 `{path,sha256}`，可附 `kind:file`。

| 字段 | 内容 |
|---|---|
| `kind/manifest/collection/effect_case_id/soc` | 计划类型、manifest 收据、性能集合键、唯一 case、SoC |
| `baseline_variant/candidate_variant/identities` | 双方名称与身份 |
| `physical_device/logical_device/frequency_policy/rated_frequency_mhz` | 设备映射与频率。`rated`（默认）核对额定频率，`record_only` 仅记录实测值 |
| `device_binding` | 所选工具的运行时设备绑定，由 `report_contract.py --prepare --application-device` 返回；编号与 environment 整组使用，见[设备契约](../../ops-profiling-report/references/device-context.md) |
| `tool/protocol/report_context` | 报告入口提供的工具收据、协议及可选上下文 |
| `environment/snapshot/precision_policy` | 环境（含绝对 ASCEND_HOME_PATH）、逐输入文件 SHA 的 JSON 收据、原比较器策略收据 |
| `samples_per_variant/order` | 配置的常规样本数和实际采集顺序（含复用）。每项为 `{slot,variant,sample_index}`，slot 连续，各版本样本从 0 连续编号，可单独增加。 |
| `retry_policy` | 固定 `failed_without_published_report_only` |
| `reuse` | 可选 `{版本名:{collection:{path,sha256},variant:原版本名}}` |

每版身份含 `execution_identity`、生成文件收据 `generated`、绝对 `runner` argv、`cwd`、`precision` 和报告入口所需的目标信息。解释器或包装启动器另附 `launcher` 文件收据，被测产物仍由构建/加载链验证。

精度收据含 status、case_id、source、input_snapshot、execution_identity、policy、returncode、comparison_log、actual_output。同版本同输入复用精度，后续采集使用纯性能 runner。

原版源码可用 `source_archive={manifest,original_source,original_snapshot}` 收据绑定字节等价的归档，或用相同 commit 与 `git-tree-v1` 树身份绑定 worktree。

## 采集、复用与恢复

```bash
python "$WORKFLOW_SCRIPTS/profile_evidence.py" --plan "$PLAN" --register "$REGISTRATION"
nohup python "$WORKFLOW_SCRIPTS/collect_profile.py" \
  --plan "$PLAN" --registration "$REGISTRATION" --out "$CAPTURES" \
  > "$DRIVER_LOG" 2>&1 < /dev/null &
```

注册收据独占创建并登记到 workflow-state。采集目录绑定 plan 与 registration，同计划恢复时复用成功 slot。每 attempt 保留命令、环境、起止时间、退出码及原件，逐 slot 落盘。

有已完成采集时，在注册前执行 `collect_profile.py --plan draft.json --reuse-from previous/collection.json --out plan.json`，自动匹配原版与已有实现身份。匹配唯一且通过全部收据检查后，使用新的 `plan.json` 正常注册。匹配失败时先查明差异，按需补测。已注册计划保持不变。

`reuse` 引用已完成 collection 中指定版本的全部样本。身份、输入、设备、环境、工具、频率策略和协议一致时，沿用原编号和收据，保留 `reused_from`。补测用新计划和新目录，只采新增编号。

已有原件的 `needs_review` 先恢复解析，原 attempt 和失败日志保存在 `recovery-*` 中，必要字段通过后继续采集。完整诊断报告按需生成。仅无已发布报告且无 export 原件的失败允许新 attempt。

正式样本保留 `device_binding_file` 与 `target_process` 收据。采集器核对进程、目标和原件，生成 `collection.json` 和 `baseline.csv`，有候选时同时生成 `candidate.csv`。`collection.json.timing` 保留首次产出成本，命令返回的 `timing` 只计本次调用。

按[性能评价标准](performance-jitter-policy.md)汇总两侧 CSV。多 kernel 由所选适配器按目标组成求和。MC²、多 rank 等无法确认完整覆盖的部分保持待定。
