#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Bind design references to independent JIT and installed evidence."""

import json
import subprocess
import sys
from types import SimpleNamespace

import dsl_basis as basis
import pytest

TABLE = """## 实现参考依据表

| ID | 实现模块 | 关联范式 | 算法依据 | DSL实现依据 | 执行单元 | 关键API或机制 | 适用分支 | 确认状态 | 验证方式 |
|---|---|---|---|---|---|---|---|---|---|
| REF-01 | binding | LayoutTransform | work/design/Overview.md#axis | skills/guide/api.md#compile | Host | compile | * | DOC_CONFIRMED | AOT entry |
| REF-02 | tail | DynamicShape | work/spec/spec.yaml#DynamicShape | skills/guide/api.md#compile | Vector | predicate | nonempty | DOC_CONFIRMED | JIT+AOT tails |
"""
API = """## API 验证
| ID | 阶段 | 决策 | 证据 | 说明 |
|---|---|---|---|---|
| REF-01 | binding | USE | STATIC | signature |
| REF-02 | compute | USE | STATIC | vector tail |

## 资源复算
| 项目 | 分子 | 分母 | 结果 | 上限 |
|---|---|---|---|---|
| UB | 64*4+64*2 | - | 384 | 512 |
"""
PLAN = """case-ids: {"tile":["t1"],"empty":["e1"]}
basis-cases: {"tile":{"REF-01":["t1"],"REF-02":["t1"]},"empty":{"REF-01":["e1"]}}
"""


@pytest.fixture
def project(tmp_path, put, package, vendor):
    put("skills/guide/api.md", "compile")
    put(
        "spec/spec.yaml",
        "op: {name: trial, category: LayoutTransform, paradigms: [DynamicShape]}",
    )
    put("design/Overview.md", "axis")
    put("design/DESIGN.md", TABLE)
    put("design/API.md", API)
    put(vendor / "op_impl/ai_core/tbe/kernel/trial.json", {"coreType": "VectorCore"})
    put(
        "design/BranchCatalog.md",
        "branch-keys: tile, empty\n| tile | REF-01, REF-02 |\n| empty | REF-01 |",
    )
    put("design/WhiteboxPlan.md", PLAN)
    for key, case in (("tile", "t1"), ("empty", "e1")):
        refs = "REF-01, REF-02" if key == "tile" else "REF-01"
        put(f"design/branches/DESIGN-BRANCH-{key}.md", "basis-refs: " + refs)
        module = put(f"branches/{key}/proto/trial_proto.py", key)
        tests = tmp_path / "branches" / key / "whitebox"
        put(tests / "cases.csv", "case_id\n" + case)
        put(tests / "run.py")
        put(tests / "golden.py")
        put(
            tests / "REPORT.md",
            "REF-02 JIT_PASS Vector t1 observed" if key == "tile" else "",
        )
        put(
            tests / "full.log",
            f"MODULE_PATH {module}\nMODULE_SHA256 {basis.digest(module)}\nCASE_PASS {case}\n",
        )
    names = ["tile/REF-01", "tile/REF-02", "empty/REF-01"]
    log = put("op/build/st.log", "\n".join(names))
    proof = dict(status="AOT_PASS", unit="Host", sha256=basis.digest(log))
    evidence = {n: dict(proof, source="work/op/build/st.log#" + n) for n in names}
    evidence["tile/REF-02"].update(unit="Vector", kernel="trial.json")
    release = dict(package_sha256=basis.digest(package), evidence=evidence)
    put("op/build/basis-aot.json", release)
    paths = dict(work_dir=tmp_path, skills=tmp_path / "skills")

    def run(stage, branch=None, record=False):
        args = SimpleNamespace(**paths, stage=stage, branch=branch, record=record)
        return basis.run(args)

    return run


def test_table_column_order(project, put):
    rows = TABLE.strip().splitlines()
    for i in range(2, len(rows)):
        cells = rows[i].strip("|").split("|")
        cells[0], cells[1] = cells[1], cells[0]
        rows[i] = "|".join(cells)
    put("design/DESIGN.md", "\n".join(rows))
    assert project("design")["REF-01"]["module"] == "binding"


def test_branch_isolation(project, tmp_path):
    assert project("catalog") == {"tile": ["REF-01", "REF-02"], "empty": ["REF-01"]}
    assert len(project("design")) == len(project("plan")) == 2
    assert project("branch", "tile")["REF-02"]["cases"] == ["t1"]
    project("jit", "tile", True)
    assert not (tmp_path / "branches/empty/evidence").exists()
    project("jit", "empty", True)
    result = project("release")
    assert result["branches"] == project("jit") and len(result["aot"]) == 3


@pytest.mark.parametrize(
    "path,value,reason",
    [
        ("skills/guide/api.md", "other", "missing anchor"),
        ("design/DESIGN.md", TABLE.replace("REF-02", "REF-01"), "duplicate"),
        ("design/WhiteboxPlan.md", PLAN.replace('["t1"]', '["e1"]', 1), "duplicate"),
        (
            "branches/tile/whitebox/REPORT.md",
            "REF-02 JIT_PASS Vector t10",
            "missing planned case",
        ),
        ("branches/tile/whitebox/run.py", "changed", "stale implementation"),
        (
            "design/API.md",
            API.replace("vector tail", "new decision"),
            "stale implementation",
        ),
        ("op/build/output/test.run", "changed", "stale AOT package"),
        ("op/build/st.log", "tile/REF-01", "stale AOT evidence"),
    ],
)
def test_stale_evidence(project, put, path, value, reason):
    for key in ("tile", "empty"):
        project("jit", key, True)
    put(path, value)
    with pytest.raises(ValueError, match=reason):
        project("release")


