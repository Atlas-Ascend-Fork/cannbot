# 证据交接与跨轮复查

从工具根目录运行。把 TMPDIR 设在本轮产物目录，便于保留交接目录。使用 Python 3.10+ 标准库。

```bash
python tools/interaction-protocol/interaction_protocol.py begin --question "$QUESTION" --artifact "$REPORT" --role quick-answer
python tools/interaction-protocol/interaction_protocol.py finish --work-dir "$WORK_DIR"
```

`begin` 冻结文件及哈希，返回 work_dir、prompt、reply_schema 和 reply 路径。按 prompt 组织观察和推断，将 JSON 写入 reply。证据定位使用快照内的文本行、JSON Pointer 或 JSONL 行。字段格式见 [v0.2 schema](interaction.schema.json) 或生成的 reply.schema.json。

复查时传 `--prior "$PREVIOUS_WORK_DIR"`，可用 `--prior-claim` 选命题，`--change` 写明变化，`--artifact` 补新材料。原问题可用 `--question-file`，额外判断用 `--check-question`。三种 role 复用当前实例，expert 用于机制解释。

`finish` 校验引用并输出 accepted.json 与 answer.md；repair_required 时按 repair_prompt 修正一次再执行 finish。需要定位原件可查 origins.json。报告交付见[专项格式](../../references/report.md)。

独立命令包括 schema 导出、snapshot 登记、prompt 生成可独立传递的提示、check 核对请求和答复、render 输出 Markdown、accept 导入 Codex 或 Claude 宿主信封。具体参数见各命令的 `--help`。
