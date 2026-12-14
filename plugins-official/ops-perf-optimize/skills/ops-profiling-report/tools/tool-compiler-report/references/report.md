# 交付与来源

新写的专项使用 `schema_version: 3`。以一个函数级观察为例，下列路径、行号、符号、字段值和哈希需换成本次原件。

```json
{
  "schema_version": 3,
  "provider": "compiler-report",
  "status": "diagnostic_valid",
  "identity": {},
  "coverage": {},
  "evidence": [{"path": "/run/vec.jsonl", "sha256": "<原件 SHA256>"}],
  "citations": {
    "spill": {"kind": "report_row", "path": "/run/vec.jsonl", "line": 42,
              "function": "kernel_mix_aiv", "exposure": "spillcount", "loc": null,
              "args": [{"key": "spills", "value": "scalar:loads=4,stores=2"}]}
  },
  "observations": [{"statement": "kernel_mix_aiv 有 4 条静态 spill load 和 2 条 store。",
                    "citations": ["spill"]}],
  "recommendations": [{
    "case_ids": [], "route": "compiled_only", "location": "kernel_mix_aiv（函数级）",
    "citations": ["spill"], "action": "对目标用例采样标量 PC 并对齐本次设备对象。",
    "gap": "编译记录缺少源码行和运行时执行次数。",
    "verify": "检查热点 PC 是否落在该函数的 spill 指令，再决定是否缩短局部值的生存期。"
  }],
  "limitations": []
}
```

每个引用的绝对路径和 SHA256 均登记在 `evidence`。观察、建议用引用 ID 关联原件：

- `report_row` 引用 JSONL 文件、行号、完整函数、exposure 和按原顺序选取的 args。长字段需读回完整原值。
- `source/device_sample/text` 用从 1 起算的行号与原文片段，或 JSON Pointer 和原值。
- `device_command` 逐目标引用 verbose 日志行或编译数据库条目，填写实际 `driver` 与 `report_path`。

`identity/coverage` 写明构建、模板与 case。建议给出证据支持的最细位置、动作和验证方法。静态记录用 `compiled_only`，源码条件推导可达用 `source_reachable` 并在 `route_citation` 和 `citations` 引用条件原件。设备入口、采样 PC 或已登记的故障审计按[执行证据契约](execution-evidence.md)填写。材料缺失时保留已有观察，用 `incomplete` 和 `limitations` 标记范围；无行动依据可交空建议。

专项 JSON 为交接原件。渲染同名 Markdown 后交母技能汇总，跨工具判断用母技能的 `--analysis`。校验覆盖原件、引用和 Markdown 的一致性，性能结论另需实测。

```bash
python3 "$TOOL_DIR/scripts/diagnostic.py" --context "$TASK_CONTEXT" --report compiler-diagnostic.json --out compiler-diagnostic.md
python3 "$TOOL_DIR/../../scripts/profile_report.py" --context "$TASK_CONTEXT" --report compiler-diagnostic.json --out consolidated
```

四组工具源自 [compiler-agent thin-agent 7058eb0](https://gitcode.com/bluseatar/compiler-agent/tree/7058eb0487b801d49ba17407ab02c2b62cddaea8/)，本地适配同一阶段 Agent、证据引用和打包布局。
