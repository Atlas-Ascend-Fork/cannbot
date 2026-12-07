// ----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// ----------------------------------------------------------------------------------------------------------

// CANNBot 门禁桥接（OpenCode）
//
// 作用：把 OpenCode 的工具事件翻译成 Claude Code 的 hook 协议载荷，转调插件已有的
// Python 钩子（hooks/doc_gate.py、hooks/skill_script_hook.py）。
// 这里**不重写任何业务规则**——规则只有一份，在 Python 钩子里；
// 本文件只负责协议翻译、拦截（throw）、状态目录注入，以及 OpenCode 侧的
// 跨会话 D 类恢复提示（其他工具由各自的 AGENTS.md/hooks 覆盖，不受影响）。
//
// 依赖：仅 node 内置模块，不需要 package.json 声明任何依赖。

import { spawnSync } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"

const WRITE_TOOLS = new Set(["edit", "write", "patch", "apply_patch"])
const READ_TOOLS = new Set(["read"])
const BASH_TOOLS = new Set(["bash", "shell"])
const SKILL_TOOLS = new Set(["skill"])

// 与 skill_script_hook.py 的内部超时（1800s）对齐：桥接层若先超时会杀掉钩子进程，
// 原命令随后会被 OpenCode 再执行一次，造成脚本重复运行。留出余量让其自行超时。
const BASH_HOOK_TIMEOUT_MS = 1_900_000
const DOC_GATE_TIMEOUT_MS = 60_000

// patch / apply_patch 不传 filePath，而是把路径写在补丁头里：
//   *** Add File: <path>  /  *** Update File: <path>  /  *** Delete File: <path>
//   *** Move to: <path>（紧跟在 Update 之后，表示改名后的目标路径）
const PATCH_PATH_PREFIXES = [
  "*** Add File:",
  "*** Update File:",
  "*** Delete File:",
  "*** Move to:",
]

// 读写类工具的路径字段在不同工具下命名不一，统一取第一个非空值。
function directPath(args) {
  return String(args.filePath ?? args.file_path ?? args.path ?? "")
}

function writePaths(tool, args) {
  const direct = directPath(args)
  if (direct) return [direct]
  const patchText = args.patchText ?? args.patch
  if (!patchText) return []
  const paths = []
  for (const line of String(patchText).split(/\r?\n/)) {
    const prefix = PATCH_PATH_PREFIXES.find((item) => line.startsWith(item))
    if (!prefix) continue
    const filePath = line.slice(prefix.length).trim()
    if (filePath) paths.push(filePath)
  }
  return paths
}

function findHooksDir(projectRoot) {
  const candidates = [
    // 项目级安装：init.sh 把 hooks 软链到 .opencode/hooks
    path.join(projectRoot, ".opencode", "hooks"),
    // 全局安装：init.sh 写入 $HOME/.config/opencode（可用 XDG_CONFIG_HOME 覆盖）
    path.join(
      process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"),
      "opencode",
      "hooks",
    ),
    // 兼容用户自建或早期版本的 .cannbot 锚点
    path.join(projectRoot, ".cannbot", "hooks"),
    path.join(os.homedir(), ".cannbot", "hooks"),
  ]
  for (const dir of candidates) {
    if (fs.existsSync(path.join(dir, "doc_gate.py"))) return dir
  }
  return null
}

// 返回钩子的 hookSpecificOutput；钩子缺失或输出不可解析时返回 {}（放行）。
function runHook(hooksDir, script, argv, payload, env, timeout) {
  try {
    const res = spawnSync("python3", [path.join(hooksDir, script), ...argv], {
      input: JSON.stringify(payload),
      encoding: "utf8",
      env,
      timeout,
    })
    if (res.error || !res.stdout) return {}
    const lines = res.stdout.trim().split("\n").filter(Boolean)
    for (let i = lines.length - 1; i >= 0; i--) {
      try {
        const parsed = JSON.parse(lines[i])
        if (parsed && typeof parsed === "object") return parsed.hookSpecificOutput ?? {}
      } catch {
        // 非协议行（调试输出），继续向前找
      }
    }
  } catch {
    // 桥接失败不应阻断正常工具调用
  }
  return {}
}

function deny(so) {
  const parts = [so.permissionDecisionReason || "blocked by CANNBot gate"]
  if (so.additionalContext) parts.push(String(so.additionalContext))
  return new Error(parts.join("\n\n"))
}

