# 工作区与源码身份

基线代理在预检后、冻结集合前准备一次工作区。后续阶段读取 `$OUTPUT_DIR/baseline/baseline.json` 中的 `repo`（持久 Git 仓）、`path`（可写工作区根）、`code_dir`（其中的算子目录）、基线 commit 和 tree。

```bash
python3 "$WORKFLOW_SCRIPTS/git_workspace.py" prepare --code-dir "$CODE_DIR" --run-dir "$OUTPUT_DIR" --dirty-policy "$DIRTY_POLICY"
```

- 用户 Git 工程默认从 HEAD 建一个临时 worktree，跨轮复用。未提交和暂存内容保留在原工作树，提示影响当前算子的差异。目标分支并发修改或合并冲突时保持用户现场。若明确选择其他脏改动策略，先按请求处置，`c` 遇脏停止，`d` 仅在明确授权时在授权范围备份暂存、未暂存和未跟踪文件后处置。
- 非 Git 工程在 `$OUTPUT_DIR/source` 建立独立 Git 副本，原目录保持不变。交付副本与相对基线的补丁。
- 已有专用测试副本时加 `--isolated` 直接使用该副本。无 Git 元数据时仅在这份专用副本建立基线。副本已有 Git 改动时改用干净副本或默认隔离方式。

默认跨轮复用同一工作区。独立写者冲突时才增加隔离副本或 worktree。纯 DSL 探针可复制相关源文件及依赖。探索可直接修改、试验和舍弃。将要复用、正式测量或交付的版本固定为 Git 提交，记录实际来源和改动范围。可以从历史版本继续，无需为每次试验逐一提交或机械回滚。定稿前查看 diff，保留范围外改动，不自动丢弃用户文件。使用 `manifest.inputs.workspace` 所指登记中的 `final_tag` 标识最终选择。

校验器使用持久的 `--git-repo` 与完整提交号。登记时工作区中被引用的已提交源码按版本和相对路径保存到 `source-evidence/`。基线身份登记将工作区内引用的构建和加载文件按 SHA 去重保存到 `baseline/build-evidence/`。候选测量原件与收据放在工作区外的阶段目录。引用调度证据时使用稳定的候选源码快照。

按 [交付协议](../../../ops-perf-postprocess/references/merge-protocol.md) 复验。只有 `workspace_kind=worktree` 才用 `git_workspace.py worktree-remove --path <工作区> --out <记录.json>` 移除临时工作树。保留独立副本、Git 历史与已登记证据。恢复时沿用原工作区登记。
