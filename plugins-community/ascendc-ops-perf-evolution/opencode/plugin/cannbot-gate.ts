// ----------------------------------------------------------------------------------------------------------
// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// ----------------------------------------------------------------------------------------------------------

// CANNBot OpenCode 门禁桥接：事件转调 loop-*.sh / knowledge-card-use.sh（fail-open）。
import { spawnSync } from "node:child_process"
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
const HOOK_TIMEOUT_MS = 60_000
const BASH_HOOK_TIMEOUT_MS = 10_000
function findHooksDir(projectRoot: string): string | null {
  const configHome = process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config")
  const candidates = [
    path.join(projectRoot, ".opencode", "hooks"),
    path.join(configHome, "opencode", "hooks"),
    path.join(projectRoot, ".cannbot", "hooks"),
    path.join(os.homedir(), ".cannbot", "hooks"),
  ]
  for (const dir of candidates) if (fs.existsSync(path.join(dir, "loop-stop.sh"))) return dir
  return null
}
function runHook(
  hooksDir: string, script: string, payload: unknown, cwd: string,
  env: Record<string, string | undefined>, timeout: number,
) {
  try {
    const res = spawnSync("bash", [path.join(hooksDir, script)], {
      cwd,
      input: JSON.stringify(payload),
      encoding: "utf8",
      timeout,
      env,
    })
    return { status: res.status ?? -1, stdout: res.stdout || "", stderr: res.stderr || "", timedOut: res.error?.code === "ETIMEDOUT" }
  } catch {
    return { status: 0, stdout: "", stderr: "", timedOut: false }
  }
}
function directPath(args: any): string {
  return String(args?.filePath ?? args?.file_path ?? args?.path ?? "")
}
function toolName(tool: string): string {
  const names: Record<string, string> = {
    bash: "Bash", shell: "Bash", edit: "Edit", patch: "Edit", apply_patch: "Edit",
    write: "Write", read: "Read", glob: "Glob", grep: "Grep", task: "Task",
  }
  return names[tool] || tool
}

function toClaudeJsonl(messages: any[]): string {
  const lines: string[] = []
  for (const message of messages || []) {
    if (message?.info?.role !== "assistant") continue
    const content: any[] = []
    for (const part of message.parts || []) {
      if (part?.type === "tool") {
        content.push({
          type: "tool_use",
          name: toolName(String(part.tool || "")),
          input: part.state?.input ?? {},
        })
      } else if (part?.type === "text") {
        content.push({ type: "text", text: String(part.text || "") })
      }
    }
    lines.push(JSON.stringify({ type: "assistant", message: { content } }))
  }
  return lines.length ? `${lines.join("\n")}\n` : ""
}

function lastAssistantText(messages: any[]): string {
  for (let index = (messages || []).length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (message?.info?.role !== "assistant") continue
    return (message.parts || [])
      .filter((part: any) => part?.type === "text")
      .map((part: any) => String(part.text || ""))
      .join("\n")
  }
  return ""
}

function auditSignature(messages: any[]): string {
  const last = messages[messages.length - 1]
  return [
    messages.length,
    last?.info?.id ?? "",
    (last?.parts || []).length,
    last?.info?.time?.updated ?? last?.info?.time?.completed ?? "",
  ].join(":")
}

function unwrapMessages(result: any): any[] {
  if (Array.isArray(result)) return result
  if (Array.isArray(result?.data)) return result.data
  if (Array.isArray(result?.messages)) return result.messages
  return []
}

function appendLog(projectRoot: string, name: string, text: string) {
  try {
    fs.mkdirSync(path.join(projectRoot, ".cannbot"), { recursive: true })
    fs.appendFileSync(path.join(projectRoot, ".cannbot", name), text)
  } catch {
  }
}

