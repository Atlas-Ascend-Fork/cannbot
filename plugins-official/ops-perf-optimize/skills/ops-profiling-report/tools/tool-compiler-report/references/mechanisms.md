# 查询编译器知识

沿用本轮 `KB_ROOT`；独立使用时以已安装的 knowledge-query 执行 `discover --json` 取得 root。按需读取下列知识仓入口：

| 问题 | 入口 |
|---|---|
| 报告版本、exposure、能力表 | `knowledge/tools/concepts/hiipu_agent_report/index.md` |
| case 到设备路径、VF 源码映射、确认改动进入机器码 | `knowledge/ops/ascendc/guides/diagnostics/compiler_codegen/index.md` |
| Scalar、SIMD、SIMT 方法与历史案例 | `knowledge/contrib/ascendc/optimizations/compiler_feedback/index.md` |

常见字段直接查上表 hiipu_agent_report 目录的 `spill_count.md`、`register_pressure.md`；VF 到源码的位置查 `diagnostics/compiler_codegen/` 下的 `vf_source_mapping.md`，证据等级与假设见同目录的 `compiler_evidence_levels.md`、`compiler_feedback_hypotheses.md`。仅在解释需要时读取相应条目或章节。其他问题按准确字段名和本次平台查询，例如：

```bash
# 未定位的草稿卡（本批多数属于此类）
python3 "$QUERY" --knowledge-root "$KB_ROOT" search --domain tools \
  --status draft --include-unlocated --query "$EXPOSURE"

# 已确认平台时；--include-unlocated 与 --platform 互斥，不能同时传
python3 "$QUERY" --knowledge-root "$KB_ROOT" search --domain tools \
  --platform 950 --status draft --query "$EXPOSURE"
```

`--platform` 用知识仓注册的平台 ID（`950`、`a2`、`a3`、`310p`、`310b`、`910`），不是 SoC 名；写 `Ascend950PR` 这类名字会报 `unknown platforms`。常见对应：950 系列（含 Atlas A5）→ `950`，Atlas A2 → `a2`，Atlas A3 → `a3`，310P → `310p`，早期 910 → `910`；其余以知识仓 `governance/schemas/registries.yaml` 的 `platforms` 描述为准。这批卡片当前是 `draft` 且多数未定位平台：未定位草稿必须带 `--status draft --include-unlocated` 且不能同时带 `--platform`；已定位的卡按平台过滤即可（本批多数未定位，按平台过滤可能返回空）。

仍查不到时不要放宽到全库：保持已确定的技术与 Profile 边界，只换一个角度（准确字段名、错误信号或算子名）再查一次。案例按算子名或机制词查 `--domain contrib --technology ascendc`。用返回的 local_path 核对卡片版本与适用范围。

知识根里读不到上述目录时（例如知识仓还没合入这批卡片），不要猜路径：按 `knowledge_gap` 记录缺失的入口和已尝试的路径，继续用工具仓的 [TOOL.md](../TOOL.md) 与 [领域分析](analysis.md) 说明字段语义，并把结论的边界写进专项报告。缺失入口同样记入 `retrieval-summary.json`。注意工具仓只覆盖部分 `args` 字段；`optimization`、`legalization` 等行族的取值语义只能从知识卡得到，缺失时按缺口处理，不要按字段名猜含义。

阶段产物 `compiler/knowledge/retrieval-summary.json` 记录知识根和提交或索引指纹、设备及编译器、已查入口、过滤条件与结果。后续阶段复用并补缺。缺适用定义记 `knowledge_gap`，知识根、索引或命令异常记 `kb_unavailable`，继续用本轮原件回答能证实的部分。
