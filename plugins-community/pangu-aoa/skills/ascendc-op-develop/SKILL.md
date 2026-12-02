---
name: ascendc-op-develop
description: 在指定 Ascend/CANN 环境中开发、验证、调试和优化原生 AscendC 算子，包括 Cube–Vector 融合。交付最好正确实现及可追溯的测量结果。
---

# AscendC 算子开发 · 核心框架

本技能提供执行技能的核心脚本与工作流入口。知识正文、契约探针、机制示例、策略卡、成本模型数据和详细 references 不随本技能分发；缺失内容不影响下列核心脚本的独立使用。

## 共同约束

- 按任务授权范围独立完成算子；包装只做允许的分配、元数据与 stream 查询及自定义 AscendC 发射。禁止用 Torch、ATen、ACLNN 或 CPU 代算。
- 产物留在任务目录，冻结的 `task/`、`skill/`、`tools/`、`starter/` 只读使用；保留最好已验证版本，失败单独记录。
- 严格区分文档契约、仓库参考代码、已安装接口和实际执行证据。
- 所有性能结论必须绑定实际源码、加载库、输入身份和同条件配对测量。

## 选择当前阶段

| 当前阶段 / 诉求 | 工作内容 |
| --- | --- |
| 新建/适配算子、Cube–Vector 混合核开发、建立正确基线 | 读取任务契约与输入，选择合法域；先做 CPU 对照，再做设备正确性 |
| 构建/加载失败、精度错误、挂起或间歇故障 | 用 `audit_binary.py`、`check_sync_plan.py`、`compare_checkpoints.py` 缩小范围 |
| 目标分差规划、瓶颈诊断、结构取舍与配对计时优化 | 用 `analyze_pmu.py`、`analyze-pipeline.mjs` 定位主瓶颈 |
| 验收、结果绑定、短测扩大与交付反馈 | 用 `verify-result-binding.mjs` 固化证据 |

按下一处未决问题切换阶段；没有真机或授权时只做静态分析并明确说明。

## 核心脚本

| 脚本 | 用途 |
| --- | --- |
| `scripts/analyze_pmu.py` | 解析 msOpProf / npu-compute / op_summary，输出 Top-Down 瓶颈与 SOL 证据 |
| `scripts/analyze_pmu_markdown.py` | 渲染 PMU 分析与改前/改后 Markdown 报告 |
| `scripts/analyze-pipeline.mjs` / `scripts/pipeline-trace.mjs` | 分析流水 trace 与并发/时长覆盖 |
| `scripts/check_sync_plan.py` | 检查 AIC–AIV 同步计划、事件配对与代际匹配 |
| `scripts/compare_checkpoints.py` | 比较两份结构化 checkpoint trace 的首个差异 |
| `scripts/device_check.py` | 在授权设备上执行最小正确性冒烟 |
| `scripts/inputs.py` | 设备冒烟使用的公共合成输入与 NumPy 参考 |
| `scripts/audit_binary.py` | 审计构建产物、动态库与符号/路径信息 |
| `scripts/tiling_resources.py` | 估算 tiling 资源占用与合法性 |
| `scripts/verify-result-binding.mjs` | 核对结果、源码、库与输入身份绑定 |
| `scripts/query.mjs` / `scripts/knowledge.mjs` | 知识检索入口；内容包补入前返回空结果 |

## 按需检索

- 安装知识内容包后，用 `node skill/scripts/query.mjs "<API 或症状>"` 检索知识正文与策略卡。
- 需要外部源码核对时，优先使用任务提供的 SDK 头文件、算子仓与最小探针，不要把推断当成已安装接口。
- 没有知识包时，直接阅读当前任务契约、源码与实测量；不要虚构知识条目或证据。

## 日志与上下文

- 先裁剪日志到失败阶段、最小复现和关键计数，再决定是否扩大采集。
- 保留原始日志路径；短现场只带结论、反例、下一动作和引用。
- 不把历史任务源码、私有输入、诊断原始日志或已知根因写进公共知识。
