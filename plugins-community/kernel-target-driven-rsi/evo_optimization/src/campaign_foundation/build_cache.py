# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Campaign-local cache for complete CANN Bench build outputs."""

import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import logging
import os
from pathlib import Path
import platform
import shutil
from stat import S_IMODE
import sys
from tempfile import TemporaryDirectory


def _file_identity(path):
    if path is None:
        return None
    try:
        path = Path(path)
        resolved = path.resolve(strict=True)
        stat = resolved.stat()
    except (OSError, RuntimeError):
        return None
    return [str(path), str(resolved), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def cache_key(source_sha256, soc, cann_version, python, command):
    environment = dict(os.environ)
    tools = (
        "bash",
        "cmake",
        "make",
        "ninja",
        "cc",
        "c++",
        "gcc",
        "g++",
        "bisheng",
        "ccec",
        "python3",
    )
    toolkit = Path(
        environment.get("ASCEND_HOME_PATH") or "/usr/local/Ascend/ascend-toolkit/latest"
    )
    python_packages = {}
    for name in ("torch", "torch-npu", "setuptools", "wheel"):
        try:
            python_packages[name] = version(name)
        except PackageNotFoundError:
            python_packages[name] = None
    identity = {
        "schema": 1,
        "source_sha256": source_sha256,
        "soc": soc,
        "cann_version": cann_version,
        "command": command,
        "platform": [sys.platform, platform.machine()],
        "environment": environment,
        "tools": {name: _file_identity(shutil.which(name)) for name in tools},
        "toolkit": _file_identity(toolkit / "compiler/version.info"),
        "python": [
            python,
            _file_identity(shutil.which(python)),
            sys.prefix,
            sys.version,
        ],
        "python_packages": python_packages,
    }
    # Inherited environment values contribute to the key and stay out of disk records.
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def build_packages(dist, *, wheel_only=False):
    packages = []
    suffixes = (".whl",) if wheel_only else (".run", ".whl")
    for suffix in suffixes:
        matches = list(dist.glob(f"*{suffix}"))
        if len(matches) != 1 or not matches[0].is_file() or matches[0].is_symlink():
            raise ValueError(f"expected exactly one {suffix} package in {dist}")
        packages.append(matches[0])
    return packages


def _manifest(packages):
    manifest = {}
    for path in packages:
        checksum = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                checksum.update(block)
        manifest[path.name] = {
            "sha256": checksum.hexdigest(),
            "mode": S_IMODE(path.stat().st_mode),
        }
    return manifest


def _replace_directory(staged, target):
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink(missing_ok=True)
    staged.replace(target)


def restore_packages(entry, dist, *, wheel_only=False):
    try:
        manifest = entry / "packages.json"
        if entry.is_symlink() or manifest.is_symlink() or not manifest.is_file():
            return False
        expected = json.loads(manifest.read_text(encoding="utf-8"))
        packages = build_packages(entry, wheel_only=wheel_only)
        with TemporaryDirectory(dir=dist.parent) as temporary:
            staged = Path(temporary) / "dist"
            staged.mkdir()
            copies = [Path(shutil.copy2(path, staged)) for path in packages]
            if _manifest(copies) != expected:
                return False
            _replace_directory(staged, dist)
    except (OSError, ValueError):
        return False
    return True


def store_packages(entry, packages):
    # The campaign worker holds the host and campaign locks. Publish only after
    # both packages and their manifest have been staged on the same filesystem.
    try:
        entry.parent.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix=".build-", dir=entry.parent) as temporary:
            staged = Path(temporary) / "packages"
            staged.mkdir()
            copies = [Path(shutil.copy2(path, staged)) for path in packages]
            (staged / "packages.json").write_text(
                json.dumps(_manifest(copies), sort_keys=True), encoding="utf-8"
            )
            _replace_directory(staged, entry)
    except OSError as exc:
        logging.getLogger(__name__).warning("Could not cache build packages: %s", exc)
