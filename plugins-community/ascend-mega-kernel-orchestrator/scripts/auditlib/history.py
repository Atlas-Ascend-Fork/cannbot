# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Project OpenCode 2 session exports into a public, run-scoped transcript."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import re

_MESSAGES = {
    "user",
    "assistant",
    "skill",
    "compaction",
    "synthetic",
    "system",
    "shell",
    "idle",
    "agent-switched",
    "model-switched",
    "location-switched",
    "agent.selected",
}

# Defense in depth only. These archives can contain sensitive prompts and source code.
_MASK = "[REDACTED]"
_SECRET = r"(?:(?:api|access|secret|private)[_-]?key|token|secret|password|passwd|authorization|cookie|credential)"
_KEY = re.compile(_SECRET + "$", re.I)
_ASSIGN = re.compile(
    r"""(?i)((?:\b(?:[\w.-]{1,80}[_-])?""" + _SECRET + r"""["']?\s*[:=]\s*|"""
    r"""--""" + _SECRET + r"""\s+)(?:(?:bearer|basic)\s+)?)"""
    r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;&"']+)"""
)
_PEM = re.compile(
    r"-----BEGIN [^\n]*?PRIVATE KEY-----.*?(?:-----END [^\n]*?PRIVATE KEY-----|$)", re.S
)
_TOKEN = re.compile(r"\b(?:sk-[\w-]{12,}|gh[pousr]_\w{12,}|github_pat_\w{12,})")
_HEADERS = re.compile(r"""(?i)(\b(?:bearer|basic)\s+)[^\s,;&"']+""")
_USERINFO = re.compile(r"(?i)(https?://)[^\s/@]+@")
_PRIVATE = {
    "native",
    "credentialid",
    "provideroptions",
    "providermetadata",
    "thinking",
    "reasoning",
    "reasoning_content",
    "reasoningcontent",
    "redacted_thinking",
    "encrypted_content",
}


def valid_session(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"ses_[A-Za-z0-9_-]{1,128}", value)
    )


def redact(value):
    """Strip nonpublic model fields, mask common credentials, keep numeric token usage."""
    if isinstance(value, dict):
        if str(value.get("type")).lower() in _PRIVATE:
            return {}
        return {
            k: _MASK if _KEY.search(k) else redact(v)
            for k, v in value.items()
            if k.lower() not in _PRIVATE or (k == "reasoning" and isinstance(v, int))
        }
    if isinstance(value, list):
        return [
            redact(v)
            for v in value
            if not isinstance(v, dict) or str(v.get("type")).lower() not in _PRIVATE
        ]
    if isinstance(value, str):
        value = _PEM.sub(_MASK, value)
        value = _USERINFO.sub(r"\1" + _MASK + "@", value)
        value = _ASSIGN.sub(r"\1" + _MASK, value)
        return _TOKEN.sub(_MASK, _HEADERS.sub(r"\1" + _MASK, value))
    return value


def _obj(value):
    return value if isinstance(value, dict) else {}


# These are references in the dispatch input only. Never open them or use
# them for session attribution, candidate selection or a validation outcome.
_REF = re.compile(
    r"(?<![A-Za-z0-9_.-])(?:docs/(?:SPEC\.md|DESIGN\.(?:md|html)|REPORT\.md|assets/[\w-]+/plan\.json)"
    r"|work/(?:progress\.md|probes/[\w-]+/[\w-]+/(?:request|result)\.md"
    r"|spec/[\w-]+_(?:decisions|check)\.md|env-check/platform_notes\.md"
    r"|development/[\w-]+/(?:[\w-]+/)?(?:(?:result|impl_notes)\.md|schedule_feedback\.json)"
    r"|validation/[\w-]+/validation\.md))(?![A-Za-z0-9_/-]|\.[\w])"
)


def _dispatch(sid, msg, part, state):
    # OpenCode CLI nests tool metadata one level deeper than a session export.
    meta = _obj(state.get("metadata"))
    ids = {
        m.get("sessionID")
        for m in (meta, _obj(meta.get("metadata")))
        if valid_session(m.get("sessionID"))
    }
    child = ids.pop() if len(ids) == 1 else None
    at = _obj(part.get("time")).get("created") or _obj(msg.get("time")).get("created")
    args = _obj(state.get("input"))
    event = dict(
        event="dispatch",
        session=sid,
        time=at,
        message=msg["id"],
        call=part.get("id"),
        child=child,
        role=args.get("agent"),
        status=state.get("status"),
    )
    prompt = args.get("prompt")
    if isinstance(prompt, str):
        refs = list(dict.fromkeys(_REF.findall(prompt)))
        if refs:
            event["refs"] = refs
    return event


def _project_parts(public, counts, events, sid, msg):
    content = public["content"]
    public["content"] = []
    for item in content:
        part = _obj(item)
        if part.get("type") not in ("text", "tool"):
            counts["invalid_messages"] += 1
            continue
        public["content"].append(part)
        if part.get("type") != "tool":
            continue
        state = _obj(part.get("state"))
        if state.get("status") not in ("completed", "error"):
            counts["unfinished_tools"] += 1
        if state.get("truncated") or _obj(state.get("metadata")).get("truncated"):
            counts["truncated_messages"] += 1
        if part.get("name") == "subagent":
            events.append(_dispatch(sid, msg, part, state))


