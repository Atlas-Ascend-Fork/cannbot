#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Carry merged source fixes across repeated restores of the same checkpoint."""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

TARGET = "migrate-prototype-to-aot"


def attempts(root):
    history = root / ".workflow/history"
    names = []
    for path in history.glob(f"*.to.{TARGET}.*"):
        suffix = path.name.rsplit(".", 1)[-1]
        if suffix.isdecimal() and path.is_dir():
            names.append((int(suffix), path))
    return [path for _, path in sorted(names)]


# Keep suite data, generated outputs and reports outside the recovery set.
ENTRY_POINTS = ("build.sh", "CMakeLists.txt", "tests/st/run.sh", "tests/ttk/run.sh")
SOURCE_SUFFIXES = set(
    ".py .sh .bash .cmake .h .hpp .c .cpp .cc .cxx .in .inc .tpl .jinja .jinja2".split()
)
EXCLUDED = {"build", "__pycache__", ".pytest_cache", "CMakeFiles", "dist"}


def source_paths(project):
    if project.is_symlink():
        raise ValueError(f"unexpected project link: {project}")
    for name in ENTRY_POINTS:
        path = project
        for part in Path(name).parts:
            path = path / part
            if path.is_symlink():
                raise ValueError(f"unexpected source link: {path}")
        if path.is_file():
            yield path
    for tree in ("op_dsl", "common", "examples"):
        folder = project / tree
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError(f"invalid source directory: {folder}")
        for path in folder.rglob("*"):
            if EXCLUDED.intersection(path.relative_to(folder).parts):
                continue
            if path.is_symlink():
                raise ValueError(f"unexpected source link: {path}")
            if path.is_file() and (
                path.suffix in SOURCE_SUFFIXES
                or path.name in {"CMakeLists.txt", "Makefile"}
            ):
                yield path


def sources(project):
    return {
        str(path.relative_to(project)): {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "mode": path.stat().st_mode & 0o777,
        }
        for path in source_paths(project)
    }


def restore_file(source, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        shutil.copy2(source, temporary)
        temporary.replace(dest)
    finally:
        temporary.unlink(missing_ok=True)


DESIGN = ("design/DESIGN.md", "design/ACLNN-CONTRACT.md")
SEAL = "code-review/launch-design.json"


def design_hashes(root):
    result = {}
    for name in DESIGN:
        path = root / name
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError(f"unexpected design link: {name}")
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def seal_design(root):
    """Run after fix-findings. The verifier reviews the exact diff before pass."""
    baseline = root / ".workflow/checkpoints" / TARGET
    original, updated = design_hashes(baseline), design_hashes(root)
    if original != updated:
        report = (root / "code-review/CODE_REVIEW_FIX.md").read_text(encoding="utf-8")
        if "DSL-E06" not in report:
            raise ValueError("missing DSL-E06 review disposition")
    seal = root / SEAL
    if seal.is_symlink() or seal.parent.is_symlink():
        raise ValueError("unexpected review link")
    seal.write_text(
        json.dumps({"original": original, "updated": updated}, indent=2) + "\n",
        encoding="utf-8",
    )


def recover_design(root, history):
    # Only docs-consistency can fail after fix-findings passed. A later
    # failure before review must still retain that last accepted correction.
    for reviewed in reversed(history):
        if reviewed.name.startswith("docs-consistency-check.to."):
            break
    else:
        return
    baseline = root / ".workflow/checkpoints" / TARGET
    original, updated = design_hashes(baseline), design_hashes(reviewed)
    if original == updated:
        return
    seal = json.loads((reviewed / SEAL).read_text(encoding="utf-8"))
    if seal != {"original": original, "updated": updated}:
        raise ValueError("archived launch design does not match reviewed hashes")
    for name, digest in design_hashes(root).items():
        if digest not in (original[name], updated[name]):
            raise ValueError(f"unrecorded design edit: {name}")
        if digest != updated[name]:
            restore_file(reviewed / name, root / name)
    if design_hashes(root) != updated:
        raise ValueError("incomplete launch design recovery")


def check_design(root, history):
    """Verify current design matches the active seal or recovered baseline."""
    baseline = root / ".workflow/checkpoints" / TARGET
    original = design_hashes(baseline)
    expected = original
    for reviewed in reversed(history):
        if not reviewed.name.startswith("docs-consistency-check.to."):
            continue
        archived = design_hashes(reviewed)
        if archived != original:
            archived_seal = json.loads((reviewed / SEAL).read_text(encoding="utf-8"))
            if archived_seal != {"original": original, "updated": archived}:
                raise ValueError(
                    "archived launch design does not match reviewed hashes"
                )
            expected = archived
        break
    current = design_hashes(root)
    seal_path = root / SEAL
    if seal_path.is_symlink() or seal_path.parent.is_symlink():
        raise ValueError("unexpected review link")
    if seal_path.exists():
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
        if seal.get("original") != original or current != seal.get("updated"):
            raise ValueError("design does not match sealed launch hashes")
        if current != original:
            report = (root / "code-review/CODE_REVIEW_FIX.md").read_text(
                encoding="utf-8"
            )
            if "DSL-E06" not in report:
                raise ValueError("missing DSL-E06 review disposition")
    elif current != expected:
        raise ValueError("design does not match recovered launch hashes")


def _check_recovery_report(root, history, current, names):
    check_design(root, history)
    report = current / "op_dsl/MIGRATION.md"
    text = report.read_text(encoding="utf-8")
    for name in names:
        if name not in text:
            raise ValueError(f"missing recovery disposition: {name}")


def _restore_sources(root, current, previous, old):
    # Never overwrite edits made by a retry. A partial copy can be resumed.
    baseline = root / ".workflow/checkpoints" / TARGET / "op"
    original, existing = sources(baseline), sources(current)
    if original.keys() - old.keys():
        raise ValueError("archived sources removed baseline files; reconcile manually")
    for name, digest in existing.items():
        if digest not in (original.get(name), old.get(name)):
            raise ValueError(f"unrecorded source edit: {name}")
    for name, digest in old.items():
        if existing.get(name) != digest:
            restore_file(previous / name, current / name)
    if sources(current) != old:
        raise ValueError("restored sources differ from the last attempt")


def recover(root, check):
    history = attempts(root)
    if not history:
        return
    current = root / "op"
    previous = history[-1] / "op"
    marker = current / "op_dsl/RECOVERY.json"
    old = sources(previous)
    names = [path.name for path in history]
    if not any(name.startswith("op_dsl/") and name.endswith(".py") for name in old):
        raise ValueError("missing archived implementation")
    if marker.is_symlink():
        raise ValueError("unexpected recovery marker link")
    if marker.exists():
        saved = json.loads(marker.read_text(encoding="utf-8"))
        if saved["history"] != names or saved["sources"] != old:
            raise ValueError("recovery record does not match failed attempts")
        if check:
            _check_recovery_report(root, history, current, names)
        return
    if check:
        raise ValueError("missing recovery record")
    recover_design(root, history)
    _restore_sources(root, current, previous, old)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=marker.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps({"history": names, "sources": old}, indent=2) + "\n")
    temporary.replace(marker)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--seal-design", action="store_true")
    args = parser.parse_args()
    try:
        if args.seal_design:
            seal_design(args.work_dir.resolve())
        else:
            recover(args.work_dir.resolve(), args.check)
    except (KeyError, ValueError, OSError) as exc:
        parser.error(str(exc))
