# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Private, content-addressed observations. Never interpret a file as proof of execution."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .store import digest, encode, load, local, now, private, write

# Include only the published swimlane files. Other asset paths can contain unrelated data.
ATTACHMENTS = (
    "plan.json",
    "design.json",
    "dag.svg",
    "schedule.svg",
    "schedule.trace.json",
    "schedule.analysis.json",
)
PATTERNS = (
    "docs/SPEC.md",
    "docs/DESIGN.md",
    "docs/DESIGN.html",
    "docs/REPORT.md",
    *("docs/assets/*/" + name for name in ATTACHMENTS),
    "work/progress.md",
    "work/probes/*/*/request.md",
    "work/probes/*/*/result.md",
    "work/spec/*_decisions.md",
    "work/spec/*_check.md",
    "work/env-check/platform_notes.md",
    *(
        folder + name
        for folder in ("work/development/*/", "work/development/*/*/")
        for name in ("result.md", "impl_notes.md", "schedule_feedback.json")
    ),
    "work/validation/*/validation.md",
)
MAX_BYTES = 32 * 1024 * 1024
SECRET = re.compile(
    r"(?i)^(\.env(?:\..*)?|\.netrc|\.npmrc|credentials(?:\..*)?|"
    r"id_(rsa|ed25519)|.*\.(key|pem|p12|pfx))$"
)


def _paths(base, pattern):
    # Inspect each ancestor before enumerating any child. Do not walk work/logs.
    if base.is_symlink() or not pattern:
        yield base
    elif base.is_dir():
        part, _, rest = pattern.partition("/")
        for child in base.glob(part):
            yield from _paths(child, rest)


def _kernel(path):
    if path.is_symlink() or not path.is_dir():
        yield path
    else:
        for child in sorted(path.iterdir()):
            if child.name not in {
                "__pycache__",
                ".pytest_cache",
                ".venv",
                ".git",
            } and child.suffix not in (".pyc", ".log"):
                yield from _kernel(child)


def _save(path, objects):
    if path.is_symlink() or path.resolve() != path.absolute():
        return {"skipped": "symlink"}
    if SECRET.fullmatch(path.name):
        return {"skipped": "sensitive name"}
    if not path.is_file() or path.stat().st_nlink != 1:
        return {"skipped": "not a standalone file"}
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "rb"
    ) as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
            return {"skipped": "unsupported or oversized"}
        data = stream.read(MAX_BYTES + 1)
        if (
            len(data) != before.st_size
            or before.st_ctime_ns != os.fstat(stream.fileno()).st_ctime_ns
        ):
            return {"skipped": "changed while reading"}
    if re.search(rb"-----BEGIN [\w ]*PRIVATE KEY-----", data):
        return {"skipped": "private key"}
    sha = hashlib.sha256(data).hexdigest()
    target = local(objects / sha)
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=objects) as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.link(out.name, target)
    meta = dict(sha256=sha, executable=bool(before.st_mode & 0o111))
    if path.name in ("plan.json", "SPEC.md"):
        try:
            revision = (
                json.loads(data)["revision"]
                if path.name == "plan.json"
                else re.search(r"(?m)^规格修订号[：:][ \t]*(\S+)", data.decode())[1]
            )
            if re.fullmatch(r"[\w.-]{1,64}", str(revision)):
                meta["revision"] = revision
        except (ValueError, TypeError, KeyError, RecursionError):
            pass  # Keep the original bytes even for an in-progress handoff.
    return meta


def _candidate(files):
    # Include path, executable bit and bytes so the same source with a changed entry mode is distinguishable.
    sha = hashlib.sha256()
    for name, item in sorted(files.items(), key=lambda pair: Path(pair[0])):
        if "skipped" in item:
            return None
        sha.update(Path(name).relative_to("kernel").as_posix().encode() + b"\0")
        sha.update(b"x" if item["executable"] else b"-")
        sha.update(bytes.fromhex(item["sha256"]))
    return sha.hexdigest()


