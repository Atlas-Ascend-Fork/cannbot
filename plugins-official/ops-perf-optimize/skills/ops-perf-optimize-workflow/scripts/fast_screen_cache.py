# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Private build generations for one screening recipe. No device access."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import mkdtemp
import time

from cli_output import atomic_json
from receipts import read, receipt


def digest(value):
    data = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def environment():
    # Never publish environment values from the build process.
    names = {
        "PATH",
        "PYTHONPATH",
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "CC",
        "CXX",
        "CFLAGS",
        "CXXFLAGS",
        "CPPFLAGS",
        "LDFLAGS",
        "CPATH",
        "LIBRARY_PATH",
    }
    values = {}
    for name, value in os.environ.items():
        if name.startswith(("ASCEND_", "CANN_", "CANNBOTDSL_")) or name in names:
            values[name] = value
    return digest(values)


def stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_size


class Inputs:
    """Hash outside the lease, watch for writes/replacements between runner calls."""

    def __init__(self, plan, plan_receipt):
        self.stamps = {}
        self.env = environment()
        self.plan = plan
        self.recipe = digest(plan)
        if self.files(Path(plan_receipt["path"])) != {
            plan_receipt["path"]: plan_receipt["sha256"]
        }:
            raise ValueError("plan changed during read")
        files = {}
        for name in ("sources", "dependencies", "toolchain"):
            paths = plan.get(name)
            if not isinstance(paths, list) or (not paths and name != "dependencies"):
                raise ValueError(f"expected {name} file/directory list")
            for path in paths:
                files.update(self.files(Path(path)))
        for path in (sys.executable, plan["runner"]):
            files.update(self.files(Path(path)))
        if plan["backend"] == "cannbot_dsl":
            from dsl_evidence import environment_snapshot

            snapshot = environment_snapshot()
            for item in snapshot["package_files"]:
                path = Path(item["path"])
                self.stamps[path] = stamp(path)
            files["dsl_environment"] = digest(snapshot)
        self.key = digest([1, self.recipe, self.env, files])
        self.verify()

    def files(self, root):
        if not root.is_absolute():
            raise ValueError(f"absolute input path required: {root}")
        paths = [root]
        result = {}
        while paths:
            path = paths.pop()
            if path != root and path.is_symlink():
                raise ValueError(
                    f"list resolved inputs explicitly for nested symlink: {path}"
                )
            self.stamps[path] = stamp(path)
            if path.is_dir():
                paths.extend(path.iterdir())
            elif path.is_file():
                item = receipt(path)
                result[item["path"]] = item["sha256"]
            else:
                raise ValueError(f"not a regular input: {path}")
        if not result:
            raise ValueError(f"empty input: {root}")
        return result

    def verify(self):
        if self.env != environment() or self.recipe != digest(self.plan):
            raise ValueError("screening environment or plan changed")
        for path, original in self.stamps.items():
            if stamp(path) != original:
                raise ValueError(f"screening dependency changed: {path}")


def loaded_targets(inputs, root, targets, files):
    if not isinstance(targets, dict) or set(targets) != set(inputs.plan["cases"]):
        raise ValueError("build must identify loaded artifacts for every case")
    expected = {}
    for case_id, paths in targets.items():
        if not isinstance(paths, list) or not paths:
            raise ValueError(f"missing load targets for {case_id}")
        expected[case_id] = []
        for name in paths:
            path = root / name
            if (
                Path(name).is_absolute()
                or ".." in Path(name).parts
                or str(path) not in files
            ):
                raise ValueError(f"invalid load target: {name}")
            expected[case_id].append({"path": str(path), "sha256": files[str(path)]})
    return expected


def offline_build(inputs, build, cache, clean, report):
    """Publish atomically. A clean rebuild never edits a generation in use."""
    folder = cache.resolve() / inputs.key
    folder.mkdir(parents=True, exist_ok=True)
    index = folder / "latest.json"
    with (folder / "build.lock").open("a") as lock:
        start = time.monotonic()
        fcntl.flock(lock, fcntl.LOCK_EX)
        report["timing"]["cache_wait_seconds"] = time.monotonic() - start
        report["timing"]["build_seconds"] = 0.0
        inputs.verify()
        hit = index.exists() and not clean
        if hit:
            manifest = read(index)
            root = Path(manifest["root"])
            if (
                root.parent != folder
                or root != root.resolve()
                or manifest["key"] != inputs.key
            ):
                raise ValueError("invalid build cache entry, use --clean")
            targets = manifest["targets"]
        else:
            root = Path(mkdtemp(prefix="build-", dir=folder))
            start = time.monotonic()
            try:
                targets = build(inputs.plan, root, clean=clean)
            finally:
                report["timing"]["build_seconds"] = time.monotonic() - start
        files = inputs.files(root)
        actual = dict(
            key=inputs.key,
            root=str(root),
            targets=targets,
            files=files,
            targets_sha256=digest(targets),
        )
        if hit and actual != manifest:
            raise ValueError("cached artifacts changed, use --clean")
        expected = loaded_targets(inputs, root, targets, files)
        inputs.verify()
        if not hit:
            atomic_json(index, actual)
        report["build"] = dict(
            key=inputs.key, root=str(root), hit=hit, clean=clean, targets=expected
        )
        return root, expected
