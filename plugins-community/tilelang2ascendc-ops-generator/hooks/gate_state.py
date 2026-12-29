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
"""门禁 hook 共用的状态读写：路径解析、分片命名、文件锁与原子写。

doc_gate.py 与 skill_script_hook.py 都通过本模块读写
``<state_root>/doc_gate/session-<sid>.json`` 与 ``<state_root>/precision_gate/task-<dir>.json``。
"""

import contextlib
import hashlib
import json
import os
import re
import tempfile

try:
    import fcntl as _fcntl
except ImportError:  # Windows 平台没有 fcntl，退化为无锁
    _fcntl = None


class StateRootUnresolved(RuntimeError):
    """宿主没有给出工程根，无法判断门禁状态属于哪个工程。"""


def project_root():
    """宿主给出的工程根：PROJECT_ROOT（OpenCode 桥接等显式注入）优先，其次 Claude Code 的 CLAUDE_PROJECT_DIR。"""
    return (
        os.environ.get("PROJECT_ROOT") or os.environ.get("CLAUDE_PROJECT_DIR") or None
    )


def active_precision_tasks(root: str) -> list:
    """状态根下处于 D 类锁定的任务目录（按分片名排序）；分片缺失、损坏或不是对象时跳过。"""
    shard_dir = os.path.join(root, "precision_gate")
    if not os.path.isdir(shard_dir):
        return []
    active = []
    for name in sorted(os.listdir(shard_dir)):
        if not (name.startswith("task-") and name.endswith(".json")):
            continue
        state = load_state(os.path.join(shard_dir, name), {})
        task_dir = str(state.get("output_dir", "") or "")
        if state.get("d_class_active") and task_dir:
            active.append(task_dir)
    return active


def state_root() -> str:
    """门禁状态根目录：显式覆盖 > 工程目录下的 .cannbot/state；解析不出工程根时抛 StateRootUnresolved。

    早期版本在 Claude Code 下把状态放在 <工程>/.claude/hooks/state。该目录还在、且新目录
    尚未建立时继续沿用；新旧目录同时存在时，只要旧目录里还有 D 类锁定的任务分片也沿用旧目录，
    否则升级前锁定的任务会被静默放行。
    """
    explicit = os.environ.get("CANNBOT_STATE_DIR")
    if explicit:
        return os.path.abspath(os.path.expanduser(explicit))
    root = project_root()
    if not root:
        raise StateRootUnresolved(
            "PROJECT_ROOT / CLAUDE_PROJECT_DIR / CANNBOT_STATE_DIR 均未设置，无法确定门禁状态属于哪个工程"
        )
    neutral = os.path.join(root, ".cannbot", "state")
    legacy = os.path.join(root, ".claude", "hooks", "state")
    if os.path.isdir(legacy) and (
        not os.path.isdir(neutral) or active_precision_tasks(legacy)
    ):
        return legacy
    return neutral


def try_state_root():
    """同 state_root()，解析不出时返回 None。"""
    try:
        return state_root()
    except StateRootUnresolved:
        return None


def slug(raw: str, prefix: str) -> str:
    """把 session id / 路径转成可读且唯一的文件名片段。

    摘要只用于生成稳定的短后缀，不承担安全语义，因此显式声明 usedforsecurity=False。
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", raw or "").strip("._-")[:60]
    digest = hashlib.sha1(
        (raw or "").encode("utf-8", "surrogatepass"), usedforsecurity=False
    ).hexdigest()[:8]
    return f"{prefix}{safe}-{digest}" if safe else f"{prefix}{digest}"


def canonical_path(path: str) -> str:
    """展开 ~、转绝对路径；存在时取 realpath，保证同一目录只有一种写法。"""
    expanded = os.path.abspath(os.path.expanduser(path))
    try:
        if os.path.exists(expanded):
            return os.path.realpath(expanded)
    except OSError:
        pass
    return os.path.normpath(expanded)


def doc_state_path(session_id: str) -> str:
    return os.path.join(
        state_root(), "doc_gate", slug(session_id, "session-") + ".json"
    )


def precision_state_path(task_dir: str) -> str:
    return os.path.join(
        state_root(), "precision_gate", slug(task_dir, "task-") + ".json"
    )


def session_pointer_path(session_id: str) -> str:
    return os.path.join(
        state_root(), "precision_gate", slug(session_id, "session-") + ".json"
    )


def _set_lock(handle, exclusive: bool) -> None:
    """对文件句柄加锁/解锁；平台不支持时静默跳过。"""
    if _fcntl is None:
        return
    operation = _fcntl.LOCK_EX if exclusive else _fcntl.LOCK_UN
    try:
        _fcntl.flock(handle.fileno(), operation)
    except OSError:
        pass


@contextlib.contextmanager
def locked(path: str):
    """对状态文件加排他锁（Windows 无 fcntl 时退化为无锁）。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path + ".lock", "a+", encoding="utf-8")
    _set_lock(handle, True)
    try:
        yield
    finally:
        _set_lock(handle, False)
        handle.close()


def load_state(path: str, default: dict) -> dict:
    """读取状态分片；文件缺失、损坏或不是对象时返回默认状态。"""
    if not os.path.isfile(path):
        return dict(default)
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return dict(default)
    return payload if isinstance(payload, dict) else dict(default)


def atomic_write_state(path: str, state: dict) -> None:
    """同目录临时文件 + os.replace，避免并发读到写了一半的 JSON。"""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
        raise
