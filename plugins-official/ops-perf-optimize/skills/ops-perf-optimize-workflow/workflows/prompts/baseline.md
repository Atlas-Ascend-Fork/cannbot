# 基线评估任务模板

派发 1 定稿基线 commit，派发 2 在 run worktree 上构建原实现、建立功能基线并采集。

```text
ROLE: baseline
TASK_KIND: finalize-baseline | worktree-build-functional-baseline-and-collect
DISPATCH: 1 | 2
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
CODE_DIR: <isolated evaluation workspace absolute path>
KB_ROOT: <absolute cannbot-knowledge repository root containing governance/ and knowledge/, or absent>
INPUT_ARTIFACTS:
  <original source and existing inventories absolute paths>
  <confirmed reference configuration and any existing reference measurements>
  <DSL only: original domain files, dsl-environment.json and current compile/load evidence paths>
OUTPUT_ARTIFACTS:
  <DISPATCH 1: $OUTPUT_DIR/baseline/baseline.json absolute path (canonical name; commit/tree identity, dirty-state or git-init outcome)>
  <DISPATCH 2: preflight-report.json and 环境检查报告.md absolute paths>
  <DISPATCH 2: run-manifest.json and frozen case inventory absolute paths>
  <DISPATCH 2: workspace-manifest.json, functional-acceptance.md and source-compatibility.md absolute paths>
  <DISPATCH 2: execution-identity.json absolute path when measuring the original implementation>
  <DISPATCH 2: target-evidence.json, performance-targets.json and 性能目标.md absolute paths>
  <DISPATCH 2: unfused_reference.py and unfused chain measurement evidence when requested>
ACCEPTANCE: 按 ops-perf-baseline-evaluate 中当前 BACKEND 和 DISPATCH 的要求验收。
CONDITIONAL_SKILLS:
  <ops-theoretical-performance-estimation for theory; ops-profiling-report for unfused/baseline; ascendc-st-design and ops-precision-standard when generating>
```
