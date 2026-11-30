# 用例确认与固定

本文件对应脚本 `freeze_kirin_cases.py`；freeze 在这里指确认并固定。

## 1. 性能用例

从 `scripts/cases.yaml` 选 **5–9 个**代表性用例：

- 覆盖算子实际分支和代表性 shape（如大/小 shape、宽/高比例、边界 shape；具体维度按算子类型确定）；
- 如果算子是 resize，可覆盖上/下采样和宽/高图；
- 覆盖尾块/非向量长度/最大 shape 等边界；
- 不要直接套用其他算子或历史用例的分支名称（resize 的 path2/path3 只是举例）；按当前算子真实分支命名。

选择方式：

```bash
python3 $STAGE_SCRIPTS/freeze_kirin_cases.py \
  --cases <cases.yaml> \
  --case-ids 2,5,3,9,16,17,18 \
  --out-dir <baseline>/cases \
  --manifest-out <output>/kirin-manifest.json \
  --request <kirin-request.json> \
  --project <operator> \
  --soc Kirin9030
```

不提供 `--case-ids` 时，脚本会选择 simulator L0/L1 的前 N 条，少于 5 条时给出警告；正式运行时建议显式指定用例 ID。

## 2. 功能用例

- `functional-full.yaml`：完整功能全集，默认复用 `cases.yaml` 全部；
- `functional-acceptance.yaml`：最多 40 条 L0；不足则全选；
- 保留原用例 ID、输入、golden、阈值；不删不换。

## 3. `kirin-manifest.json`

至少包含：

- `request` 路径/SHA；
- `configuration.target_socs=[SOC]`、`backend=ascendc`、`performance_policy=camodel_span_v1`、`aggregate_metric`、`tolerance_pct`、`writeback_mode`；
- `inputs.code.path`、`inputs.cases`、`inputs.functional`；
- `collections.performance_full/tuning`、`functional_full`、`functional_acceptance` 的路径/SHA/count。

## 4. 确认并固定后

- 不因备选方案结果好坏增删或替换用例；
- 不改变 seed、输入、golden、阈值；
- 需要修改用例 → 新建 request 或运行记录；
- 不允许用 total tick 作为用例选择依据。

## 5. 覆盖检查

在 `性能基线.md` 记录：

| 类别 | 用例 ID | shape/attrs | 分支 | 选择依据 |
|---|---|---|---|---|

至少覆盖：

- 主分支；
- 至少一个边界/尾块；
- 至少一个最大 shape 或 1080p 级；
- 至少一个上/下采样或对应算子特征。
