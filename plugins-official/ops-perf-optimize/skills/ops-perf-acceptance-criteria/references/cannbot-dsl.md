# CANNBot-DSL 共享验证与领域边界

仅 `configuration.backend=cannbot_dsl` 适用。三部分按场合查阅：功能入口与编译门禁始终遵循「共享验证契约」；编译取证、缓存/调试与性能取证时查「编译与执行边界」；核验 API、编程模型或样例事实时查「文档与样例检索」。

先记录实际安装包版本/来源、CANN/毕昇、精确 SoC、原 Python 入口与 JIT/AOT 模式；以冻结的 `dsl.repo_root`（`DSL_REPO_ROOT`）定位同版本文档、samples 和 test；仓库只作参考，候选运行不得通过其 PYTHONPATH 偷用原实现。当前事实不自动跨版本成立。

DSL 代码与文档不限单一来源；官方站点 [编程模型](https://cannbot-dsl.gitcode.com/programming-model/)、[API](https://cannbot-dsl.gitcode.com/api/) 仅是可能的参考。判定标准是附带材料说明了如何编译、运行与跑 case：本地优先检索 `DSL_REPO_ROOT` 与安装包实际携带的文档、samples 和原测试（目录名先实际定位，不假定固定布局）；外部页面不可读或与安装包不一致时记录限制，查安装包实现，不编造 API。

## 领域边界

- 普通 Python 对外调用 `@host`；Kernel 启动遵循实际安装包的调用约定。区分构图期 Python 值、专门化配置和设备运行期值；源码短不代表设备指令少。
- Buffer/RingBuffer 选槽不等于等待或调度。`RingBuffer` 通过 `next_write()` / `next_read()` 独立推进写/读游标（按 `depth` 取模）并返回按声明布局绑定的 `Tensor` View，`Buffer(...)` 与 `make_buffer(window)` 同样返回 `Tensor` View；编译器依据 Tensor 实际访问与资源身份生成同步，不能仅统计选槽或搬运次数判断正确性（旧 `Channel` 及 `Storage`、`.bare()` 已移除）。
- 资源按物理布局、capacity、depth、scratch 与并发存活期计算；容量取自目标平台，不硬编码文档中的示例数字。
- API 与数值约束从当前文档/安装包/样例核验。AscendC 代码可解释机制，不能替代 DSL 能力或编译证据。
- `ascendc-perf-optimize` 提供公共诊断方法；`ascendc-performance-best-practices` 按语言、架构和计算模式查询实践。领域事实只在本文引用，性能经验维护在族级知识库。

## 共享验证契约

保持原冻结集合、精度阈值、源码隔离、抖动规则及四阶段状态协议。原 pytest/checker/golden 是功能真源；原测试使用 TTK 时保留 TTK。纯 Python/JIT 不要求改造成 OPP 注册工程；原工程包含 Native/AOT、C++ 扩展或注册入口时，沿实际入口保留对应构建与集成检查。

### 编译证据

在确认的 Python/CANN 环境运行 `$WORKFLOW_SCRIPTS/dsl_evidence.py environment --out <path>`。环境文件保存真实包源文件和编译器二进制身份；preflight 保存其身份，后续正常候选使用同一工具链。升级环境必须记录决策、失效受影响证据，不能静默复用。

基线评估（工作区功能基线）、最终候选验收和后处理保存点必须含 `dsl-compile-evidence.json`，由 `dsl_evidence.py validate --manifest <path> --evidence <path> --stage <role>` 验证；状态脚本在阶段 complete 时执行同一检查，并登记依赖。

**最小合规示例**（schema v1，字段一次凑齐；文件身份用 `file_identity`（path+sha256），`source` 必须等于 manifest 的 `inputs.code`）：

```json
{
  "schema_version": 1, "backend": "cannbot_dsl", "stage": "baseline",
  "manifest": {"path": "/abs/run/run-manifest.json", "sha256": "<file sha>"},
  "dsl": {"repo_root": "...", "entrypoint": "simnet:run", "execution_mode": "jit", "workload_scope": "network_cases"},
  "source": {"<等于 manifest.inputs.code（code_identity 全量字段）>": "..."},
  "environment": {"path": "/abs/run/dsl-environment.json", "sha256": "<file sha>"},
  "collection": "functional_acceptance",
  "variants": [{
    "id": "v1", "target_soc": "Ascend910_95", "case_ids": ["c1"],
    "compile_config": {"path": "/abs/run/baseline/compile-config.json", "sha256": "..."},
    "generated_sources": [{"path": ".../generated_kernel.py", "sha256": "..."}],
    "build_log": {"path": ".../build.log", "sha256": "..."},
    "built_artifacts": [{"path": ".../kernel.so", "sha256": "..."}],
    "runtime_evidence": {"path": ".../runtime-evidence.json", "sha256": "..."}
  }]
}
```

配套构件约束（缺一即被拒）：`compile-config.json` 内嵌 `source`（等于 evidence 的 source）、`environment`（同一 file_identity）、`target_soc`/`target_arch`、`entrypoint`/`execution_mode`（等于冻结 dsl 配置）、`parameters` 对象；`build.log` 正文必须包含 source 的 sha256、compile_config 的 sha256、每个 generated_sources/built_artifacts 的 sha256（构建收据绑定输入与输出）；`runtime-evidence.json` 的 `compile_config` 引用必须与 variant 一致，`loaded_artifacts` 的 sha 必须出现在 `built_artifacts` 中，且 `source_artifacts` 原文必须能定位到实际加载路径（如 loader 日志含加载绝对路径）；JIT 模式 `generated_sources` 不可为空；`case_ids` 必须精确覆盖冻结集合的全部 case。运行期间归档临时 `.so` 和原始加载记录，不能等待进程退出才取证。

文件身份为 `{path:绝对路径, sha256:文件SHA}`。证据 schema 1：

```json
{
  "schema_version": 1,
  "backend": "cannbot_dsl",
  "stage": "implementation",
  "manifest": {"path": "/run/run-manifest.json", "sha256": "manifest SHA"},
  "dsl": {"repo_root": "/reference/repo", "entrypoint": "flash_attn.flash_attn:flash_attn", "execution_mode": "jit", "workload_scope": "network_cases"},
  "source": {"path": "/run/candidate", "kind": "directory", "sha256": "code_identity 输出", "file_count": 1},
  "environment": {"path": "/run/dsl-environment.json", "sha256": "environment SHA"},
  "collection": "performance_full",
  "variants": [{
    "id": "selected-variant",
    "target_soc": "Ascend950PR",
    "case_ids": ["network-case-1"],
    "compile_config": {"path": "/run/evidence/config.json", "sha256": "config SHA"},
    "generated_sources": [{"path": "/run/evidence/kernel.asc", "sha256": "generated SHA"}],
    "build_log": {"path": "/run/evidence/build.log", "sha256": "log SHA"},
    "built_artifacts": [{"path": "/run/evidence/program.so", "sha256": "binary SHA"}],
    "runtime_evidence": {"path": "/run/evidence/runtime.json", "sha256": "runtime SHA"}
  }]
}
```

`source` 使用 `prepare_case_sets.code_identity` 的完整输出，不手写字段。`compile_config` 至少有 `source`、`environment` 两个相同身份，`entrypoint`、`execution_mode`、`target_soc`、`target_arch` 和 `parameters` 对象；parameters 记录参数规格/shape/stride、tiling、分支与数值模式。构建日志须包含对应源码树、config、生成代码和产物 SHA，以及真实构建命令/结果；这些绑定收据应由 harness 在编译期间生成，不由 Agent事后编造。

`runtime_evidence` 采用 `validate_execution_identity.py` 的 `method/source_artifacts/loaded_artifacts` 格式，另有精确 `target_soc` 与相同 `compile_config` 身份。原始运行记录必须识别实际加载路径/符号/SHA；归档路径与加载路径不同时记录两者及相同 SHA。只有 built 与 loaded SHA 一致才放行。JIT 必须有生成代码；AOT 没有生成代码时仍需要包构建/导出和实际二进制证据。

variants 的 case×SoC 并集必须恰好覆盖冻结 collection 中需要设备执行的行。库存可显式声明 `execution_kind=device|expected_error|host_only`，缺省为 device，有 expected_error 时默认 expected_error。expected_error 行冻结错误子串；host_only 行冻结 host_assertion 或 pytest_nodeid。这些正常通过的非设备检查不要求伪造编译/加载变体。

有非设备行时追加 `non_device_evidence` 文件身份，其 results 精确覆盖非设备 case×SoC：每条记录 case_id、target_soc、execution_kind、status=PASS、raw_evidence 文件身份；expected_error 另含匹配的 expected_substring/error_excerpt，host_only 另含匹配的 assertion。编译 gate 只证明该检查的独立证据，不把其标为设备执行。性能库存只使用实际设备 case；原测试中的非设备检查保留功能覆盖和原预期报错验证，不要求 NPU 耗时。

基线评估使用 `functional_acceptance`。最终实施与后处理在标准模式使用 `performance_full`，另交完整功能证据。在泛化模式使用 `generalization_full`，同一全集同时核验功能和性能。各正式候选分别记录对调优库存的覆盖，不能借终选产物冒充其他候选的执行结果。

### 功能与稳定性

原测试 nodeid、seed、输入分布、golden/比较器/容差冻结，并映射到库存 case_id。pytest 的 skip/xfail、测试收集成功、进程 exit 0 不等于覆盖通过；报告实际执行及输出比较结果。测试命令从本次隔离工作区加载候选。按[功能验收记录](precision-policy.md#功能验收记录)保存结果，包含命令、case/nodeid 映射、源码、编译、加载、工具链身份、逐例判定与原日志路径。使用 `acceptance-run-manifest.json` 时无需另写同内容的功能报告。

strict 基线要求原 PASS case 仍 PASS；原已知失败经同 case/seed/环境证实且不恶化才能 conditional。新增失败只修复/淘汰该候选。依赖变更或新代码重新验证；不换 golden、不放宽容差。数值诊断优先 DSL 调试/编译/布局/同步依据；AscendC 排障只在后端生成代码问题被确认时按需使用。

至少检查本次变更相关的单 tile、尾块、槽位 wraparound、重复调用/shape 交替、原支持的动态 shape/stride、metadata 重用/更新条件；不凭程序短删除覆盖，也不生成未请求的泛化全集。

### 正式性能

加载 [统一性能采集](performance-collection.md) 和 [抖动规则](performance-jitter-policy.md)。DSL 按同一 sample 全部相关 target launches 聚合，正式终选使用当前性能标准，不混用样例 README 的 min。Cube/Mix 不用单独 aiv_time 代替完整 Task Duration。

JIT 编译/加载在正式样本前完成。优先用 `cbd.compile` 准备程序；若必须执行目标初始化或 prime，显式登记编译/加载探针，并通过统一入口核对实际目标采集边界，登记角色与预期拓扑。不得偷偷发射未映射的目标 kernel，或在解析时按顺序/名称删除它。正式调用中意外出现重新编译、debug 回读或未声明 launch 时采集无效。

设备计时、必要的接口端到端计时、编译耗时分开记录；metadata/workspace 的范围按冻结的原入口确定。同 shape 的真实稀疏/量化数据与调度配置不能替换为更容易的分布。诊断探针只用于证明对应假设，不参加候选排名。

### 公开接口与隔离

Python 签名、返回结构、shape/dtype/layout、输入检查、默认参数、stream、metadata ABI 和支持范围属于公开契约，即使与 Kernel 同文件也要逐项审阅。公共文件按真实影响确定 scope；目标源码可以整体改造，不强迫构造虚假 C++ 模板。非目标路由/接口仍保持原行为，路由只能依赖合法输入元信息，不能依赖测试 id、随机种子或 golden。

## 编译与执行边界

当前文档与安装包可观察的路径是 Python → CANNIR/MLIR → 生成 AscendC → 毕昇产物 → 加载执行。工具选项与内部对象可能随版本变化，适配器先查当前包，不将内部字段当作长期公开 API。

### 可核验的身份

记录完整 Python 依赖闭包、host/Kernel 编译期配置、TensorSpec/Dim/stride、目标架构、包版本与文件身份、CANN/毕昇、影响编译的环境、生成代码、构建日志、实际加载产物。每个 case 映射到实际编译变体和全部相关 launch。

当前安装包有进程内及可选磁盘缓存。磁盘缓存文件不必是实际 dlopen 路径；进程私有副本或临时产物会被清理。运行中取证实际加载路径、符号与 SHA，并在释放程序对象或进程退出前归档产物和日志。不要只哈希目录中任意 `.so`。

### 诊断与正式测量

当前安装包提供 `CANNBOTDSL_DUMP_MLIR`、`CANNBOTDSL_DUMP_ASCENDC` 和 `CANNBOTDSL_DUMP_DIR`（默认 `./.dump`）。相关 dump/print/reuse 开关可能旁路缓存。诊断产物须记录独立配置；正式候选关闭诊断开关，以正常编译/加载身份重新验证。只有源配置与生成结果建立对应后，诊断证据才能解释正式版本。`dsl_evidence.py` 按框架 `cannbotdsl.core.utils.env` 的真实解析规则，在环境采集和证据校验时强制检查：

- 默认开启的 `_getenv_bool` 开关 `CANNBOTDSL_AUTO_BUFFER_SYNC`、`CANNBOTDSL_BUFFER_READ_SHARING` 不得关闭（仅 `0`/`False`/`false`/空串为假；注意空串 `""` 会关闭同步，而 `"off"`/`"no"` 在该解析器中为真）。
- 默认关闭的 `_getenv_bool` 开关 `CANNBOTDSL_DUMP_MLIR`、`CANNBOTDSL_DUMP_ASCENDC`、`CANNBOTDSL_REUSE_ASCENDC`、`CANNBOTDSL_PRINT_MLIR`、`CANNBOTDSL_PRINT_ASCENDC`、`CANNBOTDSL_DUMP_INPUTS`、`CANNBOTDSL_DUMP_TILING`、`CANNBOTDSL_JIT_TIME_PROFILING`、`CANNBOTDSL_INTRABLOCK_MATCH_MANUAL` 不得开启（除 `0`/`False`/`false`/空串外的非空值均为真）。
- 非空即覆盖或旁路缓存的 `CANNBOTDSL_PIPE_STAGE`（`transform`/`translate`/`compile` 提前退出）、`CANNBOTDSL_CANNBOTIR_PIPELINE`（替换默认 pass 流水线）必须未设置或为空串；`CANNBOTDSL_DUMP_ASCIR` 仅允许未设置/空串/`0`。
- `CANNBOTDSL_DEBUG_ASC_SYNC` 仅允许未设置/空串/`0`/`false`/`off`/`none`；仅接受 `0`/`1` 的 `CANNBOTDSL_BARALL`、`CANNBOTDSL_AIC_ERROR_DEBUG`、`CANNBOTDSL_FRONTEND_LINE_INFO` 必须为 `0` 或未设置。
- `cbd.dump_tensor` / `cbd.dump_reg` 是 Python 调试 API 而非环境变量；`CANNBOTDSL_BINARY_MODE`（`prefer`/`require`/`off`）与 `CANNBOTDSL_CACHE_DIR`（未设置/空串时磁盘缓存默认关闭，无默认 `~/.cache`）不属于禁用项，但会作为 `CANNBOTDSL_*` 身份在基线与候选间冻结。

`CANNBOTDSL_REUSE_ASCENDC` 可帮助验证后端假设，但手改 `.asc` 不是最终 DSL 交付。最终必须将优化落实到 DSL 或其明确授权的编译配置，并证明重新编译仍成立。注意框架默认 `CANNBOTDSL_BINARY_MODE=prefer`，命中安装包内的 Native 预编译二进制或编译缓存时不会本地重新生成 `.asc`；需要本地重新编译取证时，显式设置 `CANNBOTDSL_BINARY_MODE=off` 并确保缓存未命中。

Buffer/RingBuffer 路径依赖自动同步（`CANNBOTDSL_AUTO_BUFFER_SYNC` 控制 ring-buffer 规范化与 `cannbotir-buffer-sync` pass）；不能通过关闭 `CANNBOTDSL_AUTO_BUFFER_SYNC` 获得看似更快的候选。调试屏障、`cbd.print`、`cbd.dump_tensor`/`cbd.dump_reg` 和设备周期插桩会改变行为，不能混入正式性能样本。数值开关、FTZ、HF32、累加/舍入位置沿原契约保持。

先编译/加载再开始稳态测量。分别保存首次编译成本、设备 Task Duration，以及原目标需要时的端到端耗时；不得相互替代。运行模式、缓存状态、预热与所有相关 kernel 的范围在比较前固定。

### 修改后的证明

| 假设 | 编译/运行核验 |
|---|---|
| 常量外提减少设备标量计算 | 生成代码确实减少对应指令/表达式；Python 局部化本身不证明收益 |
| RingBuffer `depth` 加深提高重叠 | `next_write`/`next_read` 预取/消费/排空顺序、物理资源和同步成立；profiling/trace 显示目标空档缩短 |
| VF 融合减少 UB 中转 | 生成代码中间读写减少，原数值及跨 VF 依赖成立 |
| 减少专门化 | 编译变体数减少，动态 shape/stride 和路由边界仍通过 |

生成代码只能证明实现发生变化，性能仍以上板同协议证据判定。

## 文档与样例检索

以 `DSL_REPO_ROOT` 为根，先读取 README 配套说明、CHANGELOG 与目标样例 README。DSL 代码与文档不限单一官方仓库；判定依据是附带材料说明了如何编译、运行与跑 case，而不是代码来自哪里。记录 revision 和实际阅读文件 SHA；文档描述的版本不能替代安装包版本。若文档与包实现矛盾，标记差异并用同环境最小编译/运行核验。

| 当前问题 | 本地编程模型 | API / 实现与样例 |
|---|---|---|
| 入口、Kernel 启动、辅助函数 | `README.md`、`docs/usage/HOST_KERNEL_JIT.md` | `python/cannbotdsl/lang/`（`host.py`、`kernel.py`、`jit.py`）、目标入口和 host 方法 |
| 静态/动态参数、shape/stride 专门化 | `docs/usage/HOST_KERNEL_JIT.md`、`docs/usage/LOOPS.md`、`docs/usage/DEVICE_EXPORT.md` | `python/cannbotdsl/aot/spec.py`（`TensorSpec`/`Dim`/`Constexpr`）；目标样例的参数规格 |
| 布局、物理存储、尾块搬运 | `docs/tensor_indexing.md`、`docs/usage/ONCHIP_STORAGE.md` | `python/cannbotdsl/tensor.py`、`ops/memcpy.py`；核验完整容量及 stride |
| Buffer、RingBuffer、流水与生命周期 | `docs/usage/RING_BUFFER.md`、`docs/usage/ONCHIP_STORAGE.md` | `python/cannbotdsl/ring_buffer.py`、`buffer.py`、`ops/sync.py`；目标 sample 的数据交接 |
| Cube、Vector、Mix、SIMT | `docs/ascendc_capi_reference.md`、`docs/vf_frontend_api.md`、`docs/vf_raw_register_api.md` | `python/cannbotdsl/ops/`（`cube`、`reg`、`simt`）、目标 sample 的实际选路 |
| metadata / AI CPU 调度 | `docs/aicpu_programming_design.md` | 原主算子及配套 metadata 的私有 ABI、同 stream 顺序、复用条件 |
| 编译、缓存、生成代码、调试 | `docs/usage/ENV.md`、`docs/ENVIRONMENT_VARIABLE_AUDIT.md`、`docs/ascendc_dump.md`、`docs/debug_print_design.md` | `python/cannbotdsl/core/compiler/`、`core/utils/env.py`、`core/diag/`；见 [编译与执行边界](#编译与执行边界) |

API 与文档文件名随来源与版本变化：先 `rg --files docs python/cannbotdsl` 定位，不把上述路径当作稳定接口。引用到报告时说明是文档事实、包实现事实、源码设计、已编译验证还是已上板验证。

### 各阶段取证范围

基线记录环境与原入口。主 Agent 结合实际选路、资源与同步事实分析，实施时核验所用 API 和预期编译变化。后处理核验原入口、metadata、缓存与回归范围。保留原件引用以供复核和恢复。

网络 case 必须包含决定工作量的值与分布：稀疏长度/块索引、页表、有效序列长度、mask、量化 scale、metadata 配置等。相同 shape 不保证相同路径或负载。