// OpenCode 插件入口：每个会话构造一次，返回绑定了工程目录与状态目录的钩子表。
// 找不到钩子目录时返回空对象——门禁整体退化为放行，不影响工具调用。
export const CannbotGate = async ({ directory }) => {
  const projectRoot = directory || process.cwd()
  const hooksDir = findHooksDir(projectRoot)
  if (!hooksDir) return {}

  const stateDir = path.join(projectRoot, ".cannbot", "state")
  try {
    fs.mkdirSync(stateDir, { recursive: true })
  } catch {
    // 状态目录建不出来时门禁退化为放行，不影响工具调用
  }

  // PROJECT_ROOT 让 skill_script_hook 以工程根为默认 cwd（OpenCode 不注入 CLAUDE_PROJECT_DIR）
  const env = {
    ...process.env,
    CANNBOT_STATE_DIR: stateDir,
    PROJECT_ROOT: projectRoot,
  }
  const pending = new Map()

  return {
    // ── 前置拦截：Bash 脚本门禁 + kernel 文件编辑门禁 ──────────────
    "tool.execute.before": async (input, output) => {
      const tool = String(input.tool || "")
      const args = (output && output.args) || {}

      if (BASH_TOOLS.has(tool)) {
        const command = String(args.command ?? "")
        if (!command) return
        const so = runHook(
          hooksDir,
          "skill_script_hook.py",
          [],
          {
            tool_name: "Bash",
            tool_input: { command },
            session_id: String(input.sessionID ?? ""),
          },
          env,
          BASH_HOOK_TIMEOUT_MS,
        )
        if (so.permissionDecision === "deny") throw deny(so)
        if (so.updatedInput && so.updatedInput.command && so.updatedInput.command !== command) {
          if (so.additionalContext) pending.set(input.callID, String(so.additionalContext))
          args.command = so.updatedInput.command
        }
        return
      }

      if (WRITE_TOOLS.has(tool)) {
        const paths = writePaths(tool, args)
        // 解析不到目标路径的写操作直接拒绝：否则 patch 类工具会静默绕过文档/精度门禁。
        if (paths.length === 0) {
          throw new Error(
            "[CANNBot Gate] 无法解析写操作的目标路径，已拒绝。" +
              "请使用 edit / write 工具，或提供带 *** Add File / *** Update File / *** Delete File 头的补丁。",
          )
        }
        // 补丁可能同时改多个文件：逐个执行门禁，任一被拒即整体阻断。
        for (const filePath of paths) {
          const so = runHook(
            hooksDir,
            "doc_gate.py",
            ["--mode", "pre"],
            {
              tool_name: "Edit",
              tool_input: { file_path: filePath },
              session_id: String(input.sessionID ?? ""),
            },
            env,
            DOC_GATE_TIMEOUT_MS,
          )
          if (so.permissionDecision === "deny") throw deny(so)
        }
      }
    },

    // ── 后置记账：文档阅读覆盖率 + 精度 Skill 调用 ────────────────
    "tool.execute.after": async (input, output) => {
      const tool = String(input.tool || "")
      const args = (input && input.args) || {}

      // 无论能否拼回输出都清掉 pending，避免工具被中断时条目滞留在内存里
      if (pending.has(input.callID)) {
        const interceptedOutput = pending.get(input.callID)
        pending.delete(input.callID)
        if (output && typeof output.output === "string") {
          output.output = `${output.output}\n\n${interceptedOutput}`.trim()
        }
      }

      if (READ_TOOLS.has(tool)) {
        const filePath = directPath(args)
        if (!filePath) return
        runHook(
          hooksDir,
          "doc_gate.py",
          ["--mode", "post"],
          {
            tool_name: "Read",
            tool_input: { file_path: filePath },
            session_id: String(input.sessionID ?? ""),
          },
          env,
          DOC_GATE_TIMEOUT_MS,
        )
      } else if (SKILL_TOOLS.has(tool)) {
        const skill = String(args.name ?? args.skill ?? args.skill_name ?? "")
        if (!skill) return
        runHook(
          hooksDir,
          "doc_gate.py",
          ["--mode", "skill_post"],
          {
            tool_name: "Skill",
            tool_input: { skill },
            session_id: String(input.sessionID ?? ""),
          },
          env,
          DOC_GATE_TIMEOUT_MS,
        )
      }
    },

    // ── 跨会话恢复：把未完成的 D 类精度状态注入系统提示 ────────────
    // 仅 OpenCode 需要：会话中断后新会话没有任何触发点，这里补上提示；
    // 其他工具不加载本插件，行为与基线一致。
    // 这是 OpenCode 的实验性钩子：若后续版本移除它，只丢失这条恢复提示，
    // 前置/后置门禁不受影响。
    "experimental.chat.system.transform": async (_input, output) => {
      try {
        const shardDir = path.join(stateDir, "precision_gate")
        if (!fs.existsSync(shardDir)) return
        for (const name of fs.readdirSync(shardDir)) {
          if (!name.startsWith("task-") || !name.endsWith(".json")) continue
          try {
            const shard = path.join(shardDir, name)
            const state = JSON.parse(fs.readFileSync(shard, "utf8"))
            if (!state || !state.d_class_active) continue
            const used = (state.debug_call_count ?? 0) + (state.tune_call_count ?? 0)
            output.system.push(
              `[CANNBot 恢复提示] 任务 ${state.output_dir ?? name} 存在未完成的 D 类精度问题` +
                `（stage=${state.stage ?? "D1"}，已用 ${used}/12 次）。` +
                `必须通过 tilelang2ascendc-kernel-generator 子代理按 4.5D 流程继续修复，禁止汇报流程完成。`,
            )
          } catch {
            // 单个分片损坏时跳过
          }
        }
      } catch {
        // 状态目录不可读时忽略
      }
    },
  }
}
