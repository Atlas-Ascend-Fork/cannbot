# 后处理与退化处置

读取 `manifest.inputs.workspace` 登记的工作区和 final_tag，并核对最终提交、冻结范围、精度与性能证据。worktree 按[合并协议](merge-protocol.md)回写。copy 和 isolated 在已登记副本验证，交付副本及相对基线的补丁。DSL 另见 [DSL 集成](dsl-integration.md)。

## 集成与芯片族保护

按 [merge-protocol.md](merge-protocol.md) 的合并交付流程，主 Agent 冻结 scope 后实施；共享 helper/tiling/kernel 在最终 commit 中以新增副本文件落地再接线，合并时逐文件 blob 一致性机器校验（合并结果与验收 commit 逐 blob 相等），替代人工逐行移植纪律。原始工程发生并发变化时走条件②全量复验路径，报告具体 diff 并重新审核映射，不能覆盖用户改动。

在合并和长构建前，对照最终候选实际 diff 与原工程路由检查隔离前提；信封中的门控描述只作为待核事实。范围或隔离不成立时先修复/返回裁决，不能凭“已验收”推迟到全集跑完才处理。原工程构建复用基线记录的工作目录与单算子命令，worktree/harness 的构建命令不能直接替代原工程入口。

复用基线的型号与 NpuArch 映射；记录缺失、目标变化或与实际构建路由冲突时，再核对设备和 SDK。在现有目标设备上完成全集验证并记录实际型号；审阅代码对同族资源差异的适配，不得新增具体型号或 SKU 白名单门禁，也不得将未测型号记为已验证。

硬件参数写死检查：回写范围内扫描核数、UB/L2/L0 容量、频率等硬件参数字面量（含 tiling 中的魔数与注释中的"当前平台取值"断言）。同一 NpuArch 内这些参数随子型号不同而变化，取值范围以 `npu-arch` 的硬件参数表（platform_config ini 口径）核对；写死即 finding，须改为运行时接口（PlatformAscendC / GetCoreNumAiv / GetCoreMemSize 等）获取或按实际能力/资源条件分派。判定细则可加载 `ascendc-performance-review` 的 PRC-ARCH-002。

未涉及芯片族的专属源码、构建选项、模板及传递依赖须零修改；共用 legacy 函数体/常量/布局原样保留，只在共享入口增加最小、可审阅的目标守卫。宏展开、include、实例化和链接也须隔离，不能只证明运行时 if 不命中。保存逐文件 SHA、范围 gate、原 fallback 可达性与编译链证据；没有非目标设备时标明静态保持与动态缺口，不谎称上板 PASS。

## 两套全集、两侧原工程身份

按[合并协议](merge-protocol.md)判定。快速路径复用 final 标签对应的两套全集数据，在 `merge-equivalence.json` 记录来源。其余情况按下文全量执行。

1. 条件②下：以合并前目标分支 HEAD 构建原工程基线，合并后的原工程构建另一份产物；沿原调用入口运行，核验真实加载的二进制。两侧保持同一 SoC、设备/频率、CANN、用例、seed、golden、计时边界及缓存/采集协议。
2. 功能全集和性能全集都检查精度，并覆盖每个**可运行且会启动目标 kernel**的 case 的性能。目录形式功能库存按已冻结 manifest 枚举；保留所有原 ID 与输入映射，不替换或删 case。冻结库存中 `is_enabled=false` 且有 `expected_error` 的行必须在集成前后分别验证指定错误子串，记录 `PASS`、实际错误摘录与原始身份；这类行不产生目标 kernel 耗时，不得填入伪造的正 `total_us`。若诊断表明目标 kernel 实际启动，须调查该行而非直接豁免。两集合有相同 ID 时仅在完整输入/seed/语义也相同时复用同一结果；同名不同输入分别验证。
3. 精度沿冻结的原比较器或适用 TTK 入口；通过后使用 `--dry-run` 或等价 runner，由 `ops-profiling-report` 采集性能，MC² 的边界按 `ascendc-mc2-best-practice` 核对。demo 与原工程身份不同时，按[统一采集协议](../../ops-perf-acceptance-criteria/references/performance-collection.md)实测变化的实现。
4. 逐 SoC 检查两份全集。按[性能判定](../../ops-perf-acceptance-criteria/references/performance-jitter-policy.md)复用同一对照的复核记录。可选 `--performance-review` 和 `--functional-review`，计时文件共用时默认共用前者。

```bash
python3 "$WORKFLOW_SCRIPTS/validate_postprocess_performance.py" \
  --manifest "$OUTPUT_DIR/run-manifest.json" --target-soc "$SOC" \
  --baseline-functional "$BEFORE/functional-performance.csv" \
  --candidate-functional "$AFTER/functional-performance.csv" \
  --baseline-functional-errors "$BEFORE/functional-expected-errors.json" \
  --candidate-functional-errors "$AFTER/functional-expected-errors.json" \
  --baseline-performance "$BEFORE/performance.csv" \
  --candidate-performance "$AFTER/performance.csv" \
  --out "$OUTPUT_DIR/integration/postprocess-performance-$SOC.json"
```

