#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""PostToolUse(Read) hook: record a knowledge-card read as a card_use event.

The evolution loop's ① record step used to depend on the agent remembering to
call ``knowledge_eval.py record-use``.  In the 79/88 sessions that never
happened, so the recall report could not distinguish "the agent never read a
card" from "nobody logged the read".  This hook logs every Read whose path is
inside the knowledge bundle, using the same JSONL schema as
``knowledge_events.make_card_use_event``.

Fail-open: any missing env / malformed payload / I/O error exits 0 so a
bookkeeping hook can never block the evolution agent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time

CARD_PATTERNS = (
    (re.compile(r"/cards/([padr])(\d+)[a-z0-9_]*\.md$", re.IGNORECASE),
     lambda m: f"{m.group(1).upper()}{int(m.group(2))}"),
    (re.compile(r"/runbooks/performance/([padr])(\d+)[a-z0-9_]*\.md$", re.IGNORECASE),
     lambda m: f"{m.group(1).upper()}{int(m.group(2))}"),
    (re.compile(r"/discovered/disc_x(\d+)\.md$", re.IGNORECASE),
     lambda m: f"X{int(m.group(1))}"),
    (re.compile(r"/failure_patterns/f(\d+)[a-z0-9_]*\.md$", re.IGNORECASE),
     lambda m: f"F{int(m.group(1))}"),
)


def card_key(path: str) -> str | None:
    for pattern, build in CARD_PATTERNS:
        match = pattern.search(path)
        if match:
            return build(match)
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001 - fail-open hook, never block the agent
        return 0
    if not isinstance(payload, dict):
        return 0
    tool_input = payload.get("tool_input") or {}
    path = tool_input.get("file_path") or tool_input.get("path") or ""
    if not isinstance(path, str) or not path:
        return 0
    key = card_key(path)
    if not key:
        return 0
    log_path = os.environ.get("CANNBOT_KNOWLEDGE_EVENT_LOG")
    if not log_path:
        return 0
    try:
        with open(path, "rb") as stream:
            digest = hashlib.sha256(stream.read()).hexdigest()
    except OSError:
        digest = None
    event = {
        "event": "card_use",
        "schema_version": "lingxi-knowledge-event.v1",
        "query_id": None,
        "card": path,
        "card_sha256": digest,
        "strategy_id": key,
        "action": "read",
        "reason": "hook:Read",
        "tool": "Read",
        "ts": time.time(),
        "session_id": os.environ.get("CANNBOT_SESSION_ID"),
        "round": os.environ.get("CANNBOT_EVO_ROUND"),
        "variant": os.environ.get("CANNBOT_EVO_VARIANT"),
        "agent_role": os.environ.get("CANNBOT_AGENT_ROLE") or "hook",
    }
    try:
        os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