def _project(sid, rows, counts, *, scoped=False):
    """A public message remains one record, including tool results and failure state."""
    records, events = {}, []
    for row in rows:
        msg = _obj(row)
        mid = msg.get("id")
        invalid_id = not isinstance(mid, str) or not mid
        if (
            invalid_id
            or msg.get("sessionID", sid) != sid
            or str(msg.get("type")) not in _MESSAGES
        ):
            counts["invalid_messages"] += 1
            continue
        if scoped and msg["type"] == "synthetic":
            source = _obj(msg.get("metadata"))
            # A previous task's background result can arrive in this turn.
            if source.get("source") == "subagent" and not any(
                event["child"] and event["child"] == source.get("childID")
                for event in events
            ):
                counts["scope_gaps"] += 1
                continue
        if scoped and msg["type"] == "compaction":
            # Summaries may embed the entire history before this turn.
            msg = dict(id=mid, type="compaction", time=msg.get("time"))
        public = redact(msg)
        if mid in records:
            if records[mid] != public:
                counts["invalid_messages"] += 1
            continue
        records[mid] = public
        if msg.get("type") == "shell" and msg.get("status") == "running":
            counts["unfinished_tools"] += 1
        if msg.get("type") != "assistant":
            continue
        if not isinstance(public.get("content"), list):
            counts["invalid_messages"] += 1
            continue
        _project_parts(public, counts, events, sid, msg)

    return list(records.values()), events


def _created(row):
    stamp = _obj(_obj(row).get("time")).get("created")
    return stamp if type(stamp) is int and stamp >= 0 else None


def _turn(sid, rows, start_message):
    # Export order defines the exact root boundary, even when two messages
    # share a millisecond. Never search for a command string in the transcript.
    positions = [
        i for i, row in enumerate(rows) if _obj(row).get("id") == start_message
    ]
    if len(positions) != 1:
        return [], None, None
    start = positions[0]
    if rows[start].get("type") != "user" or rows[start].get("sessionID", sid) != sid:
        return [], None, None
    stop = next(
        (i for i in range(start + 1, len(rows)) if _obj(rows[i]).get("type") == "user"),
        len(rows),
    )
    end = _created(rows[stop]) if stop < len(rows) else float("inf")
    return rows[start:stop], _created(rows[start]), end


def _child_turn(sid, rows, starts, end, counts):
    # A previous delegation may still be producing output when /audit starts.
    # Only admit rows after an in-window user message in this child session.
    selected = []
    lower = min(starts)
    previous = lower - 1
    entered = False
    for row in rows:
        stamp = _created(row)
        if stamp is None or row.get("sessionID", sid) != sid:
            counts["scope_gaps"] += 1
            entered = False
            continue
        if stamp >= end:
            break
        if stamp < lower:
            entered = False
            continue
        if row.get("type") == "user":
            # Each prompt needs a fresh delegation, even before the root is reused.
            if not any(previous < start <= stamp for start in starts):
                counts["scope_gaps"] += 1
                break
            previous = stamp
            entered = True
        if entered:
            selected.append(row)
    return selected


def _turn_info(meta, rows):
    # Host-level totals, last outcome and model can refer to other tasks.
    info = {k: meta[k] for k in ("id", "projectID", "parentID") if k in meta}
    info["time"] = {"created": _created(rows[0])}
    if _obj(rows[-1]).get("type") == "idle":
        info["outcome"] = rows[-1].get("outcome")
        info["time"]["idle"] = _created(rows[-1])
    assistants = [row for row in rows if _obj(row).get("type") == "assistant"]
    if assistants:
        info.update(
            {k: assistants[-1][k] for k in ("model", "agent") if k in assistants[-1]}
        )
        info["tokens"] = {}
        for name in ("input", "output"):
            values = [_obj(row.get("tokens")).get(name) for row in assistants]
            if all(type(v) is int for v in values):
                info["tokens"][name] = sum(values)
    return info


def collect(roots, export, *, observed=None, start_message=None):
    """Traverse only dispatches and observed children under explicitly bound roots.

    Host events supplement missing dispatch metadata. Neither prompt text, tool
    output nor arbitrary IDs outside this graph can select sessions for export.
    """
    # Each export starts a standalone OpenCode process. Overlap sibling reads
    # during shutdown, but retain traversal order and keep all writes serial.
    with ThreadPoolExecutor(max_workers=3) as pool:
        return _collect(roots, export, observed, start_message, pool)


