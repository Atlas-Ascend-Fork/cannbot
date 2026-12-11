# DT 设计说明：插件知识卡使用 Hook 与进化会话启动器

> 对应特性：`ascendc-ops-perf-evolution` 插件新增的 `knowledge-card-use` Hook
> 与 `launch_evo_session.sh` 启动器（cann/cannbot PR #519）。
> 本文档用于说明测试范围、场景分析、用例追踪与覆盖统计，作为 DT 设计与评审举证。

## 1. 被测特性与范围

### 1.1 被测对象

| 被测对象 | 路径 | 职责 |
|---|---|---|
| 知识卡读取 Hook（包装脚本） | `hooks/knowledge-card-use.sh` | 将 PostToolUse(Read) stdin 转发给 Python 实现 |
| 知识卡读取 Hook（实现） | `hooks/knowledge_card_use.py` | 识别知识卡路径，追加 `card_use` JSONL 事件；fail-open |
| 进化会话启动器 | `scripts/launch_evo_session.sh` | 参数校验、策略签名注入、会话环境注入、前后台启动 |

### 1.2 不测范围

- 不实际启动 Claude Code / 不调用真实模型：用 `CLAUDE_BIN` 指向假可执行文件，只校验 argv 与注入的环境变量。
- 不依赖 NPU、CANN、网络或任何第三方 Python 包；只要求 `python3` 与 `bash`。
- 不测 `hooks/lib/*`、`loop-*.sh`、`init.sh` 参数与清单一致性：这些已由 PR #453 覆盖，本套 UT 只补齐其未覆盖的 Hook 与启动器。

## 2. 测试策略

1. **沙箱隔离**：复用 `tests/helpers/plugin_sandbox.py`，每个用例复制一份插件到临时目录，`HOME`、项目目录、事件日志全部落在临时目录。
2. **纯函数优先**：`card_key()` 直接做表驱动测试；Hook 的端到端行为通过 `bash hooks/knowledge-card-use.sh` + stdin JSON 驱动。
3. **假可执行文件**：启动器测试用 `tests/scripts` 内生成的假 `claude` 脚本记录 argv 与关键环境变量；脚本先写临时文件再原子 rename，避免后台进程写到一半被读取造成偶发失败。
4. **测试替身契约**：假 `knowledge_sig.py` 校验 `ids --prompt <prompt_path>` 子命令与参数，防止 launcher 传参回归被固定返回值掩盖。
5. **fail-open 显式验证**：Hook 的所有异常路径都断言 `exit 0` 且不写事件日志，保证记账失败不会阻塞进化 agent。
6. **无外部副作用**：所有写操作限定在临时目录；测试结束自动清理。

## 3. 场景分析

### 3.1 功能场景（F）

| ID | 场景 | 预期 |
|---|---|---|
| F-01 | 读取 `cards/p12_*.md` | 产生 `card_use` 事件，`strategy_id=P12` |
| F-02 | 读取 D/A/R 卡片 | `strategy_id` 分别为 D5/A3/R2 |
| F-03 | 读取 `runbooks/performance/p7_*.md` | `strategy_id=P7` |
| F-04 | 读取 `discovered/disc_x185.md` | `strategy_id=X185` |
| F-05 | 读取 `failure_patterns/f7_*.md` | `strategy_id=F7` |
| F-06 | 事件字段完整性 | `event/schema_version/action/reason/tool/query_id/card/sha256` 均符合契约 |
| F-07 | 环境变量上下文 | `session_id/round/variant/agent_role` 从 env 复制 |
| F-08 | 多次读取同一卡片 | 追加多条事件，不覆盖已有日志 |
| F-09 | 事件日志目录不存在 | 自动创建父目录后写入 |
| F-10 | 启动器默认参数 | 默认 device=0、model、round=1、variant=parallel_0 |
| F-11 | 启动器显式参数 | `--device/--model/--round/--variant` 覆盖默认值 |
| F-12 | 策略签名注入 | 存在 `knowledge_sig.py` 时注入 `CANNBOT_STRATEGY_SIG` |
| F-13 | 前台/后台启动 | 前台 exec 并透传退出码；后台写 `run.pid`/`run.log` |
| F-14 | 会话环境 | `CANNBOT_KNOWLEDGE_EVENT_LOG/SESSION_ID/EVO_ROUND/EVO_VARIANT/AGENT_ROLE`、`ASCEND_RT_VISIBLE_DEVICES` 正确 |

### 3.2 异常场景（E）

| ID | 场景 | 预期 |
|---|---|---|
| E-01 | stdin 不是合法 JSON | exit 0，不写日志 |
| E-02 | stdin 是 JSON 数组/非 dict | exit 0，不写日志 |
| E-03 | 缺 `tool_input` / `file_path` / 路径非字符串 | exit 0，不写日志 |
| E-04 | 路径不是知识卡 | exit 0，不写日志 |
| E-05 | 未配置 `CANNBOT_KNOWLEDGE_EVENT_LOG` | exit 0，无副作用 |
| E-06 | 事件日志路径不可写 | exit 0（fail-open） |
| E-07 | 卡片文件不存在 | 仍记录事件，`card_sha256=null` |
| E-08 | 启动器缺 `--workdir/--prompt/--evo-dir` | exit 2 + usage |
| E-09 | prompt/workdir 不存在或类型不对 | exit 2 + 明确错误 |
| E-10 | 非法 UUID（flag 或 env） | exit 2 + UUID 提示 |
| E-11 | 未知参数 / 选项缺值 | 非 0 退出，不产生运行产物 |
| E-12 | 假 sig helper 收到错误子命令/参数 | 非 0 退出，防止 launcher 参数回归被掩盖 |

