# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Render an offline review from local evidence. Never add transcript text to agent prompts."""

from datetime import datetime, timezone
from html import escape
from urllib.parse import quote

from .store import lines


def display(value):
    return (
        escape(str(value or "—"))
        .replace("|", "&#124;")
        .replace("\n", " ")
        .replace("`", "&#96;")
    )


def instant(value):
    if isinstance(value, dict):
        value = value.get("created")
    if not isinstance(value, (int, float)) or not 0 < value < 253402300800000:
        return "—"
    return datetime.fromtimestamp(value / 1000, timezone.utc).isoformat(
        timespec="seconds"
    )


def duration(info):
    times = info.get("time") or {}
    start, end = times.get("created"), times.get("idle")
    if isinstance(start, int) and isinstance(end, int) and end >= start:
        return f"{(end - start) / 1000:.2f}"
    return "—"


def _tool_counts(sessions, sid):
    tools = errors = 0
    for row in lines(sessions / (sid + ".jsonl")):
        for part in row.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool":
                tools += 1
                errors += (part.get("state") or {}).get("status") in (
                    "error",
                    "failed",
                )
    return tools, errors


def _session_table(events, meta, sessions, table):
    roles = {e.get("child"): e.get("role") for e in events if e["event"] == "dispatch"}
    for sid, info in meta.get("sessions", {}).items():
        role = (
            "Coordinator"
            if sid in meta["root_sessions"]
            else info.get("agent") or roles.get(sid)
        )
        tok = info.get("tokens") or {}
        tools, errors = _tool_counts(sessions, sid)

        model = info.get("model") or {}
        name = model.get("id") if isinstance(model, dict) else model
        table.append(
            f"| {display(role)} | [{sid}](sessions/{sid}.jsonl) | {display(name)} "
            f"| {display(info.get('outcome'))} | {duration(info)} "
            f"| {info['records']} | {tools} | {errors} | {tok.get('input', '—')} / {tok.get('output', '—')} |"
        )


def _event_table(table, events):
    table.extend(
        [
            "",
            "## 委派与交接",
            "",
            "下表按观测时间排列。文件变化的时间为首次观察时间，委派完成只表明任务已派发。",
            "",
            "| 时间 | 事件 | 对象 | 证据 |",
            "|---|---|---|---|",
        ]
    )
    for event in events:
        kind = event["event"]
        if kind == "dispatch":
            target = display(event.get("role")) + (
                "（原会话）" if event.get("reused") else ""
            )
            ref = f"{event['session']} → {display(event.get('child'))} · {display(event.get('status'))}"
            if event.get("refs"):
                ref += " · 委派引用 " + display("、".join(event["refs"]))
        elif "path" in event:
            target = display(event["path"])
            ref = display((event.get("sha256") or "")[:12])
            if event.get("snapshot"):
                ref = f"[{ref}]({quote(event['snapshot'])})"
        elif any(
            word in kind for word in ("interrupt", "failed", "retry", "compaction")
        ):
            target, ref = event.get("session", "—"), "宿主事件"
        else:
            continue
        table.append(
            f"| {instant(event.get('time'))} | {display(kind)} | {target} | {ref} |"
        )


def release_label(meta):
    for component in ("orchestrator", "harness", "generator"):
        if component in meta:
            return f"{component.capitalize()} {display(meta[component])}"
    return "Orchestrator " + display(None)


def review(meta, coverage, events, sessions):
    # Historical manifests identify the release under its original name.
    release = release_label(meta)
    table = [
        "# 生成复盘 · " + display(meta["operator"]),
        "",
        f"运行 `{meta['run_id']}`　{release}　{display(meta['host'])}",
        f"归档窗口 {instant(meta['started_at'])} 至 {instant(meta['ended_at'])}。时间均为 UTC。",
        f"CANNBot DSL {display(meta.get('cannbot_dsl'))}　"
        + "　".join(f"{k} {display(v)}" for k, v in meta["skills"].items()),
        "",
        "## 记录范围",
        "",
        *(
            [
                f"于 {instant(meta['reconciled_at'])} 补录原请求的会话历史，文件快照仍取自原运行。"
            ]
            if meta.get("reconciled_at")
            else []
        ),
        f"**{coverage['status']}**　已归档子会话 {coverage['archived_child_sessions']} / "
        f"{coverage['expected_child_sessions']}，现场事件 {coverage['live_events']} 条。",
        f"缺少结束状态的会话 {len(coverage['unknown_outcome_sessions'])} 个，"
        f"未结束的工具调用 {coverage['unfinished_tools']} 次，工具返回截断 {coverage['truncated_messages']} 次。",
        "覆盖率仅反映已绑定的宿主历史。模型陈述、工具返回与本地文件观测分开记录，独立验收以对应候选的判定和实测证据为准。",
        "",
        "[覆盖详情](coverage.json) · [环境及会话摘要](manifest.json) · [时间线原始数据](events.jsonl)",
        "",
        "## 会话与工具",
        "",
        "时长为宿主创建到最近空闲的秒数，含等待。并发及父子会话的时间有重叠，不能直接相加。",
        "",
        "| 角色 | 会话 | 模型 | 宿主结果 | 时长 (s) | 消息 | 工具 | 工具错误 | 输入 / 输出 token |",
        "|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    _session_table(events, meta, sessions, table)

    _event_table(table, events)

    return "\n".join(table) + "\n"
