---
name: ops-registry-invoke
description: ACLNN 算子开发工作流入口
---

# ACLNN 算子开发工作流入口

`$SKILL_ROOT` = 本 SKILL.md 所在目录的绝对路径。

本 skill 负责把依赖 skills（及按平台所需的关联插件）装齐，然后经 workflow-dispatch 分发并启动工作流。

## 步骤

1. **预检。** 读取 `$SKILL_ROOT/skills.json`（skills 分 native / external 两组，
   安装源即其 sources）。逐项检查 `$SKILL_ROOT/../<name>/SKILL.md`，得到缺失
   清单。清单中的 `cannbot-dsl-*` 一组是 CANNBot-DSL 路由
   （`workflows/dsl-op-develop.yaml`）的必需依赖，缺失时 DSL 需求不得启动，AscendC
   三条平台路由跳过这一组的检查和补装。若用户已指定使用本地技能且跳过自动安装，保留该版本，
   只报告确实缺少的必需项。若用户需求涉及麒麟/端侧/鸿蒙（含 Kirin 芯片型号）或指定
   `kirin-op-develop.yaml`，同时运行
   `node "$SKILL_ROOT/scripts/bootstrap_plugins.mjs" check --agent <agent-id> --scope kirin`
   预检关联插件（冲突或不支持则如实报告并终止）。均无缺失则直接进入步骤 3。
2. **补装缺失项。** 向用户报告缺失清单，经确认后依次执行：
   - 缺失 skills 按组执行——每个缺失 skill 一条 `--skill`（逗号写法无效）：

     ```bash
     npx --yes skills@latest add <该组的 source> --skill <name> ... --agent <agent-id> -y
     ```

   - 若步骤 1 检出关联插件缺失，运行同一插件命令并将 `check` 换为 `install` 补装。

   `--agent` 取当前会话的 Agent CLI：claude → claude-code，codex → codex，
   opencode / cannbot → opencode，pi → pi。任一命令失败或冲突则如实报告并终止；
   装完复检，仍有缺失则报告并终止。
3. **分发。** 加载 workflow-dispatch skill，交接用户上下文：`prompt` = 用户的
   算子开发需求，原样保留；`work_dir`、`provider` — 用户已提供则透传。
   workflow-dispatch 检测 NPU 架构、选定工作流并启动 workflow-orchestrator，
   此后由其全权接管。

用户要求刷新已装依赖时：执行 `npx skills update`，并运行
`node "$SKILL_ROOT/scripts/bootstrap_plugins.mjs" update --agent <agent-id>`。