class _HistoryCollector:
    def __init__(self, roots, export, observed, start_message, pool):
        self.roots = roots
        self.export = export
        self.observed = observed
        self.start_message = start_message
        self.pool = pool
        self.roots = list(dict.fromkeys(self.roots))
        if not self.roots or not all(map(valid_session, self.roots)):
            raise ValueError("expected explicit OpenCode root session IDs")
        self.scoped = self.start_message is not None
        invalid_start = (
            not isinstance(self.start_message, str) or not self.start_message
        )
        if self.scoped and (len(self.roots) != 1 or invalid_start):
            raise ValueError("a scoped run needs one root and one message ID")
        self.starts = defaultdict(list)
        self.lower = self.end = None
        self.children = defaultdict(set)
        for child, parent in (self.observed or {}).items():
            if valid_session(child) and valid_session(parent):
                self.children[parent].add(child)

        self.queue = deque((root, None) for root in self.roots)
        self.parents = dict.fromkeys(self.roots)
        self.info, self.sessions, self.events = {}, {}, []
        self.counts = dict(
            invalid_messages=0,
            unfinished_tools=0,
            truncated_messages=0,
            unresolved_dispatches=0,
            empty_sessions=0,
        )
        if self.scoped:
            self.counts["scope_gaps"] = 0
        self.conflicts, self.dispatched, self.active = set(), set(), set()

    def run(self):
        while self.queue:
            self.collect_session(*self.queue.popleft())
        return self.result()

    def collect_session(self, sid, pending):
        parent = self.parents[sid]
        if sid in self.conflicts or (parent is not None and parent not in self.info):
            return
        try:
            data = _obj(pending.result() if pending else self.export(sid))
        except Exception:
            # Do not publish possibly sensitive CLI error messages.
            return
        meta, rows = _obj(data.get("info")), data.get("messages")
        if not meta or not isinstance(rows, list):
            return
        wrong_parent = (
            meta.get("parentID") != parent
            or (self.observed or {}).get(sid, parent) != parent
        )
        wrong_project = parent and meta.get("projectID") != self.info[parent].get(
            "projectID"
        )
        if meta.get("id") != sid or wrong_parent or wrong_project:
            self.conflicts.add(sid)
            return

        if self.scoped:
            if parent is None:
                rows, self.lower, self.end = _turn(sid, rows, self.start_message)
            else:
                rows = _child_turn(sid, rows, self.starts[sid], self.end, self.counts)
            if not rows:
                self.counts["scope_gaps"] += 1
                return
            meta = _turn_info(meta, rows)
        self.record_metadata(sid, meta)
        self.sessions[sid], calls = _project(sid, rows, self.counts, scoped=self.scoped)
        if not self.sessions[sid]:
            self.counts["empty_sessions"] += 1
        self.record_dispatches(calls, sid)
        self.enqueue_children(sid)

    def record_metadata(self, sid, meta):
        # Absence of outcome alone is not a reliable indication of live execution.
        times = _obj(meta.get("time"))
        busy = times.get("busy") and not times.get("idle")
        if not meta.get("outcome") and (
            meta.get("status") in ("busy", "running", "active") or busy
        ):
            self.active.add(sid)
        fields = (
            "id",
            "projectID",
            "parentID",
            "agent",
            "model",
            "time",
            "tokens",
            "cost",
            "outcome",
        )
        self.info[sid] = redact({k: meta[k] for k in fields if k in meta})

    def record_dispatches(self, calls, sid):
        for event in calls:
            child = event["child"]
            event["reused"] = child in self.dispatched
            if child:
                self.dispatched.add(child)
                within_turn = (
                    self.scoped and self.lower is not None and self.end is not None
                )
                if (
                    within_turn
                    and type(event["time"]) is int
                    and self.lower <= event["time"] < self.end
                ):
                    self.starts[child].append(event["time"])
                self.children[sid].add(child)
            else:
                self.counts["unresolved_dispatches"] += 1
            self.events.append(event)

    def enqueue_children(self, sid):
        for child in sorted(self.children[sid]):
            if child in self.parents:
                if self.parents[child] != sid:
                    self.conflicts.add(child)
            else:
                self.parents[child] = sid
                if self.scoped and not self.starts[child]:
                    self.counts["scope_gaps"] += 1
                    continue
                self.queue.append((child, self.pool.submit(self.export, child)))

    def result(self):
        # A contradictory dispatch can arrive after the first branch was visited.
        # Traverse in discovery order so quarantining a parent isolates its subtree.
        for sid, parent in self.parents.items():
            if sid in self.conflicts or (
                parent is not None and parent not in self.info
            ):
                self.info.pop(sid, None)
                self.sessions.pop(sid, None)
        missing = sorted(self.parents.keys() - self.info.keys())
        status = (
            "partial"
            if self.active or missing or any(self.counts.values())
            else "complete"
        )
        coverage = dict(
            status=status if self.info else "unknown",
            root_sessions=len(self.roots),
            expected_child_sessions=len(self.parents) - len(self.roots),
            archived_child_sessions=len(self.info.keys() - set(self.roots)),
            missing_sessions=missing,
            binding_conflicts=sorted(self.conflicts),
            active_sessions=sorted(self.active & self.info.keys()),
            unknown_outcome_sessions=sorted(
                sid for sid, meta in self.info.items() if not meta.get("outcome")
            ),
            **self.counts,
        )
        return dict(
            sessions=self.sessions,
            info=self.info,
            coverage=coverage,
            events=[event for event in self.events if event["session"] in self.info],
        )


def _collect(roots, export, observed, start_message, pool):
    return _HistoryCollector(roots, export, observed, start_message, pool).run()
