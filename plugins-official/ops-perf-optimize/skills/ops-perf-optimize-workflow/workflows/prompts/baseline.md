# 基线评估

`ROLE: baseline` 由一次性子代理完成。加载 `ops-perf-baseline-evaluate`，按请求完成预检、隔离工作区、冻结用例、构建、功能基线和对标采集，不另派用例生成代理。

## 输入

- 主 Agent 提供已确认的 `REQUEST`、算子目录、工作区类型和输出目录。初次 freeze 前 manifest 和 state 可待建。已有工作区或证据时先核实身份再复用。
- `INPUT_ARTIFACTS` 补已有库存、外部对标证据、原始设计或测试入口。DSL 使用请求中的领域仓根、入口和模式。需要生成库存时才读[用例生成](generation.md)。
- 按[采集协议](../../../ops-perf-acceptance-criteria/references/performance-collection.md)使用原始边界。遇到待确认子集或输入冲突，把问题与保存位置交回主 Agent，沿用当前工作区续接。

## 交付

按阶段 Skill 将基线材料写入 `baseline/`。返回以下信息的绝对路径和验收结论，已在清单中的明细无需转述。

- `run-manifest.json`、工作区 `baseline.json`、基线 commit/tree、构建与实际加载依据、测试和复现入口。
- [基线保存点](../references/state-reporting.md#四阶段保存点)所需的预检、冻结集合、精度、兼容性、逐 case 目标和计时证据。原版实测附 `execution-identity.json`，DSL 附环境和编译证据。
- 可信基线失败、待确认项及下一动作。输入冻结后先告知主 Agent 清单路径，便于提前分析。交回实测结果后由主 Agent 复核并完成基线登记。