def _read(directory, key):
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise ValueError("invalid snapshot key")
    path = local(directory / (key + ".json"))
    if digest(path) != key:
        raise ValueError("snapshot index changed")
    return load(path)


def _snapshot_events(stamp, key, files, kernel, changed, last):
    identity = dict(time=stamp, source="filesystem", snapshot=f"snapshots/{key}.json")
    if files.get("docs/SPEC.md", {}).get("sha256"):
        identity["spec_sha256"] = files["docs/SPEC.md"]["sha256"]
    design = [
        files.get(f"docs/DESIGN.{ext}", {}).get("sha256") for ext in ("md", "html")
    ]
    if all(design):
        identity["design_sha256"] = hashlib.sha256(
            bytes.fromhex("".join(design))
        ).hexdigest()
    events = []
    if kernel:
        sha = _candidate(kernel)
        identity["candidate_sha256"] = sha
        events.append(
            dict(
                event="candidate.snapshot",
                path="kernel",
                sha256=sha,
                complete=bool(sha),
                **identity,
            )
        )
        changed.extend(p for p, row in kernel.items() if "skipped" in row)
    for name in changed:
        row = files.get(name) or kernel.get(name) or last[name]
        action = (
            "removed"
            if name not in files and name not in kernel
            else ("skipped" if "skipped" in row else "changed")
        )
        events.append(dict(event="artifact." + action, path=name, **row, **identity))
    return events


def capture(operator: Path, run_dir: Path, *, final=False) -> list[dict]:
    """Called under the run lock. Each manifest describes only files observed together."""
    local(operator)
    directory = private(run_dir / "snapshots")
    objects = private(directory / "objects")
    head = directory / "head.json"
    previous = load(head, {}).get("latest")
    old = _read(directory, previous) if previous else {}
    paths = {p for pattern in PATTERNS for p in _paths(operator, pattern)}
    files = {str(p.relative_to(operator)): _save(p, objects) for p in sorted(paths)}
    last = old.get("files", {})
    changed = sorted(
        key for key in files.keys() | last.keys() if files.get(key) != last.get(key)
    )
    boundary = final or any(
        p.startswith(("work/development/", "work/validation/")) and p in files
        for p in changed
    )
    kernel = {}
    if boundary and (
        (operator / "kernel").is_symlink() or (operator / "kernel").is_dir()
    ):
        kernel = {
            str(p.relative_to(operator)): _save(p, objects)
            for p in _kernel(operator / "kernel")
        }
    if old and not changed:
        if not boundary or old["kernel"] == kernel:
            return []

    stamp = now()
    body = encode(dict(time=stamp, previous=previous, files=files, kernel=kernel))
    key = hashlib.sha256(body.encode()).hexdigest()
    write(directory / (key + ".json"), body)
    write(head, {"latest": key})
    return _snapshot_events(stamp, key, files, kernel, changed, last)


def _verify_objects(record, skipped, seen, directory):
    for name, row in (record["files"] | record["kernel"]).items():
        if "skipped" in row:
            skipped.add(name)
            continue
        sha = row["sha256"]
        if sha not in seen:
            if (
                not re.fullmatch("[0-9a-f]{64}", sha)
                or digest(directory / "objects" / sha) != sha
            ):
                raise ValueError("snapshot object changed")
            seen.add(sha)


def verify(run_dir: Path) -> list[str]:
    """Verify the manifest chain and all referenced objects, returning known omissions."""
    directory = local(run_dir / "snapshots")
    key = load(directory / "head.json", {}).get("latest")
    if not key:
        raise ValueError("missing snapshot head")
    seen, skipped = set(), set()
    while key is not None:
        record = _read(directory, key)
        _verify_objects(record, skipped, seen, directory)

        key = record["previous"]
    return sorted(skipped)
