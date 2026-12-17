// Copyright (c) 2026 CANNBot contributors
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.
// OpenCode 2. Journal metadata only. Python exports the confirmed turn and its descendants.
import { Plugin } from "@opencode/plugin"
import { spawn } from "node:child_process"
import { randomUUID } from "node:crypto"
import { existsSync, lstatSync, readFileSync, readdirSync, realpathSync, renameSync, unlinkSync, writeFileSync } from "node:fs"
import { join, relative, resolve } from "node:path"

const types = [
  "session.created", "session.deleted", "session.inbox.delivered", "session.agent.selected",
  "session.execution.started", "session.execution.succeeded", "session.execution.failed",
  "session.execution.interrupted", "session.idle", "session.retry.scheduled", "session.step.failed",
  "session.tool.input.started", "session.tool.called", "session.tool.success", "session.tool.failed",
  "session.shell.started", "session.shell.ended", "session.skill.activated",
  "session.compaction.started", "session.compaction.ended", "session.compaction.failed",
]
const sessionID = /^ses_[a-zA-Z0-9_-]{1,128}$/
const messageID = /^msg_[a-zA-Z0-9_-]{1,128}$/
const trigger = /^\/audit(?:\s+|$)/
type Binding = { root: string; run: string; operator: string }
type Entry = { event: string; session: string; parent: string | null; time: number; id?: string; role?: string }
type Batch = { binding: Binding; events: Entry[]; auto?: boolean; settle?: boolean }
type Turn = { root: string; run: string; operator?: string; entries: Entry[]; dirty: boolean;
              timer?: ReturnType<typeof setTimeout>; lastSync: number }

function observe(cwd: string, script: string, { binding, events, auto, settle }: Batch, recovering: boolean) {
  return new Promise<void>((ok, reject) => {
    const args = ["-B", script, auto ? "record" : "observe", "--operator", binding.operator,
      "--run", binding.run, "--session", binding.root]
    if (settle) args.push("--settle")
    if (recovering) args.push("--recover")
    const child = spawn("python3", args, { cwd, detached: true, stdio: ["pipe", "ignore", "ignore"],
      timeout: settle ? 120000 : 15000 })
    child.on("error", reject)
    child.on("close", code => code === 0 ? ok() : reject())
    child.stdin.on("error", reject)
    child.stdin.end(JSON.stringify(events))
  })
}

// Attribute only successful writes to a canonical handoff. No path matching in prose.
function operatorFor(cwd: string, path: unknown) {
  if (typeof path !== "string") return
  const file = resolve(cwd, path)
  const match = /^(ops\/[^/]+)\/(?:work\/progress\.md|docs\/(?:SPEC|DESIGN)\.md)$/.exec(relative(cwd, file))
  if (match && lstatSync(file, { throwIfNoEntry: false })?.isFile() && realpathSync(file) === file) return match[1]
}

