# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Bind OpenCode attempts, observed card bytes, and built sources to the ledger."""

import json
import re
from pathlib import Path

from evidence import checked, digest


def reference(path):
    return {"path": str(path.resolve()), "sha256": digest(path)}


def read_ref(root, ref):
    return json.loads(checked(root, ref).read_text())


def marker_path(root, attempt):
    return root / f".student-{attempt}.json"


def open_events(path):
    with path.open() as stream:
        for line, raw in enumerate(stream, 1):
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            session = event.get("sessionID")
            if isinstance(session, str) and session:
                yield line, event


def session_ids(path):
    return {event["sessionID"] for _, event in open_events(path)}


def check_launch(model, inputs, row):
    """Require the frozen model and card versions in one launch config."""
    if not model:
        raise ValueError("student launch must use the frozen model and card versions")
    if inputs["model"] != model:
        raise ValueError("student launch must use the frozen model and card versions")
    if inputs["cards"] != row["cards"]:
        raise ValueError("student launch must use the frozen model and card versions")


def parent_entry(ledger, row):
    """Return the frozen parent record one launch must build on."""
    if row["incumbent"] == "baseline":
        return ledger["baseline"]
    return next(
        item for item in ledger["applications"] if item["id"] == row["incumbent"]
    )


def retry_inputs(root, work):
    """Load the retry marker and the previous attempt it continues."""
    retry_file = work / "retry.json"
    retry = json.loads(retry_file.read_text()) if retry_file.exists() else {}
    kind = retry.get("kind", "clean")
    previous = read_ref(root, retry["previous"]) if retry else None
    return retry, kind, previous


def check_replay_inputs(inputs, baseline, kind):
    """Require replays to keep the original task and independent ones the prompt."""
    if not baseline:
        return
    if inputs["task"]["sha256"] != baseline["task"]:
        raise ValueError(
            "replays must use the original task, and independent replays the original prompt"
        )
    if kind == "guided":
        return
    if inputs["prompt"]["sha256"] != baseline["prompt"]:
        raise ValueError(
            "replays must use the original task, and independent replays the original prompt"
        )


def independent(kind, previous):
    """Report whether the attempt does not depend on an earlier session."""
    if kind == "guided":
        return False
    if kind not in {"resume", "guided"}:
        return True
    return previous["independent"]


def launch_record(root, ledger, row, attempt):
    work = root / "student" / attempt
    config = reference(work / "launch.json")
    inputs = read_ref(root, config)
    model = ledger.get("model")
    check_launch(model, inputs, row)
    parent = parent_entry(ledger, row)
    expected = read_ref(root, parent["build"])["archive"]["sha256"]
    archive = checked(root, inputs["parent_archive"])
    if digest(archive) != expected:
        raise ValueError("student launch must use the frozen parent source archive")
    for field in ("task", "prompt"):
        checked(root, inputs[field])

    retry, kind, previous = retry_inputs(root, work)
    check_replay_inputs(inputs, row.get("student_inputs"), kind)
    continuation = kind in {"resume", "guided"}
    return dict(
        application=row["id"],
        attempt=attempt,
        incumbent=row["incumbent"],
        model=model,
        cards=row["cards"],
        config=config,
        task=inputs["task"],
        prompt=inputs["prompt"],
        parent_archive=inputs["parent_archive"],
        kind=kind,
        independent=independent(kind, previous),
        previous=retry.get("previous"),
        resume_session=previous["session_id"] if continuation else "",
    )


def trace_chain(root, record):
    yield record["trace"]
    previous = record.get("previous")
    if previous and record["kind"] in {"resume", "guided"}:
        yield from trace_chain(root, read_ref(root, previous))


def delivered_pages(root, files):
    """Read every expected card and remember its page text."""
    pages = []
    for item in files:
        path = checked(root, item)
        pages.append((item["id"], path.name, path.read_text().splitlines()))
    return pages


def page_line(seen, text, line):
    """Record one numbered page line whose content matches the frozen text."""
    numbered = re.fullmatch(r"(\d+): ?(.*)", line)
    if not numbered:
        return
    offset = int(numbered[1]) - 1
    if not 0 <= offset < len(text):
        return
    if numbered[2] != text[offset]:
        return
    seen.add(offset)


def mark_card(seen, text, part, state, name, output):
    """Record every line of one frozen card that a tool event revealed."""
    if "\n".join(text) in output:
        seen.update(range(len(text)))
        return
    path = state.get("input", {}).get("filePath", "")
    if part.get("tool") != "read":
        return
    if Path(path).name != name:
        return
    content = re.search(r"<content>\n(.*?)\n</content>", output, re.S)
    if not content:
        return
    for line in content[1].splitlines():
        page_line(seen, text, line)


def mark_event(expected, seen, record, event):
    """Record the card lines one completed tool event delivered."""
    if event["sessionID"] != record["session_id"]:
        return
    if event.get("type") != "tool_use":
        return
    part = event.get("part", {})
    state = part.get("state", {})
    output = state.get("output")
    if state.get("status") != "completed":
        return
    if not isinstance(output, str):
        return
    for index, (_, name, text) in enumerate(expected):
        mark_card(seen[index], text, part, state, name, output)


def observed_cards(root, record, files):
    """Check bytes delivered by completed OpenCode tools, including numbered file pages."""
    expected = delivered_pages(root, files)
    seen = [set() for _ in expected]
    for trace in trace_chain(root, record):
        for _, event in open_events(checked(root, trace)):
            mark_event(expected, seen, record, event)
    return [
        item[0] for item, lines in zip(expected, seen) if len(lines) != len(item[2])
    ]


def attempt_receipt(root, attempt):
    path = marker_path(root, attempt)
    if not path.is_file():
        raise ValueError("missing controller student launch for this attempt")
    ref = reference(path)
    record = read_ref(root, ref)
    if (
        record.get("attempt") != attempt
        or record.get("status") != "exited"
        or not record.get("session_id")
    ):
        raise ValueError(
            "student attempt needs a completed launch and a single OpenCode session"
        )
    checked(root, record["trace"])
    return ref, record
