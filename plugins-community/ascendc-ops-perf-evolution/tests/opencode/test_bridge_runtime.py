#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
"""OpenCode 桥接真实载荷：after args、按父会话隔离 Task、自动续跑不清除 Stop 门禁。"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
BRIDGE = PLUGIN_ROOT / "opencode" / "plugin" / "cannbot-gate.ts"

NODE = r"""
import { CannbotGate } from "__BRIDGE__"
const project = process.argv[2]
const prompts = []
const messagesBySession = {
  A1: [{ info: { role: "assistant", id: "A1-1" }, parts: [{ type: "text", text: "A1" }] }],
  B1: [{ info: { role: "assistant", id: "B1-1" }, parts: [{ type: "text", text: "B1" }] }],
  C1: [{ info: { role: "assistant", id: "C1-1" }, parts: [{ type: "text", text: "C1" }] }],
  D1: [{ info: { role: "assistant", id: "D1-1" }, parts: [{ type: "text", text: "D1" }] }],
}
const client = {
  session: {
    prompt: async (a) => { prompts.push(a.path.id); return {} },
    messages: async ({ path }) => ({ data: messagesBySession[path.id] || [] }),
  },
}
const fail = (m) => { console.error("ASSERT: " + m); process.exit(1) }
const hooks = await CannbotGate({ directory: project, client })
const idle = (id) => hooks.event({ event: { type: "session.idle", properties: { sessionID: id } } })
const created = (id, parentID) => hooks.event({ event: { type: "session.created", properties: { info: { id, parentID } } } })
const task = (sessionID, agent, callID = "") => hooks["tool.execute.before"]({ tool: "task", sessionID, callID }, { args: { subagent_type: agent } })
const after = (sessionID, callID, childID) => hooks["tool.execute.after"]({ tool: "task", sessionID, callID }, { metadata: { sessionID: childID } })

await hooks["tool.execute.after"]({ tool: "read", sessionID: "s1", args: {} }, { args: { file_path: "/tmp/card.md" } })
await task("A", "lingxi-partial"); await task("B", "ops-partial")
await created("B1", "B"); await created("A1", "A")
await idle("A1"); await idle("B1")
// 同一父会话多个 Task：session.created 与 after 交错，不能重复出队。
await task("P", "lingxi-partial", "callA"); await task("P", "evo-reviewer", "callB")
await created("C1", "P"); await after("P", "callA", "C1")
await created("D1", "P"); await after("P", "callB", "D1")
await idle("C1"); await idle("D1")
// task_id 续跑：同一子会话新增消息后应再次审计。
messagesBySession.C1.push({ info: { role: "assistant", id: "C1-2" }, parts: [{ type: "text", text: "C1 second" }] })
await idle("C1")
await idle("s1")
if (prompts.length !== 1) fail("first stop")
await hooks["chat.message"]({ sessionID: "s1" }, { parts: [{ type: "text", text: "auto", synthetic: true }] })
await idle("s1")
if (prompts.length !== 1) fail("auto prompt reset")
await hooks["chat.message"]({ sessionID: "s1" }, { parts: [{ type: "text", text: "real" }] })
await idle("s1")
if (prompts.length !== 2) fail("real user reset")
console.log("PROMPTS=" + prompts.length)
"""


class BridgeRuntimeTest(unittest.TestCase):
    def test_real_payloads(self):
        tmp = tempfile.TemporaryDirectory(prefix="ascendc-bridge-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        project = root / "project"
        hooks = project / ".opencode" / "hooks"
        hooks.mkdir(parents=True)
        scripts = {
            "loop-stop.sh": 'if [ "${STOP_RC:-0}" = 2 ]; then echo stop >&2; exit 2; fi\n',
            "loop-bash-safety.sh": "exit 0\n",
            "knowledge-card-use.sh": 'cat > "$READ_LOG"\n',
            "loop-subagent-stop.sh": 'cat >> "$SUBAGENT_LOG"\n',
        }
        for name, body in scripts.items():
            path = hooks / name
            path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
            path.chmod(0o755)

        node = self._node()
        script = root / "test.mjs"
        script.write_text(NODE.replace("__BRIDGE__", str(BRIDGE)), encoding="utf-8")
        read_log, subagent_log = root / "read.log", root / "subagent.log"
        env = {
            **os.environ,
            "STOP_RC": "2",
            "READ_LOG": str(read_log),
            "SUBAGENT_LOG": str(subagent_log),
        }
        proc = subprocess.run(
            [node, "--experimental-strip-types", str(script), str(project)],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        self.assertIn("PROMPTS=2", proc.stdout)
        self.assertIn("/tmp/card.md", read_log.read_text(encoding="utf-8"))
        audit = subagent_log.read_text(encoding="utf-8").replace(" ", "")
        self.assertIn('"agent_type":"lingxi-partial"', audit)
        self.assertIn('"agent_type":"ops-partial"', audit)
        self.assertIn('"agent_type":"evo-reviewer"', audit)
        self.assertIn("A1", audit)
        self.assertIn("B1", audit)
        self.assertIn("C1", audit)
        self.assertIn("D1", audit)
        # 同一子会话续跑后应产生第二次审计
        self.assertGreaterEqual(audit.count("C1"), 2)

    def _node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node unavailable")
        if subprocess.run(
            [node, "--experimental-strip-types", "--check", str(BRIDGE)]
        ).returncode:
            self.skipTest("node --experimental-strip-types unavailable")
        return node


if __name__ == "__main__":
    unittest.main(verbosity=2)
