# 方案与实施方案约定（contract）

## 1. 每次一个方案

- 只产出一个 `scheme_id`；
- 优先解决主要瓶颈；
- 需要多个独立改动时，能拆就拆成多次提交；不能拆时说明它们是同一架构特性/同一关键路径的耦合改动。

## 2. 方案内容

- 目标瓶颈和证据；
- 涉及用例/实际分支；
- 预期收益（`camodel_span_cycles` 或 `span_reduction_pct`）；
- `required_features`（可自动检查）；
- 可以被后续数据验证或推翻的预测；
- 风险/未知/需要进一步验证的点；
- source-isolation scope。

## 3. `implementation-contract-<scheme_id>.json`

```json
{
  "schema_version": 3,
  "scheme_id": "stable-id",
  "implementation_mode": "exact",
  "substitution_policy": "forbidden",
  "target_socs": ["Kirin9030"],
  "safety": {
    "public_contract": "unchanged",
    "non_target_socs": "unchanged"
  },
  "required_features": [
    {"id": "feature-id", "description": "mechanically verifiable"}
  ],
  "expected_effect": {
    "metric": "camodel_span_cycles",
    "comparison": "le",
    "value": 120000,
    "unit": "cycles",
    "cases": ["..."]
  },
  "expectations": {"vf": false, "casttrait": false},
  "case_ids": ["..."]
}
```

`expected_effect` 支持两种主 metric：

- `camodel_span_cycles`：`comparison=le`，`unit=cycles`；
- `span_reduction_pct`：`comparison=ge`，`unit=%`。

每个方案只声明一种主要 metric，另一种可以作为辅助记录。它只是预测，不作为备选方案的最低收益要求。

## 4. source-isolation scope

```bash
python3 $STAGE_SCRIPTS/validate_source_isolation.py snapshot \
  --baseline <current-baseline> \
  --out <snapshot.json>
```

snapshot 输出是 `文件 → SHA` 映射；包进 scope：

```json
{
  "schema_version": 1,
  "target_socs": ["Kirin9030"],
  "baseline_files": { "文件": "SHA" },
  "editable_ranges": {
    "file.cpp": [{"start": 10, "end": 20, "kind": "routing", "reason": "..."}]
  },
  "new_files": {}
}
```

- `baseline_files` 必须等于完整 snapshot；
- `editable_ranges` 是 1-based 闭区间；
- 公共文件只允许 `kind=routing`；
- `new_files` 精确列出新增文件；
- 不做多 SoC 矩阵。

## 5. 没有可直接执行的方案

写清：

- 已排查的方向；
- 每个方向的证据与结论（不可行/未知/需要进一步验证）；
- 为什么没有可确认的 contract；
- 后续范围有限的诊断动作（补充哪个用例的 trace、查看哪个 PC/pipe、做什么隔离验证）。

不得：

- 在没有方案的情况下直接声称已经收敛；
- 把 `unknown` 写成不可行；
- 为了凑一轮而提出没有证据的方案。
