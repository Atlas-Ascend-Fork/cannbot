#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Check merged replay and recovery after downstream failures."""

import json
import shutil

import dsl_recovery as recovery
import pytest
from dsl_replay import replay

RUNNER = """from pathlib import Path
import sys, hashlib, csv
assert sys.argv[1]=='--module' and len(sys.argv)==3
module=Path(sys.argv[2])
print('MODULE_PATH', module.resolve())
print('MODULE_SHA256',hashlib.sha256(module.read_bytes()).hexdigest())
for row in csv.DictReader(Path(__file__).with_name('cases.csv').open()):
    print('CASE_PASS',row['case_id'])
"""


@pytest.fixture
def project(tmp_path, put):
    module = put("op/op_dsl/custom.py", "def op(): pass")
    put("spec/spec.yaml", "op: custom")
    put("design/BranchCatalog.md", "branch-keys: a, b")
    put("design/WhiteboxPlan.md", 'case-ids: {"a":["a1"],"b":["b1","b2"]}')
    for key, ids in [("a", "a1"), ("b", "b1\nb2")]:
        folder = tmp_path / "branches" / key / "whitebox"
        put(folder / "cases.csv", "case_id\n" + ids)
        put(folder / "run.py", RUNNER)
        put(folder / "golden.py")
    return tmp_path, module, tmp_path / "op/build/merged-whitebox/replay.json"


@pytest.mark.parametrize(
    "path",
    [
        "spec/spec.yaml",
        "op/build/merged-whitebox/a.log",
        "branches/b/whitebox/golden.py",
    ],
)
def test_readonly_replay(project, path):
    root, module, record = project
    replay(root, module, 2)
    data = json.loads(record.read_text())
    counts = {k: v["result"]["cases"] for k, v in data["runs"].items()}
    assert counts == {"a": 1, "b": 2}
    before = {p: p.stat().st_mtime_ns for p in record.parent.iterdir()}
    replay(root, module, 1, check=True)
    assert before == {p: p.stat().st_mtime_ns for p in record.parent.iterdir()}
    with (root / path).open("a") as stream:
        stream.write("changed")
    with pytest.raises(ValueError, match="changed"):
        replay(root, module, 1, check=True)


@pytest.mark.parametrize(
    "extra,reason",
    [
        ("print('MODULE_SHA256 other')", "MODULE_SHA256"),
        ("print('MODULE_PATH other')", "MODULE_PATH"),
        ("raise SystemExit(1)", "runner failed"),
        ("print('CASE_PASS a1')", "CASE_PASS IDs"),
        ("print('CASE_SKIP a1')", "explicit"),
        ("module.write_text('changed')", "inputs changed"),
    ],
)
def test_failed_retry_invalidates_success(project, put, extra, reason):
    root, module, record = project
    replay(root, module, 1)
    put("branches/a/whitebox/run.py", RUNNER + extra)
    with pytest.raises(ValueError, match=reason):
        replay(root, module, 1)
    assert not record.exists()


@pytest.mark.parametrize("ids", ["", "a1", "b1\nb1", "b2\nb1"])
def test_plan_mismatch_before_scheduling(project, put, ids):
    root, module, record = project
    put("branches/b/whitebox/cases.csv", "case_id\n" + ids)
    with pytest.raises(ValueError, match="unique|WhiteboxPlan"):
        replay(root, module, 1)
    assert not record.parent.exists()


def _prepare_rollback(tmp_path, put, base):
    source = put("op/op_dsl/trial.py", "template")
    script = put("op/common/setup.sh", "template")
    put("op/examples/example.cpp")
    contract = put(recovery.DESIGN[1], "original")
    put(recovery.DESIGN[0], "design")
    for folder in ("op", "design"):
        shutil.copytree(tmp_path / folder, base / folder)
    put("code-review/CODE_REVIEW_FIX.md", "no-op")
    recovery.seal_design(tmp_path)
    seal = json.loads((tmp_path / recovery.SEAL).read_text())
    assert seal["original"] == seal["updated"] == recovery.design_hashes(tmp_path)
    contract.write_text("new launch")
    put("code-review/CODE_REVIEW_FIX.md", "DSL-E06")
    recovery.seal_design(tmp_path)
    script.chmod(0o755)
    return source, script, contract


def test_repeated_rollback(tmp_path, put):
    wf = tmp_path / ".workflow"
    base = wf / "checkpoints" / recovery.TARGET
    source, script, contract = _prepare_rollback(tmp_path, put, base)
    history = []
    for i, stage in enumerate(("docs-consistency-check", "aclnn-impl"), 1):
        source.write_text(f"revision {i}")
        history.append(f"{stage}.to.{recovery.TARGET}.{i}")
        archive = wf / "history" / history[-1]
        for folder in ("op", "design", "code-review"):
            shutil.copytree(tmp_path / folder, archive / folder)
        for folder in ("op", "design"):
            shutil.rmtree(tmp_path / folder)
            shutil.copytree(base / folder, tmp_path / folder)
        put(archive / "op/build/stale.run")
        put(archive / "op/tests/ttk/golden.py")
        if i == 1:
            saved = archive / recovery.DESIGN[1]
            saved.write_text("unreviewed")
            with pytest.raises(ValueError, match="reviewed hashes"):
                recovery.recover(tmp_path, False)
            saved.write_text("new launch")
        recovery.recover(tmp_path, False)
        assert source.read_text() == f"revision {i}"
        assert contract.read_text() == "new launch" and script.stat().st_mode & 0o111
        assert not (tmp_path / "op/build").exists()
        assert not (tmp_path / "op/tests/ttk/golden.py").exists()
        source.write_text("retry")
        recovery.recover(tmp_path, False)
        assert source.read_text() == "retry"
        log = put("op/op_dsl/MIGRATION.md")
        with pytest.raises(ValueError, match="missing recovery disposition"):
            recovery.recover(tmp_path, True)
        log.write_text("\n".join(history))
        recovery.recover(tmp_path, True)
        contract.write_text("tampered after recovery")
        with pytest.raises(ValueError, match="sealed launch hashes"):
            recovery.recover(tmp_path, True)
        contract.write_text("new launch")
        recovery.recover(tmp_path, True)
