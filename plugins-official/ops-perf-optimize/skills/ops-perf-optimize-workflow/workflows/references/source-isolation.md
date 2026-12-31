# 芯片代际与模板分支隔离

准备阶段盘点，分析阶段确定修改范围，实现阶段在分支 commit 上落地，交付阶段按条件分路复核。注册/直调、standard/generalization 均适用；不能等到交付才隔离。

## 源码身份

AscendC 与 DSL 统一用 Git 提交。非 Git 工程通过[隔离副本](harness-git.md)接入。以基线提交和树哈希界定源码，未提交的工作区改动不会进入验收。

## 现有设备验证与同族泛化

先识别现有目标设备的 `NpuArch` 和具体型号，在可用设备上验证，原始证据记录实际测试设备。优化面向目标 `NpuArch` 族，同一版实现必须考虑同族芯片的泛化性：核数、UB 等资源按实际平台获取，差异通过能力或资源条件处理，不得新增具体型号或 SKU 白名单门禁。同族泛化通过源码和资源适配审阅，不把未测型号写成已验证。非目标族的专属文件、模板、构建输入与传递依赖不得修改；共享文件中只允许最小目标接线，非目标函数体、布局、常量保持原文。

## 修改范围的依据

主 Agent 结合 `workspace-manifest.json` 中的 `source_compatibility` 或 `source-compatibility.md`，沿真实分派追踪每个拟修改点的使用者。核对顺序为 SoC → build/host 路由 → TilingKey/模板实例 → kernel → 共享 helper/常量/头文件。用例命中关系要包含 dtype、shape、attrs、布局和边界。没有运行证据时标为待验证，不能把未覆盖分支视为死代码。

每个方案在契约中列出目标 SoC、涉及 case/分支、允许的运行时谓词、原 fallback、修改文件与最小接线点；保留逐 case 分析全覆盖。修改范围依据实现依赖与同族泛化需要确定；验证用例用于检验实现，不定义运行时输入白名单。

## 分支上的复制与独立路由

复制的文件通过 `new_files` 声明，`copied_from` 指向基线中的来源路径。

- 一个函数、模板、头文件、常量或 tiling 数据布局被多个代际/分支共用时，先在工作区新增副本，再修改副本；不允许原地修改共享体。
- 优先沿用原工程的架构目录、编译宏、SoC 分源、host 分派和 TilingKey 风格。每个代际需要不同代码时分开副本与构建产物。
- 公共文件只允许最小路由接线（`kind=routing`）。共享函数体、模板和常量保持原文；新实现中需要变化的传递依赖也必须复制。
- 目标 NpuArch 族内，优化实现须适应算子原有的合法输入范围，不得以是否被验证用例覆盖决定启用；族外保持原实现。禁止按 case ID、CSV 行号或运行环境里的测试标志路由。
- host 的 tiling 计算、TilingData/Key 与 kernel 分派成对隔离。device include、模板实例化和编译 target 也要受正确代际条件控制；仅运行时 fallback 不能阻止非目标芯片编译不兼容 API。
- 未涉及的模板、分支和它们依赖的公共代码不得顺手清理/重构/统一参数；只有本候选新引入且证明不可达的代码才可清理。
- **staging 禁改**：无单算子打包入口的仓库经 SDK 骨架构建时，staging 副本是构建派生产物（记录来源 commit），禁止在其中修改代码；修改必须回到工作区 实施后重建。

## 探索时的修改边界

先确认用户授权的目标模块及其使用者。在隔离工作区内按文件或目录试改，记录父版本和实际变更。探索期不要求精确行号、完整实施契约或逐试验提交。共享代码、非目标路径、原工程、公开接口和验证材料仍受保护。扩大授权须由用户决定。

## 冻结可修改范围与机械门禁

决定正式评估时，主 Agent 依据父版本和已授权范围，在应用候选补丁前生成 `source-isolation-<scheme_id>.json`，审阅修改范围并随分析保存点登记 SHA。自行实施和委派编码均按冻结范围修改，不能事后扩大范围。委派时提供同一父提交的隔离副本，收回补丁后先核实基线及实际 diff。新一轮按当前基线重新盘点，scope 文件放在源码树之外。

scope 使用 schema v2。

```json
{
  "schema_version": 2,
  "baseline_commit": "<resolved full sha>",
  "baseline_tree_sha": "<git tree hash>",
  "target_socs": ["Ascend950"],
  "editable_ranges": {
    "op_kernel/kernel.cpp": [
      {"start": 20, "end": 23, "kind": "routing", "reason": "仅入口分派；原函数体和其他模板不变"}
    ]
  },
  "new_files": {"op_kernel/arch35/optimized.h": {"copied_from": "op_kernel/shared.h"}}
}
```

可选字段 `baseline_tree_sha` 须与 `baseline_commit` 解析出的树哈希一致。需要查看源码快照时使用 `validate_source_isolation.py snapshot-git --git-repo <repo> --rev <commit> --out <快照.json>`。快照和证据放在源码目录之外。

`editable_ranges` 是基线中 1-based 闭区间，修改或删除的每一行都须在授权区间内，插入必须在区间内或紧随区间末行（`start-1 <= 插入点 <= end`）。默认所有文件/行不可修改；`kind=target_private` 仅用于有完整使用者证据的目标专属实现，公共文件只能 `routing`，不得用全文件范围隐藏公共函数改动。`new_files` 是新增源码/构建文件的精确清单，复制来源填写相对基线路径，全新实现填 `copied_from: null`。

分析阶段只核对范围声明，必要时用 `validate_source_isolation.py check-scope --git-repo <repo> --baseline-rev <rev> --scope <scope.json> --target-soc <soc>`。新文件在实施后才检查。

候选符合性和交付安全脚本传 `--isolation-scope <scope.json>` 与 `--git-repo/--baseline-rev/--candidate-rev`，从候选提交读取证据。门禁核对基线 commit 身份、目标集合、文件/行范围和复制来源，拒绝路径逃逸、未声明新增/修改/删除与 submodule 变更（报"requires manual adjudication"）。构建 source list、配置、公共 helper 不因位于 `op_host/op_kernel` 之外而豁免。新门禁不能替代调用链审阅、SoC 路由检查或真实构建/回归；目录名、注释和 guard 邻近本身都不能证明未涉及路径不受影响。

## 动态与最终证据

对目标分支运行完整冻结功能验收子集，另验证新旧路由边界和受影响共享依赖的回归用例；补充回归不得替换/删减冻结集合。未涉及模板先证明源码不变且原路径可达；有现成用例时复验。非目标硬件不可用时记录静态证据及动态验证缺口。

最终交付按条件分路：fast-forward 等价（树哈希一致）时复用分析期 scope（交付 diff 即候选 diff），仅并发变更（非 fast-forward）的新身份需要重新冻结对应 scope。shared helper、非目标模板和公开接口的保护延续到最终 commit；generalization 的涉及/不涉及用例回归由交付调用方按其阶段规则执行。
