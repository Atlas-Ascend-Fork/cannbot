# 性能判定

按[采集协议](performance-collection.md)对齐原版和候选的 `case_id,total_us`。每例加速比为原版耗时除以候选耗时，性能全集的全部实测比值等权取几何平均。波动也保留原值。功能全集和性能全集都受逐例保护。

## 验收要求

`create-request --performance-standard` 和 `decision --decision "用户调整" --performance-standard` 接收 JSON。用 `inspect.performance_standard` 查看生效值。仅评价规则改变时复用原始测量，采样条件改变时只补不兼容的部分。

- `{"mode":"strict"}` 默认逐例不允许真实退化。
- `{"mode":"tolerant","tolerance":"preset"}` 按基线耗时分档，低于 15 µs、15 至不足 50 µs、50 µs 起分别最多增加 20%、10%、5%，含上限。
- `{"mode":"tolerant","tolerance":"custom","max_regression_percent":5,"case_limits":{"decode":0}}` 按稳定 ID 覆盖全局百分比。只有分组例外时其余用例仍严格。复杂条件用 `requirements` 保留原文，由 Agent 按原意计算，附依据。未设置数值上限的部分按原文验收。
- 可分别设置 `samples_per_variant`、`statistic`（median/mean/min）、`aggregation`（geometric_mean/arithmetic_mean/minimum）、`measurement`（auto/kernel_timing/invocation_timing）、`warmup` 和 `cache`（auto/clear_l2/preserve）。泛化沿用 ratio 目标。

## 低成本复核

按需复核存疑用例的已有样本、执行路径和设备状态，判断波动对收益和达标结论的影响。

```bash
python3 "$WORKFLOW_SCRIPTS/summarize_performance_effects.py" \
  --manifest "$RUN_MANIFEST" --baseline baseline.csv --candidate candidate.csv \
  --out-csv details.csv --out-json summary.json
```

超限默认待确认。需要复核时追加 `--review review.json`，只写相关项。例如：

```json
{"cases":{"a":{"status":"noise","reason":"同版对照也出现偏移，交替复测方向反转，见 samples.csv"}}}
```

逐例可填 `noise`、`confirmed`（真实变化）、`pending`。整体偏移用 `overall`，自定义原文用 `custom`，均填写 `status`（pass/fail/pending）和 `reason`。结论仅适用于本次对照。

`confirmation_required` 保留候选待复核，`fail` 表示违反要求。两者都可继续探索。只有 `pass` 且有可信净收益才能替换最佳版本。用户目标是否达成另按目标判断。交付引用集成后实测及相同复核材料。
