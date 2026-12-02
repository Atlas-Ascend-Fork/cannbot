# 严格精度比较器

原 runner 将这里列出的实际输入、完整输出和 CPU golden 留在本次运行目录。性能计时复用已有精度结果。比较器只需 NumPy。

基线阶段将两份全集的设备用例登记在 `baseline/strict-baseline.json`，随 `phase.baseline` 提交。每项对应冻结库存中的一个 SoC、集合和 case ID。文件路径相对于 JSON 或为绝对路径。原运行日志可由多个 case 共用。

```json
{
  "implementation": "<实际构建加载的完整 git commit>",
  "cases": [{
    "soc": "<target_soc>",
    "inventory": "functional",
    "case_id": "<冻结 ID>",
    "runtime": "baseline-run.log",
    "inputs": ["points.npy", "polygons.npy"],
    "outputs": [{"dtype": "float32", "actual": "npu-output.npy", "golden": "cpu-reference.npy"}]
  }]
}
```

`inventory` 取 `functional` 或 `performance`，泛化性能全集归入 `performance`。同一实际输入在两个库存出现时可引用同一份数组。输入、输出均按接口顺序排列。输出保留完整 shape 和声明 dtype，CPU golden 保留参考计算的精度。FP16、BF16、FP32 走三方比较，其他输出沿用原判据；预期报错及纯 host 行沿用原语义验收。

已有 runner 导出数组时直接引用本次执行的原件。TTK Kernel 通路可在精度运行使用 `--dump out,golden --dump-format npy`，归档本次的 `output_bin_*.npy`、输入快照和能定位实际加载包的执行日志。平铺 dump 按用例声明的逻辑 shape 还原。自有 Python runner 可在原比较器调用处用 `numpy.save` 保存真实输出与 CPU 参考；BF16 可无损拓宽为 FP32 并登记原输出 dtype。重复采集使用各执行身份自己的目录。

候选的 `strict-candidate.json` 使用相同结构，填写该版本的 commit、运行日志和实际输出；golden 始终取自基线记录。比较器使用 manifest 中冻结的等级与上限。用下列命令查看实际比值和逐输出结论（退出码 0 通过、1 超限、2 证据缺失或无效）。

```bash
python3 "$WORKFLOW_SCRIPTS/strict_precision_gate.py" --manifest "$RUN_MANIFEST" \
  --candidate "$CANDIDATE_DIR/strict-candidate.json" --scope round
```

通过的候选在 `roundN.impl.<scheme>` 登记其 capture 为 `--artifact`。最终版本在 `final.performance` 登记全集 capture（`--scope final`），实际集成产物在 `integration.performance.<soc>` 登记对应 capture（可用 `--soc` 查看单个目标）。失败的候选沿用原有诊断与淘汰路径。
