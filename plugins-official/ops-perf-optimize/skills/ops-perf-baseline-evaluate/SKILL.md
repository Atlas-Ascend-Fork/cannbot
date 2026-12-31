---
name: ops-perf-baseline-evaluate
description: ops-perf-optimize 的一次性基线任务。在隔离工作区核对环境、基线提交和加载版本，冻结用例，建立功能与性能基线。
---

# 基线评估

按任务中的 `REQUEST`、`CODE_DIR`、`OUTPUT_DIR` 和 `WORKFLOW_ROOT` 执行。脚本目录 `WORKFLOW_SCRIPTS` 为工作流根下的 `scripts/`。目标设备、用例和策略先从请求读取，freeze 后以清单为准。一次完成基线并返回工作区、复现入口、证据路径、身份和未决项，主 Agent 负责状态登记。缺少输入或权限时说明具体缺口。

## 语言路由

从已确认的 request（freeze 前）或 manifest.configuration 读取 `backend`，缺省为 `ascendc`。先加载本阶段 Skill 和 `ops-perf-acceptance-criteria` 的共享验证契约，其余技能按本阶段任务调用，使用前完整读取。

- `ascendc`：执行下文的 AscendC 步骤，保留原有 TTK、工程工具及排障要求。
- `cannbot_dsl`：执行下文的 DSL 步骤；共享验证与领域边界见 `ops-perf-acceptance-criteria` 的 [cannbot-dsl.md](../ops-perf-acceptance-criteria/references/cannbot-dsl.md)，功能验证使用原 pytest/checker/golden。原工程包含 Native/AOT、C++ 扩展或注册入口时保留相应工程检查；生成 AscendC 中间代码本身不要求改造为 C++ 注册工程。

两条路径均执行冻结输入、源码隔离、精度、性能与阶段交接门禁；DSL 按其共享验证契约补齐编译及实际加载证据。语言选择只决定具体工具和执行步骤，不授予跳过验收的权限。客户端若自动预加载声明技能，仍按上述适用范围执行。

在工作区清单的 `source_compatibility` 或 `source-compatibility.md` 按目标记录工程声明的编译架构、实测设备型号及其 NpuArch，并引用依据。优先复用设备探测结果；需要确认型号映射时，核对 `npu-arch` 产品映射表或目标 SDK 的 `platform_config`；已启用本地知识库时也可查平台卡。

## 工作区

预检后依照 工作区协议（`$WORKFLOW_ROOT/workflows/references/harness-git.md`） 运行一次 `git_workspace.py prepare`，再按 [输入冻结](references/input-freezing.md) 接入集合。冻结后先将清单路径交给主 Agent，便于并行分析。在返回的隔离工作区执行构建和测试。

## AscendC 执行与交付

1. 读取 [baseline-evaluation.md](references/baseline-evaluation.md) 完成环境报告与逐 case 目标；按 [harness.md](references/harness.md) 在基线工作区就绪构建入口与 runner，构建原实现。
2. 原实现实测时，正式功能或性能采集之前先建立并验证 `execution-identity.json`，证明冻结源码、构建产物和实际加载产物属于同一实现。
3. 加载 TTK 标准 skill（`ttk-how-run-test`，排障用 `ttk-how-diagnose`）在基线工作区执行完整功能验收子集，按 `ops-perf-acceptance-criteria` 精度规则分类 strict/conditional；已知原始失败依工作流规则分类，不直接终止。兼容性记录覆盖工程支持 SoC、公开契约面、共享文件、模板分支与使用者。
4. 仅需要生成库存时读取 [case-generation.md](references/case-generation.md)，使用 `ascendc-st-design` 和 `ops-precision-standard`；generalization 另外读取 [generalization-inputs.md](references/generalization-inputs.md)。
5. 竞品/其他算力卡性能由用户提供文件接入（见 [baseline-evaluation.md](references/baseline-evaluation.md)）；理论上限使用 `ops-theoretical-performance-estimation`（当前仅 Ascend950 纯 Vector）；原实现/小算子实测先加载 `ops-perf-acceptance-criteria` 的性能采集路由。
6. 原实现实测另交 `execution-identity.json`，其余按下文共同要求交付。

## DSL 执行与交付

预检使用 `preflight_dependencies.py`，记录 DSL 包、Python、CANN 环境到 `dsl-environment.json`。

1. 在工作区中建立编译/加载证据（`dsl-compile-evidence.json`，collection=functional_acceptance），并用原 pytest/checker/golden 执行完整功能验收子集（原实现身份），strict/conditional 分类，保留测试与实际执行的对应关系。
2. 原实现实测时先建立并验证 execution identity（source→build→loaded 同源链），再用同一套用例按共享采集协议采基线；`build_performance_targets.py` 生成精确 case×SoC 目标，用户给定目标/竞品不被自基线替换，理论模型缺失时标缺口，不将 Cube/Mix 塞进纯 Vector 模型。DSL 功能用例就是性能用例：一套冻结集合同时服务功能判定与性能采集，不另造独立功能验证集；原测试优先使用 existing 库存，确有缺口才补必要边界。
3. 另交 `dsl-environment.json`。预检快照和冻结副本的内容摘要须一致。细则见 [DSL 基线评估](references/dsl-baseline.md)。

## 共同交付

在 `$OUTPUT_DIR/baseline/` 交付 `preflight-report.json`、冻结集合、`performance-targets.json`、`workspace-manifest.json`、兼容性和[功能验收证据](../ops-perf-acceptance-criteria/references/precision-policy.md#功能验收记录)。复用同身份的已有原件，无需另抄 Markdown。无 fail、库存和目标就绪且功能为 `strict_pass` 或可信 `conditional_pass` 时才确认基线通过。缺项返回具体证据缺口。
