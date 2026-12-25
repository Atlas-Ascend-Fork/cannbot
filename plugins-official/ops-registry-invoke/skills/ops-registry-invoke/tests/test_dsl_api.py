#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Exercise the design gate offline. Compiler files and observations below are fixtures."""

import json
import subprocess
import sys

import dsl_api as api
import pytest

DATA = """## API 验证
| ID | 阶段 | 决策 | 证据 | 说明 |
|---|---|---|---|---|
| REF-01 | qk | USE | STATIC | short rows |
| REF-02 | qk | USE | PROBE | regular blocks |

## 资源复算
| 项目 | 分子 | 分母 | 结果 | 上限 |
|---|---|---|---|---|
| UB | 4*64*4+64*4 | - | 1280 | 253952 |
| workspace | 56*2*4*2048*4 | - | 3670016 | 1073741824 |
| padding | 256*16*1048576 | 256*4*1048576 | 4.00 | - |
"""
RECORD = {
    "ref": "REF-02",
    "unit": "Cube",
    "device_id": 0,
    "stage": "qk",
    "control": "PASS",
    "outcome": "MATCH",
    "observation": "case n1 agrees",
    "instruction": "device.asc#asc_mmad(",
}


@pytest.fixture
def refs(put):
    put(
        "spec/spec.yaml",
        "math_semantics: {composition: {primitives: [{id: qk, op: gemm}]}}",
    )
    put(
        "env/dsl-env.json",
        dict(
            execution_mode="full", jit_smoke="PASS", python=sys.executable, device_id=0
        ),
    )
    put("design/API.md", DATA)
    return {
        "REF-01": {
            "unit": "Vector",
            "design_status": "DOC_CONFIRMED",
            "phases": ["JIT", "AOT"],
        },
        "REF-02": {"unit": "Cube", "design_status": "UNVERIFIED", "phases": ["JIT"]},
    }


def stub(put, **kwargs):
    """Stand in for a completed device process, not for device semantics."""
    line = json.dumps({**RECORD, **kwargs})
    return put(
        "design/probes/REF-02/probe.py",
        "from pathlib import Path\n"
        "Path('device.asc').write_text('asc_mmad(a, b);')\n"
        f"print('API_PROBE '+{line!r})\n",
    )


def test_probe_is_explicit_and_bound_to_inputs(tmp_path, refs, put):
    source = stub(put)
    with pytest.raises(ValueError, match="missing.*run.log"):
        api.review(tmp_path, refs)
    assert not (source.parent / "device.asc").exists()
    api.probe(tmp_path, "REF-02", refs["REF-02"], run=True)
    chosen = api.review(tmp_path, refs)["REF-02"]
    assert chosen["stage"] == "qk"
    assert chosen["phases"] == ["JIT", "AOT"]
    assert refs["REF-02"]["phases"] == ["JIT"]
    assert chosen["receipt_sha256"] == api.digest(source.parent / "receipt.json")
    put(source, "raise RuntimeError()")
    with pytest.raises(ValueError, match="stale probe"):
        api.review(tmp_path, refs)
    with pytest.raises(subprocess.CalledProcessError):
        api.probe(tmp_path, "REF-02", refs["REF-02"], run=True)
    assert not (source.parent / "receipt.json").exists()


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("unit", "Vector", "target"),
        ("ref", "REF-01", "target"),
        ("device_id", 1, "device"),
        ("outcome", "SKIP", "inconclusive"),
        ("control", "FAIL", "inconclusive"),
        ("instruction", "device.asc#vadd", "missing Cube"),
        ("instruction", "../x.asc#asc_mmad", "invalid probe path"),
    ],
)
def test_probe_rejects_substitution(tmp_path, refs, put, field, value, reason):
    stub(put, **{field: value})
    with pytest.raises(ValueError, match=reason):
        api.probe(tmp_path, "REF-02", refs["REF-02"], run=True)