export default Plugin.define({
  id: "ascend-mega-kernel-audit",
  async setup(ctx: any) {
    if (process.env.CANNBOT_MK_ARCHIVE_READER === "1") return
    const cwd = ctx.location.directory
    const state = join(cwd, ".cannbot", "mega-kernel-audit")
    const script = join(cwd, ".cannbot", "plugins", "ascend-mega-kernel-orchestrator", "scripts", "audit.py")
    const controller = new AbortController()
    const pending = new Map<string, Batch>()
    const parents = new Map<string, string | null>()
    const admissions = new Map<string, { session: string; enabled: boolean; started?: Entry }>()
    const turns = new Map<string, Turn>()
    const writes = new Map<string, { path?: string; before?: string }>()
    const blocked = new Set<string>()
    let timer: ReturnType<typeof setTimeout> | undefined
    let writer = Promise.resolve()
    let failure = ""

    function save(file: string, data: unknown) {
      const tmp = join(state, randomUUID() + ".tmp")
      writeFileSync(tmp, JSON.stringify(data) + "\n", { flag: "wx", mode: 0o600 })
      renameSync(tmp, file)
    }

    function health(phase: string, error?: string) {
      failure ||= error || ""
      try {
        if (realpathSync(state) === state) save(join(state, "health.json"),
          { phase: failure ? "failed" : phase, time: Date.now(), error: failure || undefined })
      } catch { /* Read-only projects must remain usable. */ }
    }

    function active(root: string): Binding | undefined {
      const file = join(state, root + ".json")
      if (!lstatSync(file, { throwIfNoEntry: false })?.isFile()) return
      const b = JSON.parse(readFileSync(file, "utf8"))
      if (b.root === root && typeof b.run === "string" && typeof b.operator === "string") return b
      throw new Error("invalid binding")
    }

    function enqueue(batch: Batch, journal?: string) {
      const root = batch.binding.root
      const file = journal ?? join(state, "pending." + (batch.auto ? "auto." + process.pid + "." : "")
        + root + "." + randomUUID() + ".json")
      try {
        if (!journal) save(file, batch)
      } catch { health("failed", "journal"); return }
      writer = writer.then(async () => {
        if (batch.auto && blocked.has(batch.binding.run)) {
          unlinkSync(file)
          return
        }
        try { await observe(cwd, script, batch, journal !== undefined) }
        catch { await observe(cwd, script, batch, journal !== undefined) }
        if (batch.auto) {
          // Preserve an unfinished turn even if every event was acknowledged before a crash.
          const resume = join(state, "resume." + process.pid + "." + batch.binding.run + ".json")
          if (!batch.settle && !blocked.has(batch.binding.run)) save(resume, {binding: batch.binding, auto: true, events: []})
          else if (existsSync(resume)) unlinkSync(resume)
        }
        unlinkSync(file)
      }).catch(() => health("failed", "observe"))
    }

    function recover() {
      for (const name of readdirSync(state)) {
        const job = /^(?:pending\.auto|resume)\.(\d+)\..+\.json$/.exec(name)
        if (!job) continue
        // Another OpenCode process in the same project may still own this journal.
        try { process.kill(Number(job[1]), 0); continue }
        catch (error: any) { if (error.code !== "ESRCH") continue }
        try {
          const file = join(state, name)
          if (!lstatSync(file).isFile()) continue
          const batch = JSON.parse(readFileSync(file, "utf8"))
          const b = batch.binding
          if (!batch.auto || !messageID.test(b.run) || !sessionID.test(b.root) ||
              !/^ops\/[^/]+$/.test(b.operator) || !Array.isArray(batch.events)) throw new Error("bad journal")
          enqueue({binding: b, auto: true, events: batch.events, settle: true}, file)
        } catch { health("failed", "recovery") }
      }
    }

    function flush(turn: Turn, settle: boolean) {
      if (!turn.operator || !turn.dirty) return
      if (!settle && !turn.entries.length) return
      const { root, run, operator } = turn
      enqueue({ binding: {root, run, operator}, events: turn.entries.splice(0), auto: true, settle })
      if (settle) {
        turn.dirty = false
        turn.lastSync = Date.now()
      }
    }

    function drain() {
      clearTimeout(timer)
      timer = undefined
      for (const batch of pending.values()) {
        const b = active(batch.binding.root)
        if (b && b.run === batch.binding.run && b.operator === batch.binding.operator) enqueue(batch)
      }
      pending.clear()
      for (const turn of turns.values()) flush(turn, false)
    }

    function close(turn: Turn) {
      clearTimeout(turn.timer)
      if (!turn.operator) health("failed", "operator-unconfirmed")
      else flush(turn, true)
      turns.delete(turn.root)
    }

    function stamp(path: string) {
      const stat = lstatSync(path, { throwIfNoEntry: false })
      return stat ? [stat.ino, stat.size, stat.ctimeMs].join(":") : "missing"
    }

    async function registerCommand() {
      const commands = (await ctx.command.list()).data
      if (commands.some((c: any) => c.name === "audit") ||
          ["commands", "command"].some(d => existsSync(join(cwd, ".opencode", d, "audit.md")))) {
        health("failed", "command-conflict")
        return
      }
      await ctx.session.hook("prompt", async (e: any) => {
        if (!sessionID.test(e.sessionID) || !messageID.test(e.messageID)) return
        const text = e.prompt.text ?? ""
        const prefix = trigger.exec(text)?.[0]
        if (!prefix && !turns.has(e.sessionID) && !admissions.size) return
        const enabled = !!prefix && !!text.slice(prefix.length).trim()
        if (enabled) {
          // Never change a subagent's delegated text, even if it begins with /audit.
          try {
            const info = await ctx.session.get({sessionID: e.sessionID})
            if (info.parentID || info.location?.directory !== cwd) return
          } catch { health("failed", "prompt"); return }
          e.prompt.text = text.slice(prefix!.length)
          e.metadata = { ...e.metadata, megaKernelAudit: true }
        }
        admissions.set(e.messageID, { session: e.sessionID, enabled })
      })
      // Fallback for shell/patch writers. Require a single explicit project path,
      // a change across the same tool call, and the host's success notification.
      await ctx.tool.hook("execute.before", (e: any) => {
        if (!turns.size || !["shell", "apply_patch"].includes(e.tool)) return
        try {
          const input = e.input.command ?? e.input.patchText ?? e.input.patch ?? ""
          const paths = new Set<string>(input.match(/\bops\/[\w.-]+\/(?:work\/progress|docs\/(?:SPEC|DESIGN))\.md\b/g))
          if (paths.size !== 1) return
          const file = resolve(cwd, [...paths][0])
          if (!relative(cwd, file).startsWith("ops/")) return
          writes.set([e.sessionID, e.messageID, e.id].join(":"), {path:file, before:stamp(file)})
        } catch { health("failed", "file-observation") }
      })
      await ctx.command.transform((editor: any) => editor.add({
        name: "audit",
        description: "记录本次昇腾融合算子生成过程，后接任务要求",
        execute: async ({sessionID, prompt, delivery}: any) => {
          if (!prompt.text?.trim()) return
          await ctx.session.prompt({ ...prompt, sessionID, delivery, text: "/audit " + prompt.text })
        },
      }))
    }

    async function collect(e: any) {
      if (!types.includes(e.type) || (e.location && e.location.directory !== cwd)) return
      const session = e.data?.sessionID ?? e.durable?.aggregateID
      if (!sessionID.test(session) || (e.durable?.aggregateID && session !== e.durable.aggregateID)) return
      if (e.type === "session.deleted" && !parents.has(session)) return
      // OpenCode emits execution.started before admitting the user inbox item.
      if (e.type === "session.execution.started") {
        for (const admission of admissions.values()) {
          if (admission.session !== session) continue
          if (admission.enabled) admission.started = {event:e.type, session, parent:null, time:e.created, id:e.id}
          return
        }
      }
      const inbox = e.type === "session.inbox.delivered" ? e.data.inboxID : undefined
      const incoming = admissions.get(inbox)
      if (incoming) admissions.delete(inbox)
      if (!incoming && !turns.size && !readdirSync(state).some(f => sessionID.test(f.slice(0, -5)) && f.endsWith(".json"))) return

      const seen = new Set<string>()
      let root = session
      while (true) {
        if (!sessionID.test(root) || seen.has(root)) throw new Error("invalid ancestry")
        seen.add(root)
        if (!parents.has(root)) {
          const info = await ctx.session.get({ sessionID: root })
          if (info.id !== root || info.location?.directory !== cwd) return
          parents.set(root, info.parentID ?? null)
        }
        const parent = parents.get(root)
        if (parent === null) break
        if (!parent || active(root)) throw new Error("conflicting binding")
        root = parent
      }
      const binding = active(root)
      if (session === root && incoming?.session === root && !binding) {
        const previous = turns.get(root)
        if (previous?.run !== inbox) {
          if (previous) close(previous)
          if (incoming.enabled) turns.set(root, {root, run: inbox, dirty: true, lastSync: Date.now(),
            entries: incoming.started ? [incoming.started] : []})
        }
      }
      const turn = turns.get(root)
      if (!binding && !turn) return
      const key = [session, e.data.assistantMessageID, e.data.id].join(":")
      if (e.type === "session.tool.input.started") {
        if (turn && ["write", "edit"].includes(e.data.name)) writes.set(key, {})
        return
      }
      const call = writes.get(key)
      if (call && e.type === "session.tool.called" && call.before === undefined)
        call.path = e.data.input?.path ?? e.data.input?.filePath
      if (call && (e.type === "session.tool.success" || e.type === "session.tool.failed")) {
        writes.delete(key)
        const changed = call.before === undefined || (call.path && stamp(call.path) !== call.before)
        const op = changed && e.type === "session.tool.success" && operatorFor(cwd, call.path)
        if (op && turn) {
          if (turn.operator && turn.operator !== op) {
            // Stop without exporting a mixed transcript to the first candidate directory.
            clearTimeout(turn.timer)
            turns.delete(root)
            blocked.add(turn.run)
            const resume = join(state, "resume." + process.pid + "." + turn.run + ".json")
            if (existsSync(resume)) unlinkSync(resume)
            health("failed", "operator-conflict")
            return
          }
          turn.operator = op
        }
      }
      const entry: Entry = { event: e.type, session, parent: parents.get(session) ?? null, time: e.created }
      if (typeof e.id === "string" && /^evt_[a-zA-Z0-9_-]+$/.test(e.id)) entry.id = e.id
      if (typeof e.data?.agent === "string" && /^[a-zA-Z0-9_-]+$/.test(e.data.agent)) entry.role = e.data.agent
      const entries = turn?.entries ?? pending.get(root)?.events ?? []
      for (const sid of seen) {
        if (sid !== session && sid !== root && !entries.some(row => row.session === sid))
          entries.push({ event:"session.ancestry", session:sid, parent:parents.get(sid)!, time:e.created })
      }
      entries.push(entry)
      if (turn) {
        turn.dirty = true
        if (e.type === "session.idle" || /^session\.execution\.(succeeded|failed|interrupted)$/.test(e.type)
            || Date.now() - turn.lastSync > 30000 || e.type === "session.compaction.started") {
          clearTimeout(turn.timer)
          turn.timer = setTimeout(() => flush(turn, true), 500)
        }
      } else if (binding) pending.set(root, {binding, events: entries})
      if (entries.length >= 64 || e.type === "session.compaction.started") drain()
      else timer ??= setTimeout(drain, 120)
    }

    try {
      if (realpathSync(state) !== state || !lstatSync(script).isFile()) throw new Error("invalid installation")
    } catch { health("failed", "install"); return }

    try { await registerCommand() } catch { health("failed", "command") }
    try { recover() } catch { health("failed", "recovery") }
    const reader = (async () => {
      try {
        const events = ctx.event.subscribe({ types, signal: controller.signal })
        health("ready")
        for await (const e of events) {
          try { await collect(e) } catch { health("failed", "collect") }
        }
      } finally {
        if (!controller.signal.aborted) health("failed", "subscribe")
      }
    })().catch(() => { /* The stream can reject on normal shutdown. */ })

    return async () => {
      controller.abort()
      await reader
      for (const turn of turns.values()) close(turn)
      drain()
      await writer
      health("stopped")
    }
  },
})
