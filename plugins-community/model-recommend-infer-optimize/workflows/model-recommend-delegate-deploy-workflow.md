# pytorch 模型 GE 部署工作流（pt2 → epair → NPU 推理）

本工作流由 `model-recommend-infer-optimize` plugin 的 primary agent 在收到「pytorch 模型部署到昇腾 NPU（torch_delegate / pt2 转 epair / GE 部署）」请求时 Read，并严格按其推进。它覆盖 `model.pt2` 规范化、torch_delegate 转换、C++ 脚手架推理验证与 GE 性能调优四段，产出**可复现精度、可回退的 epair 部署基线**。

## 与主工作流的边界（先读这段再动手）

| 项 | 本工作流 | 主工作流（`model-recommend-infer-workflow.md`） |
| --- | --- | --- |
| 输入格式 | **pytorch**（模型以 `model.pt2` 为转换入口） | onnx（经 `GE_SESSION_DEMO` 执行） |
| 执行框架 | `framework/delegate_deploy_demo/`（templates + tools） | `framework/GE_SESSION_DEMO/` |
| 职责 | 转换部署 + 部署基线建立 + 部署侧调优 | 基线之上的整网持续优化循环 |
| 产物 | `model.epair`、GE 推理输出、对拍记录、部署侧 profiling | 动作表、loop_state、回归报告 |

**交接条款**：

- 模型**尚无 GE 可执行产物**（没有已验收 epair）的 pytorch 部署诉求 → 归本工作流，从阶段 0 起执行。
- 本工作流产出**已验收的 epair + 同口径部署基线**后，后续「在基线上持续压性能」诉求 → 交接主工作流（从条目 5 起进循环），本工作流不重复承接。
- 图手术类改写（pt2 层）无论发生在哪段流程，都必须回流本工作流的门禁重验（见 [`references/delegate-deploy-rules.md`](references/delegate-deploy-rules.md)）。
- 全局硬性约束（AGENTS.md「全局硬性约束」节）在本工作流全程有效：禁止主动修改原始模型图（pt2 图手术属**等价改写**，须逐位对拍佐证且经用户确认后方可作为部署产物）；禁止修改 `framework/delegate_deploy_demo/` 框架本体。

## 路径约定与承接 skill

- 工具脚本：`framework/delegate_deploy_demo/tools/`（安装后与工程根 `delegate_deploy_demo/` 副本一致），下文以 `tools/<x>.py` 省略前缀。
- 承接 skill（源仓 cannbot-skills `community/model/`，安装后 `skills/<skill-name>/SKILL.md`）：
  - `model-recommend-delegate-convert`：阶段 0-2 与阶段 3 的判定标准、转换适配方法论（converter 补写 / 守卫链 / 动态 shape），细节见其 `references/PT2_CONVERT_ADAPTATION.md`。
  - `model-recommend-delegate-graph-surgery`：阶段 2 图手术与阶段 4 调优方法论（pattern 库 / 芯片×dtype 矩阵 / 收益排序），细节见其 `references/PERF_TUNING_PLAYBOOK.md` 与 `examples/` 四个结构模式脚本。
- 运行期知识（故障速查、环境变量、选项表）在上述 skill 内，本文档只写编排与门禁。

## 流程总览

```text
0. 启动核对（输入清单 + 环境自检 + 按来意分流）
1. 环境部署（CANN / torch_delegate / torch_npu / 环境变量）
2. pt2 → epair（规范化 → 预检 →（可选图手术）→ 转换 → 裁剪）
3. run.sh 推理验证（kInputSpecs 适配 → 构建 → 运行 → GE↔eager 对拍）
4. 性能调优（profiling → 图手术/dtype/autofuse → 门禁 → 产出部署基线）
```

每段完成后必须过该段「验证点」再进入下一段，避免把问题拖到下游变成难懂的报错。

## 阶段条目

### 0. 启动核对

