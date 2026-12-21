# 后处理任务模板

仅在 `ROLE=integration` 时读取，派发给独立的通用 subagent（加载 `ops-perf-postprocess`）。注册与直调输入均适用。

```text
ROLE: integration
TASK_KIND: integrate-and-prevent-regressions
WORKFLOW_ROOT: <resolved absolute ops-perf-optimize-workflow skill directory>
WORKFLOW_SCRIPTS: <resolved absolute ops-perf-optimize-workflow/scripts directory>
REQUEST: <optimization-request.json absolute path>
RUN_MANIFEST: <run-manifest.json absolute path>
WORKFLOW_STATE: <workflow-state.json absolute path>
BACKEND: <ascendc|cannbot_dsl; frozen request/manifest value>
DSL_REPO_ROOT: <frozen dsl.repo_root for DSL, otherwise absent>
DSL_ENTRYPOINT: <frozen dsl.entrypoint for DSL, otherwise absent>
DSL_EXECUTION_MODE: <jit|aot for DSL, otherwise absent>
SCHEDULE_POLICY: <frozen manifest.configuration.schedule_policy, omit when disabled>
CODE_REVIEW_SKILL: <frozen manifest.configuration.code_review_skill, or absent>
EXPERIENCE_POLICY: <frozen manifest.configuration.experience_policy; disabled skips knowledge reflux>
TUNING_MODE: <standard|generalization>
TARGET_SOCS: <exact list from RUN_MANIFEST>
ROUND: absent
CODE_DIR: <registered delivery code_dir from manifest.inputs.workspace for copy or isolated, original project for worktree>
INPUT_ARTIFACTS:
  <final tag commit identity and full final validation reports (both backends)>
  <when knowledge reflux is enabled: confirmed source run roots and all rounds' analysis.md, implementation contracts, selection.json and actual effect summaries; include early retained improvements, diagnostic rounds and explicit missing/unfinished entries>
  <when knowledge reflux is enabled: actual adopted-card records, including each round's knowledge-decision.json, for closeout usage ratings>
  <functional-full inventory, performance-full inventory and performance-targets.json>
  <workspace-manifest.json and source-compatibility.md>
  <final candidate frozen source-isolation scope/gate>
  <final model/runtime schedule contracts, checks and conformance evidence when policy enabled>
  <optimized-involved-cases.csv and ratio evidence when applicable>
  <when CODE_REVIEW_SKILL is enabled: pre-integration target revision and task-scoped changed paths; review the actual diff after integration>
OUTPUT_ARTIFACTS:
  <merge plan and SOC_COMPATIBILITY_MATRIX.md>
  <merge-equivalence.json with tree/blob identity, rebuild SHA comparison, L0 smoke result and evidence-reuse list (fast-forward path)>
  <integration-safety-scope.json and source-isolation-integration.json, frozen before merge on the concurrent-change path>
  <integration-safety-gate.json and source/build/loaded-binary evidence>
  <before/after functional and performance full-inventory precision and profiling evidence on the concurrent-change path; expected-error rows have before/after semantic results rather than kernel time>
  <postprocess-performance-SoC.json for each target SoC>
  <geir-regression.json when collections.geir_full exists>
  <actual integrated-root schedule runtime conformance gate with integration identity/full-scope postprocess chain when policy enabled>
  <only if routing changed: regression-routing.md and guard/legacy boundary verification>
  <when CODE_REVIEW_SKILL is enabled: $OUTPUT_DIR/integration/code-review.md>
  <VERIFY_REPORT.md and final integrated source identity>
ACCEPTANCE:
  <original invocation preserved; public API/constraints/dtypes have zero diff; safety gates pass; no edits to non-target chip-family implementations/dependencies; fast-forward path proves tree/blob identity, rebuild artifact SHA equality and full L0 smoke pass with an evidence-reuse list; both full inventories pass strict/conditional precision and the integration gate on the run's target SoC; when frozen GEIR cases exist, the four-combination GEIR regression passes after atc kernel-cache invalidation; if routing changes, verify the selected paths and revalidate the integrated binary; no-op requires original-identity full coverage evidence>
CONDITIONAL_SKILLS:
  <when CODE_REVIEW_SKILL is enabled: its frozen name and absolute path to the installed SKILL.md (skill_base = its parent directory)>
  <ascendc-mc2-best-practice for confirmed MC²/multi-rank input; CANN-Bench only when requested>
```

普通 Git 工作树按 `ops-perf-postprocess` 的 `references/merge-protocol.md` 执行，合并后用 `git_workspace.py merge-check` 核实等价性。

知识回流的逐轮追溯、方法与 case 效果对应、通用命名和检索交接按 `ops-perf-postprocess` 的「知识回流」步骤执行，复用上列阶段产物；选择关闭时在 `VERIFY_REPORT.md` 记录，其他验收照常。

`BACKEND=cannbot_dsl` 时采用本阶段 Skill 的 references/dsl-integration.md，共享验证与领域边界见 ops-perf-acceptance-criteria 的 references/cannbot-dsl.md；在 INPUT_ARTIFACTS 追加领域知识原始路径、dsl-environment.json 和当前编译/加载证据。本模板中的 TTK、C++ 模板和注册机械要求仅在真实相关路径启用，保持冻结集合、目标和证据门禁。

启用 SCHEDULE_POLICY 时，派发前即读取 [回集成调度要求](../../../ops-perf-acceptance-criteria/references/async-schedule-contract.md#回集成身份与全集门禁)。ACCEPTANCE 增加实际集成 root 的 source/build/load、冻结全集与所有目标 SoC 原 postprocess gates 交叉核验，以及逐 case/SoC/branch 的运行证据；提交带 integration 链的 runtime conformance gate。换 root 创建当前身份的 model/runtime/conformance；同 root 同身份才可复核复用。实施目录旧 gate 不能替代回集成验收。
