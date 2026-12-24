# 基线评估任务模板

完成工作区准备、原实现构建、功能基线与采集。按[正式采集协议](../../../ops-perf-acceptance-criteria/references/performance-collection.md)核对目标、准备和无关任务，调用边界未变时沿用已有清单。

```text
ROLE: baseline
TASK_KIND: baseline
WORKFLOW_ROOT: <resolved absolute ops-perf-optimize-workflow skill directory>
WORKFLOW_SCRIPTS: <resolved absolute ops-perf-optimize-workflow/scripts directory>
REQUEST: <confirmed optimization-request.json absolute path>
RUN_MANIFEST: <absolute path, or pending before freeze>
WORKFLOW_STATE: <absolute path, or pending before freeze>
BACKEND: <ascendc|cannbot_dsl; frozen request/manifest value>
DSL_REPO_ROOT: <frozen dsl.repo_root for DSL, otherwise absent>
DSL_ENTRYPOINT: <frozen dsl.entrypoint for DSL, otherwise absent>
DSL_EXECUTION_MODE: <jit|aot for DSL, otherwise absent>
TUNING_MODE: <standard|generalization, from REQUEST before freeze>
TARGET_SOCS: <exact list from REQUEST, then RUN_MANIFEST>
ROUND: absent
CODE_DIR: <absolute operator directory>
WORKSPACE: <ordinary project or dedicated test copy>
INPUT_ARTIFACTS:
  <original source and existing inventories absolute paths>
  <confirmed reference configuration and any existing reference measurements>
  <DSL only: original domain files, dsl-environment.json and current compile/load evidence paths>
OUTPUT_ARTIFACTS:
  <$OUTPUT_DIR/baseline/baseline.json absolute path (workspace, commit and tree)>
  <preflight-report.json and 环境检查报告.md absolute paths>
  <run-manifest.json and frozen case inventory absolute paths>
  <workspace-manifest.json, functional-acceptance.md and source-compatibility.md absolute paths>
  <execution-identity.json absolute path when measuring the original implementation>
  <target-evidence.json, performance-targets.json and 性能目标.md absolute paths>
  <unfused_reference.py and unfused chain measurement evidence when requested>
ACCEPTANCE: 按 ops-perf-baseline-evaluate 中当前 BACKEND 的要求验收。
CONDITIONAL_SKILLS:
  <ops-theoretical-performance-estimation for theory; ops-profiling-report for unfused/baseline; ascendc-st-design and ops-precision-standard when generating>
```