仅当冻结功能全集含预期报错行时传入两个错误结果参数；结果文件格式为 `{"results":[{"case_id":"...","status":"PASS","expected_substring":"...","error_excerpt":"..."}]}`，并精确覆盖这些行。没有预期报错行时省略两参数，原数值门禁口径不变。脚本输出在功能集合中分别记录可计时行的数值摘要和预期报错行的前后语义证据；后者不参与加速比或抖动统计。

两套全集的计时对象与条件相同，可省略两个 `--*-functional` 计时文件参数，复用性能对照。已知边界仍单列。计时 CSV 只写实际执行的 `case_id,total_us`。完整参数见 `validate_postprocess_performance.py --help`，host_only 见 [DSL 集成](dsl-integration.md)。

原版无法执行的行可用 `--baseline-functional-baseline-failures` 和 `--candidate-functional-baseline-failures` 提交两侧 `results`。每行含 `case_id,status,failure_kind,raw_evidence`，原件用 `{path,sha256}`。修复后填 `PASS`。TTK 空输出若仍在启动前因相同原因被拒绝，候选填 `known_baseline_failure`，两侧 `failure_kind=OPTILING_FAILURE`，附各自的 TTK 结果 CSV 和含具体错误的日志。此类边界按条件通过单列。

## GEIR 回归门禁（冻结用例存在时）

目标算子工程存在冻结 GEIR 用例时，最终集成验收除两套全集外还必须执行 GEIR 四组合回归；ACLNN 功能回归通过不能替代 GEIR 回归。

1. **先失效旧缓存**：GE 的 atc kernel cache（`$HOME/atc_data/kernel_cache/`）不按算子 kernel 源码哈希，重建安装后可能静默执行旧 kernel。跑 GEIR 前先清理/失效该算子的旧缓存条目（或重定位 kernel 源码使缓存键变化），并记录 kernel 源码 digest 与失效动作；早于缓存刷新的 GEIR 结果无效，不能作为验收证据。
2. **四组合全跑**：使用工程冻结的 GEIR L0 用例与原 golden，按以下 flag 组合逐项执行 `ttk geir`，四组均须全部通过：
   - `src-static`：`-c=true -d=false -b=false`
   - `src-dyn`：`-c=false -d=true -b=false`
   - `bin-static`：`-c=true -d=false -b=release`
   - `bin-dyn`：`-c=false -d=true -b=release`
3. **证据**：记录每组命令、用例 ID、结果 CSV 与源码/构建/实际加载身份。任一组合失败或缺失即不得通过最终集成验收；修复后按新身份重跑受影响组合。

登记 `--artifact geir-regression.json`，包含 `cases`（geir_full 收据）、`kernel`（源码收据）、`cache`（action 为 invalidate 或 isolated，附 receipt）及 `runs`。每个目标 SoC 的四条记录均包含 soc、variant、command、loaded 和 result，后两者为加载产物与结果 CSV 收据。CSV 按 case_id、status 核对所有用例 PASS，结果须晚于缓存操作。

## 处置退化

待确认时优先复核测量和影响范围。确认违反要求后可修复、调整分派、改用其他合格版本或保留原版。若选择回路由，用运行时可得的输入条件分派，在 `regression-routing.md` 记录条件、原实现和边界证据，禁止按 case ID 或实测名单分派。实现改变后按实际身份复验两套全集。

## 交付与恢复

`VERIFY_REPORT.md` 汇总：两侧代码/二进制/入口身份、冻结范围与兼容矩阵、每个目标 SoC 两套全集的精度/性能 gate、逐 case 结果、回路由前后证据、守卫边界与原路径验证、非目标族未变证据、目标达成状态。新路由有独立版本目录，旧测量和 gate 不覆写。

回路由后的 ratio 从最终集成实测重新计算，内外层计数和未达标结论延续原规则。

最终原工程性能还须刷新持续报告：每个 SoC 使用其原工程集成前/后的性能全集 CSV 生成 effect 摘要，用 `$WORKFLOW_SCRIPTS/workflow_state.py mark --stage integration.performance.<soc> --status complete --selected-candidate <最终原工程身份> --performance-summary <摘要> --performance-scope full` 登记。显式注明 SoC 与原工程入口，不把最后的 demo `final.performance` 留作最终集成性能。功能全集的独立性能结果引用各 SoC gate，不与性能全集混算；多 SoC 的完整结果保留在各自证据与 VERIFY_REPORT 中，报告当前表只代表最近登记的那个 SoC。

未接纳优化时后处理交付 no-op 说明，仍检查原始身份覆盖两套全集的精度与性能；同身份证据可复用。CANN-Bench 只在用户要求时执行。归档保留最终保留 commit（两个后端统一为 final 标签）与最终原工程源码/路由差异；明确两者身份不同，交付结论以最终原工程为准。