### 3.3 边界场景（B）

| ID | 场景 | 预期 |
|---|---|---|
| B-01 | 零填充与大小写路径（`p007`、`.MD`） | 归一化为 `P7`/`P3` |
| B-02 | 裸 ID（`P007`） | 不被误认为路径（该 Hook 只处理文件路径） |
| B-03 | 非 `.md` 后缀 / 带额外后缀 | 不记录 |
| B-04 | 空卡片文件 | `sha256` 为空内容的哈希 |
| B-05 | 路径含空格 | 正常匹配并记录 |
| B-06 | `agent_role` 为空 | 回退为 `hook` |
| B-07 | 空 prompt 文件 | 正常启动，`-p` 为空串 |
| B-08 | 路径含空格（workdir/evo/prompt） | 正常启动 |
| B-09 | 多段策略签名 | 启动器原样透传 helper 输出 |
| B-10 | 前台假程序非 0 退出 | 启动器透传相同退出码 |

## 4. 用例追踪矩阵

| 场景 ID | 测试文件::测试函数 |
|---|---|
| F-01/F-02/F-03/F-04/F-05 | `hooks/test_knowledge_card_use.py::CardKeyTest::test_card_paths`、`test_runbook_performance_path`、`test_discovered_path`、`test_failure_pattern_path`、`test_all_card_families_emit_stable_ids` |
| F-06 | `KnowledgeCardUseHookTest::test_p_card_emits_complete_event` |
| F-07 | `test_environment_context_is_copied`、`test_empty_agent_role_falls_back_to_hook` |
| F-08 | `test_duplicate_reads_append_two_events`、`test_existing_log_lines_are_preserved` |
| F-09 | `test_log_parent_directory_is_created` |
| F-10/F-11 | `scripts/test_launch_evo_session.py::test_background_injects_default_environment`、`test_cli_flags_override_defaults`、`test_environment_defaults_are_used` |
| F-12 | `test_strategy_signature_is_injected`、`test_no_sig_helper_prints_none`、`test_empty_sig_helper_output_prints_none` |
| F-13 | `test_valid_uuid_is_forwarded_in_foreground`、`test_foreground_preserves_fake_exit_code`、`test_background_injects_default_environment`（run.pid/run.log） |
| F-14 | `test_background_injects_default_environment` |
| E-01/E-02/E-03 | `test_malformed_json_exits_zero_without_log`、`test_json_array_payload_exits_zero`、`test_empty_stdin_exits_zero`、`test_missing_tool_input_exits_zero`、`test_missing_file_path_exits_zero`、`test_non_string_file_path_exits_zero` |
| E-04 | `test_non_card_path_is_ignored`、`test_non_card_paths_return_none` |
| E-05/E-06 | `test_no_event_log_configured_has_no_side_effect`、`test_unwritable_log_path_is_fail_open` |
| E-07 | `test_missing_card_file_still_records_event` |
| E-08/E-09 | `test_missing_required_arguments`、`test_prompt_file_missing`、`test_prompt_path_is_directory`、`test_workdir_missing`、`test_workdir_path_is_file` |
| E-10 | `test_invalid_session_id_flag`、`test_invalid_session_id_environment` |
| E-11 | `test_unknown_argument`、`test_option_missing_value` |
| E-12 | `test_sig_helper_rejects_wrong_arguments` |
| B-01/B-02 | `test_zero_padding_in_paths`、`test_zero_padded_id_is_normalized`、`test_uppercase_extension_and_segment`、`test_uppercase_path_is_matched`、`test_bare_ids_are_not_paths` |
| B-03 | `test_out_of_range_suffix_does_not_match`、`test_no_md_suffix_is_not_a_card` |
| B-04 | `test_empty_card_file_uses_empty_sha256` |
| B-05 | `test_directory_with_spaces_in_path` |
| B-06 | `test_empty_agent_role_falls_back_to_hook` |
| B-07/B-08 | `test_empty_prompt_is_accepted`、`test_paths_with_spaces` |
| B-09 | `test_sig_helper_multiple_segments_uses_first` |
| B-10 | `test_foreground_preserves_fake_exit_code` |

## 5. 覆盖统计

| 模块 | 用例数 |
|---|---:|
| `tests/hooks/test_knowledge_card_use.py` | 32 |
| `tests/scripts/test_launch_evo_session.py` | 22 |
| **本特性新增合计** | **54** |
| 插件既有 UT（PR #453） | 63 |
| **插件 UT 全量** | **117** |

- 功能场景 14 项、异常场景 12 项、边界场景 10 项，全部有对应用例。
- 测试不依赖 NPU/CANN/网络，运行结束工作区保持干净。

## 6. 环境与运行

```bash
cd plugins-community/ascendc-ops-perf-evolution
python3 tests/test_all.py          # 全部模块（含 PR #453）
# 或单独运行本特性
python3 tests/hooks/test_knowledge_card_use.py
python3 tests/scripts/test_launch_evo_session.py
```

## 7. 评审记录

> 由 PR 评审回填。建议记录：评审人、日期、意见、结论。

| 评审人 | 日期 | 意见 | 结论 |
|---|---|---|---|
| gcw_jgaxEIUq（wenzhongzhen） | 2026-12-11 | ① 后台 fake Claude 直接写目标文件，测试可能读到未写完的内容；② fake sig helper 不校验参数，launcher 传参回归测不出 | 已修复（commit `0ed7312`）：fake Claude 改为临时文件 + 原子 rename；fake helper 校验 `ids --prompt <prompt>` 并新增反例测试；两条 discussion 已 resolved |