export const CannbotGate = async ({ directory, client }: any) => {
  const projectRoot = directory || process.cwd()
  const hooksDir = findHooksDir(projectRoot)
  if (!hooksDir) return {}

  const stateDir = path.join(projectRoot, ".cannbot", "state")
  try {
    fs.mkdirSync(stateDir, { recursive: true })
  } catch {
  }

  const env = {
    ...process.env,
    CLAUDE_PROJECT_DIR: projectRoot,
    PWD: projectRoot,
    CANNBOT_STATE_DIR: stateDir,
  }

  const disabled = () => process.env.LINGXI_LOOP_HOOK_DISABLE === "1"
  const stopBlockedOnce = new Set<string>()
  const autoContinuePending = new Set<string>()
  const auditing = new Set<string>()
  const auditedSignature = new Map<string, string>()
  type Task = { callID: string; agent: string }
  const pendingTasks = new Map<string, Task[]>()
  const childSessions = new Map<string, { agent: string; parentID?: string }>()
  let anonTaskID = 0

  function enqueueTask(callID: string, parentID: string, agent: string) {
    const key = parentID || ""
    const list = pendingTasks.get(key) || []
    list.push({ callID: callID || `anon-${++anonTaskID}`, agent })
    pendingTasks.set(key, list)
  }

  function takeTask(parentID: string, callID = "") {
    const key = parentID || ""
    const list = pendingTasks.get(key)
    if (!list || list.length === 0) return undefined
    const index = callID ? list.findIndex((task) => task.callID === callID) : 0
    if (index < 0) return undefined
    const [task] = list.splice(index, 1)
    if (list.length === 0) pendingTasks.delete(key)
    return task
  }

  async function continueSession(sessionID: string, reason: string) {
    autoContinuePending.add(sessionID)
    try {
      await client.session.prompt({
        path: { id: sessionID },
        body: {
          parts: [
            {
              type: "text",
              text: [
                "[CANNBot Stop Gate] 上一轮被门禁拦截，不要结束会话。",
                reason,
                "请先修复 state/产物一致性问题，再继续。紧急绕过：LINGXI_LOOP_HOOK_DISABLE=1",
              ].join("\n"),
            },
          ],
        },
      })
    } catch {
      autoContinuePending.delete(sessionID)
      appendLog(projectRoot, "gate.log", `[${new Date().toISOString()}] ${reason}\n`)
    }
  }

  async function auditChild(sessionID: string, agent: string, parentID?: string) {
    if (!agent || !["lingxi-partial", "ops-partial", "evo-reviewer"].includes(agent)) return
    if (auditing.has(sessionID)) return
    auditing.add(sessionID)
    let tempDir = ""
    try {
      const result = await client.session.messages({ path: { id: sessionID } })
      const messages = unwrapMessages(result)
      if (!messages.length) return
      const signature = auditSignature(messages)
      if (auditedSignature.get(sessionID) === signature) return
      auditedSignature.set(sessionID, signature)
      tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "cannbot-subagent-"))
      const transcriptPath = path.join(tempDir, `${sessionID}.jsonl`)
      fs.writeFileSync(transcriptPath, toClaudeJsonl(messages), "utf8")

      const audit = runHook(
        hooksDir,
        "loop-subagent-stop.sh",
        {
          agent_type: agent,
          agent_transcript_path: transcriptPath,
          last_assistant_message: lastAssistantText(messages),
          cwd: projectRoot,
          stop_hook_active: false,
        },
        projectRoot,
        env,
        HOOK_TIMEOUT_MS,
      )

      if (audit.status === 2) {
        appendLog(
          projectRoot,
          "subagent-audit.log",
          `${new Date().toISOString()}\t${sessionID}\t${agent}\t${audit.stderr}\n`,
        )
        if (parentID) {
          await continueSession(parentID, `[SubagentStop] ${audit.stderr}`)
        }
      }
    } catch {
    } finally {
      auditing.delete(sessionID)
      if (tempDir) {
        try {
          fs.rmSync(tempDir, { recursive: true, force: true })
        } catch {
        }
      }
    }
  }

  return {
    // ── 前置拦截：Bash 路径安全 ──────────────────────────────────
    "tool.execute.before": async (input: any, output: any) => {
      const tool = String(input.tool || "")
      const args = (output && output.args) || {}

      if ((tool === "bash" || tool === "shell") && !disabled()) {
        const command = String(args.command ?? "")
        if (!command) return
        const result = runHook(
          hooksDir,
          "loop-bash-safety.sh",
          {
            tool_name: "Bash",
            tool_input: { command },
            session_id: input.sessionID,
            cwd: projectRoot,
          },
          projectRoot,
          env,
          BASH_HOOK_TIMEOUT_MS,
        )
        if (result.status === 2) {
          throw new Error(result.stderr || "blocked by loop-bash-safety")
        }
      }

      if (tool === "task") {
        enqueueTask(
          String(input.callID ?? ""),
          String(input.sessionID ?? ""),
          String(args.subagent_type ?? args.agent ?? ""),
        )
      }
    },

    // ── 后置记账：知识卡读取 + task 子会话映射 ──────────────────
    "tool.execute.after": async (input: any, output: any) => {
      const tool = String(input.tool || "")
      // 不同 OpenCode 版本对 after 事件的参数落点不一致：合并 input.args
      // 与 output.args，output 优先，避免 Read 路径为空导致知识卡钩子不触发。
      const args = {
        ...((input && input.args) || {}),
        ...((output && output.args) || {}),
      }

      if (tool === "read") {
        const filePath = directPath(args)
        if (!filePath) return
        runHook(
          hooksDir,
          "knowledge-card-use.sh",
          {
            tool_name: "Read",
            tool_input: { file_path: filePath },
            session_id: input.sessionID,
            cwd: projectRoot,
          },
          projectRoot,
          env,
          BASH_HOOK_TIMEOUT_MS,
        )
        return
      }

      if (tool === "task") {
        const metadata = (output && output.metadata) || {}
        const childID =
          metadata.sessionID ??
          metadata.sessionId ??
          metadata.subagentSessionID ??
          metadata.childSessionID ??
          metadata.session_id ??
          metadata.subagent_session_id
        const callID = String(input.callID ?? "")
        if (!childID || !callID) return
        const task = takeTask(String(input.sessionID ?? ""), callID)
        if (task) {
          childSessions.set(String(childID), {
            agent: task.agent,
            parentID: input.sessionID,
          })
        }
      }
    },

    "chat.message": async (input: any, output: any) => {
      const sessionID = input.sessionID
      // 门禁自动续跑消息不得清除 Stop 阻断标记。
      if (autoContinuePending.has(sessionID)) {
        autoContinuePending.delete(sessionID)
        return
      }
      if ((output?.parts || []).some((part: any) => part?.synthetic === true)) {
        return
      }
      stopBlockedOnce.delete(sessionID)
    },

    event: async ({ event }: any) => {
      if (!event) return
      try {
        if (event.type === "session.created") {
          const info = event.properties?.info
          if (info?.parentID && !childSessions.has(info.id)) {
            const task = takeTask(String(info.parentID))
            if (task) {
              childSessions.set(info.id, { agent: task.agent, parentID: info.parentID })
            }
          }
          return
        }

        if (event.type === "session.deleted") {
          const info = event.properties?.info
          if (info?.id) childSessions.delete(info.id)
          return
        }

        if (event.type !== "session.idle") return
        const sessionID = event.properties?.sessionID
        if (!sessionID) return

        const child = childSessions.get(sessionID)
        if (child) {
          await auditChild(sessionID, child.agent, child.parentID)
          return
        }

        // 主会话 Stop 门禁：只拦截一次，避免无限循环
        if (disabled() || stopBlockedOnce.has(sessionID)) return
        const result = runHook(
          hooksDir,
          "loop-stop.sh",
          { session_id: sessionID, cwd: projectRoot },
          projectRoot,
          env,
          HOOK_TIMEOUT_MS,
        )
        if (result.status === 2) {
          stopBlockedOnce.add(sessionID)
          await continueSession(sessionID, result.stderr || "Stop hook blocked")
        }
      } catch {
      }
    },
  }
}