def test_counterexample_may_only_exclude(tmp_path, refs, put):
    stub(put, outcome="MISMATCH", observation="NaN propagation differs for n2")
    api.probe(tmp_path, "REF-02", refs["REF-02"], run=True)
    with pytest.raises(ValueError, match="failed probe"):
        api.review(tmp_path, refs)
    put("design/API.md", DATA.replace("USE | PROBE", "EXCLUDE | PROBE"))
    assert set(api.review(tmp_path, refs)) == {"REF-01"}
    put("design/API.md", DATA.replace("qk | USE | PROBE", "pv | EXCLUDE | PROBE"))
    with pytest.raises(ValueError, match="wrong probe stage"):
        api.review(tmp_path, refs)


@pytest.mark.parametrize(
    "old,new,reason",
    [
        ("USE | PROBE", "EXCLUDE | STATIC", "requires a probe"),
        ("USE | PROBE", "USE | STATIC", "requires a probe"),
        ("USE | PROBE", "PENDING | PROBE", "unresolved"),
        ("REF-02", "REF-01", "duplicate"),
        ("REF-02", "REF-03", "unknown"),
    ],
)
def test_decision_is_required(tmp_path, refs, put, old, new, reason):
    put("design/API.md", DATA.replace(old, new))
    with pytest.raises(ValueError, match=reason):
        api.review(tmp_path, refs)


def test_each_contraction_is_checked_even_without_probes(tmp_path, refs, put):
    refs["REF-02"]["design_status"] = "DOC_CONFIRMED"
    put("design/API.md", DATA.replace("PROBE", "STATIC"))
    assert set(api.review(tmp_path, refs)) == set(refs)
    put(
        "spec/spec.yaml",
        "math_semantics: {composition: {primitives: [{id: qk, op: gemm}, {id: pv, op: gemm}]}}",
    )
    with pytest.raises(ValueError, match="missing Cube assessment.*pv"):
        api.review(tmp_path, refs)


@pytest.mark.parametrize(
    "old,new,reason",
    [
        ("4.00", "64.00", "padding ratio"),
        ("3670016", "7340032", "expected 3670016 bytes"),
        ("253952", "1000", "exceeds capacity"),
        ("56*2", "-1*2", "invalid quantity"),
        ("56*2", "f()", "invalid quantity"),
        ("256*4*1048576", "0", "invalid padding"),
    ],
)
def test_resource_recalculation(old, new, reason):
    api.budgets(DATA)
    with pytest.raises(ValueError, match=reason):
        api.budgets(DATA.replace(old, new))


@pytest.mark.parametrize(
    "source",
    [
        "// asccube.mmad",
        'module attributes {cannbotdsl.source_snapshots = {"text"="asccube.mmad"}}',
        "asccube.set_mmad_direction",
        "cannbotir.mmad_plan",
        "vadd %1 // asccube.mmad",
    ],
)
def test_cube_needs_an_operation_not_a_source_snapshot(tmp_path, put, source):
    p = put("kernel.mlir", source)
    with pytest.raises(ValueError, match="missing Cube operation"):
        api.check_cube_instruction(tmp_path, "kernel.mlir#mmad")
    p.write_text(source + "\n    asccube.mmad %6[%c0], %4, %5")
    assert api.check_cube_instruction(tmp_path, "kernel.mlir#asccube.mmad") == p


def test_missing_decision_and_missing_replacement(tmp_path, refs, put):
    put(
        "design/API.md",
        DATA.replace("| REF-02 | qk | USE | PROBE | regular blocks |", ""),
    )
    with pytest.raises(ValueError, match="missing API decisions"):
        api.review(tmp_path, refs)
    refs["REF-02"]["design_status"] = "DOC_CONFIRMED"
    put("design/API.md", DATA.replace("PROBE", "STATIC").replace("USE", "EXCLUDE"))
    with pytest.raises(ValueError, match="missing replacement"):
        api.review(tmp_path, refs)
