---
name: kernel-swimlane
description: 当需要展开算子执行计划、校验跨核交接与缓冲复用、查询核内事件或绘制交互式泳道图时使用。读取同一份计划，输出带单位和对象 ID 的时序事实、诊断或离线 HTML。
metadata:
  version: "1.0.0"
---

# 算子执行计划与泳道图

确定用户要查看的模板、修订和范围。使用 Python 3.9+ 标准库。以下命令中的 `SW` 指向本技能的 `scripts/swimlane.py`，输入和输出路径由调用方指定。

## 分析执行计划

设计时先提出要核实的判断，例如跨核交接是否阻塞下一个块的计算。按需展开规则、校验和查询。用结果定位参与核、事件和约束，回答这个判断。无需先生成页面。已有固定时间的计划无需重新排程。无需在上下文中加载整份 JSON、HTML 或 Trace。

```sh
python3 -B "$SW" query plan.json summary
python3 -B "$SW" validate plan.json --out validation.json
```

- 查询返回当前计划的时钟及覆盖范围。按 ID、物理核或时间窗缩小范围，更多用法见[查询](references/queries.md)。
- 校验以 `status` 为准。`invalid` 表示冲突，定位诊断中的对象和见证。`conditional` 表示证据不全，保留缺项。`valid` 仅覆盖已检查的调度约束。valid 与 conditional 均退出 0，非法输入返回 2。

查看摘要中的 `timing_evidence`，核对服务时长的来源、覆盖范围和原始单位。按最早受影响的依赖追查意外等待、空档与争用。没有建模的服务不能按零开销参与比较。局部窗口只支持窗口内的判断，不能外推未覆盖的并行度或稳态吞吐。

## 展示与交付

用户要求看图或方案确定后，用已核对的同一份计划生成交互图。

```sh
python3 -B "$SW" render plan.json --out docs
```

渲染生成 `docs/DESIGN.html` 及 `docs/assets/<模板ID>/`。可双击 HTML。完整归档保留附件，单个模板可用附件中的 `plan.json` 重建。多模板应一次交付。

打开页面先查看全局，单击运算、任务或事件高亮关联对象，再次单击或点空白取消。Esc 或「恢复全局」复位视口。可从总体 DAG 选择运算或张量，沿核间调度定位参与核，切换到单核流水并按需查看 Tiling。与设计者沟通可用图中编号，查询和跨修订追踪使用模板、修订及原始 Operation ID。可将当前视图单独导出，或将三图合并为一份离线静态 SVG。

## 构建计划

按[计划格式](references/plan.md)提供计算 DAG、物理任务、事件和约束。参考[双核发布与消费](assets/examples/synchronization.json)。同一物理核上的不同运算按完整任务互斥安排，预取留在核内流水。固定时刻严格保留。仅有顺序依据时使用逻辑刻度。

一项运算可以在不同 tile 中有多个任务实例。按独占边界分别建任务，复用运算 ID。不可拆的融合任务显式填 `fused: true` 和关联的 `ops`。按周期计价时直接用 `estimated_cycles` 和 MHz。绘图前逐模板查 `query ... summary` 中的 `view_coverage`，核对未映射运算、已建模核与采样范围。校验退出 0 仍可能没有可显示的核间区间。

需要从显式成本、依赖和资源次序计算时刻时，阅读[排程规则](references/scheduling.md)，参考[流水示例](assets/examples/pipeline.json)。

```sh
python3 -B "$SW" resolve rules.json --out plan.json
python3 -B "$SW" validate plan.json
```

修改规则后重新生成计划和诊断。用模板、修订和事件 ID 关联证据，保留可编辑的输入。可选的阶段配色与设计注释见[计划格式](references/plan.md)。

## 返回结果

报告原始单位、时间范围、关联事件和未覆盖部分。逻辑刻度只表示顺序。无服务区间、显式等待和信号到达时间分别呈现。计划中的设计注释注明来源，瓶颈、改选和收益判断交给调用方。