- **目标**：输入齐备、环境可用、入口选定。
- **输入**：用户诉求 + 模型交付包。
- **步骤**：核对输入清单（`model.pt2` 必须；`inputs.npz` + `input_name_mapping.json` 建议提供，data-dependent 动态 shape 模型为硬性必需）→ 环境自检三条命令（CANN / `torch-delegate-config --cmake-prefix` / `acl.get_soc_name()`）→ 失败项转阶段 1 自动修复 → 按来意分流（全新部署走 0→4；转换报错直接进阶段 2 对应小节；性能问题进阶段 4；加载/运行失败进阶段 3）。
- **输出**：核对结论与入口选择。
- **承接 skill**：`model-recommend-delegate-convert`（输入契约与提示话术）。

### 1. 环境部署

- **目标**：CANN ≥ 9.2.0 + torch_delegate（gitcode 源码构建 whl）+ torch/torch_npu 版本配对，环境变量就绪。
- **验证点**：`ASCEND_HOME_PATH` 非空、`bisheng/ccec` 可寻、`libtorch_delegate_backend.so` 存在、`import torch_delegate` 通过；已知坑（torch_npu post9 不兼容、PYTHONPATH 覆盖 CANN 路径等）按 skill 环境节处置。
- **承接 skill**：`model-recommend-delegate-convert`。

### 2. pt2 → epair

- **目标**：产出可执行 `model.epair`（fallback/CPU 节点数为 0，全图 NPU）。
- **步骤**：`normalize_pt2.py` 规范化（必做）→ `diagnose_missing_converter.py` 预检 →（报错时按 PT2_CONVERT_ADAPTATION 补 converter / 处理守卫链）→（可选）图手术优化，每步过 pt2 层逐位对拍 → `convert_pt2_to_epair.py` 转换 → `patch_epair_trim.py` 裁剪。
- **验证点**：epair 归档结构完整（ep_json / model.json / weights）；图手术项过双层对拍（见 gate-rules）。
- **承接 skill**：`model-recommend-delegate-convert`（转换与适配）；`model-recommend-delegate-graph-surgery`（图手术，须确认已有可运行 epair 或与转换交叉推进）。

### 3. run.sh 推理验证

- **目标**：GE 推理跑通，输出与 pt2 eager 对拍 PASS，同配置重复运行逐位一致。
- **步骤**：`tools/extract_specs.py` 生成 `kInputSpecs` 适配（新 dtype 扩模板函数）→ `tools/export_inputs_bin.py` 导出真实输入包 → `run.sh` 构建 + 运行（`--device` / `--input_dir` / `--profiling` / `--autofuse` / `--dump_graph`）→ `tools/compare_ge_eager.py` 对拍。
- **验证点**：输出个数/shape/dtype 与契约一致；重复运行逐位一致；GE↔eager 对拍 PASS。
- **承接 skill**：`model-recommend-delegate-convert`。

### 4. 性能调优

- **目标**：在精度红线内收敛性能，产出**部署基线**（已验收 epair + 同口径测量记录）。
- **步骤**：测量口径确立（墙钟 + `--profiling` + `tools/agg_prof.py` 聚合）→ 按 skill 调优 checklist 排序选动作（一轮一动作，全图端到端口径复测）→ 图手术 / dtype / autofuse / 编译选项逐项过门禁 → 达标或收益枯竭即收口。
- **验证点**：每项改动过双层对拍门禁；autofuse 开启后必须重跑对拍（非逐位，按 gate-rules 指纹判定）；同窗口背靠背 A/B。
- **承接 skill**：`model-recommend-delegate-graph-surgery`（方法论与 pattern 库）。
- **出口**：向用户确认部署基线，交主工作流（条目 5 起进持续优化循环）或按用户指定继续。

## 全局纪律

- **双门禁沿用主工作流框架**：精度门禁按本目录 [`references/delegate-deploy-rules.md`](references/delegate-deploy-rules.md) 的双层对拍执行；性能门禁同口径、双口径、噪声带判定与主工作流 `references/rules.md` §A3 一致。
- **一轮一动作**、**低精度选项默认关闭（启用须用户确认 + 误差记录）**、**所有改动可开关可回退**——含义与主工作流全局约束一致。
- **测量纪律**：共享机竞争会整体拉高墙钟，对照实验同窗口背靠背跑；msprof 结果目录所在卷须有余量。
- primary 只编排不替工：采集派 runner、分析派 analyzer、实施派 implementer、验收派 reviewer，交互在派发前问清。