def test_published_execution_unit_must_match_installed_kernel(project, put, tmp_path):
    for key in ("tile", "empty"):
        project("jit", key, True)
    path = tmp_path / "op/build/basis-aot.json"
    evidence = json.loads(path.read_text())
    evidence["evidence"]["tile/REF-02"]["unit"] = "Cube"
    put(path, evidence)
    with pytest.raises(ValueError, match="wrong AOT execution unit"):
        project("release")
    evidence["evidence"]["tile/REF-02"]["unit"] = "Vector"
    put(path, evidence)
    put(
        "op/build/install/vendors/trial/op_impl/ai_core/tbe/kernel/trial.json",
        {"coreType": "AiCore"},
    )
    with pytest.raises(ValueError, match="incompatible installed coreType"):
        project("release")


def test_vector_case_cannot_cover_cube(project, put):
    cube = TABLE.replace("| Vector | predicate", "| Cube | predicate")
    put("design/DESIGN.md", cube)
    with pytest.raises(ValueError, match="missing JIT disposition"):
        project("jit", "tile", True)


def test_excluded_candidate_cannot_be_a_guard_case(project, put):
    put(
        "design/DESIGN.md",
        TABLE
        + TABLE.splitlines(True)[-1]
        .replace("REF-02", "REF-03")
        .replace("Vector", "Cube"),
    )
    extra = "| REF-03 | compute | EXCLUDE | STATIC | unsupported layout |"
    put("design/API.md", API.replace("vector tail |", "vector tail |\n" + extra))
    assert set(project("api")) == {"REF-01", "REF-02"}
    assert "REF-03" not in project("plan")["tile"]
    put(
        "design/WhiteboxPlan.md",
        PLAN.replace('"REF-02":["t1"]', '"REF-02":["t1"],"REF-03":["t1"]'),
    )
    with pytest.raises(ValueError, match="invalid references"):
        project("plan")


def test_cube_selected_after_jit_needs_cube_in_package(project, put, tmp_path):
    put(
        "design/DESIGN.md",
        TABLE.replace("| Vector | predicate", "| Cube | matmul").replace(
            "JIT+AOT tails", "JIT tails"
        ),
    )
    put("branches/tile/whitebox/REPORT.md", "REF-02 JIT_PASS Cube t1 observed")
    for key in ("tile", "empty"):
        project("jit", key, True)
    dest = tmp_path / "op/build/basis-aot.json"
    report = json.loads(dest.read_text())
    compute = report["evidence"].pop("tile/REF-02")
    put(dest, report)
    with pytest.raises(ValueError, match="missing or unexpected AOT references"):
        project("release")
    compute["unit"] = "Cube"
    report["evidence"]["tile/REF-02"] = compute
    put(dest, report)
    with pytest.raises(ValueError, match="incompatible installed coreType"):
        project("release")
    put(
        "op/build/install/vendors/trial/op_impl/ai_core/tbe/kernel/trial.json",
        {"coreType": "MIX"},
    )
    assert project("release")["aot"]["tile/REF-02"]["unit"] == "Cube"


def test_plan_cannot_move_a_used_ref_to_another_branch(project, put):
    # The global set is unchanged, but the empty branch did not exercise tile compute.
    data = json.loads(PLAN.split("basis-cases: ")[1])
    del data["tile"]["REF-02"]
    data["empty"]["REF-02"] = ["e1"]
    put(
        "design/WhiteboxPlan.md",
        PLAN.splitlines()[0] + "\nbasis-cases: " + json.dumps(data),
    )
    with pytest.raises(ValueError, match="invalid references"):
        project("plan")


@pytest.mark.parametrize(
    "rows",
    [
        "| tile | REF-01,REF-02 |",
        "| tile | REF-01, REF-02 |\n| tile | REF-01 |\n| empty | REF-01 |",
        "| tile | REF-02 |\n| empty | REF-01 |",
        "| tile | REF-01 |\n| empty | REF-01 |",
        "| tile | REF-01, REF-02, REF-04 |\n| empty | REF-01 |",
    ],
)
def test_invalid_catalog(project, put, rows):
    put("design/BranchCatalog.md", "branch-keys: tile, empty\n" + rows)
    with pytest.raises(ValueError, match="catalog|orphan"):
        project("catalog")


def test_catalog_cli_preserves_numeric_branch_order(project, put, tmp_path):
    put(
        "design/BranchCatalog.md",
        "branch-keys: B2, B10\n| B2 | REF-01 |\n| B10 | REF-01, REF-02 |",
    )
    result = subprocess.check_output(
        [
            sys.executable,
            basis.__file__,
            "catalog",
            "--work-dir",
            tmp_path,
            "--skills",
            tmp_path / "skills",
        ],
        text=True,
    )
    assert list(json.loads(result)) == ["B2", "B10"]
