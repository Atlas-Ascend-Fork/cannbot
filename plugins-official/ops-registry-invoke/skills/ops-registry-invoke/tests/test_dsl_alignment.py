#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Exercise the shared loader, dependencies, recovery and phase wiring."""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import dsl_subgraph as graph
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / "workflows/dsl-op-develop.yaml").read_text()
FLOW = yaml.safe_load(WORKFLOW)
NODES = {n["id"]: n for n in FLOW["nodes"]}
MERGE = "migrate-prototype-to-aot"
PRE = "dsl-blackbox-preflight"
PHASES = ["blackbox-" + s for s in "smoke l0 l1 l2 determinism".split()]


def test_workflow_contract():
    validate = "import sys,yaml,get_task; sys.exit(get_task.validate_workflow(yaml.safe_load(sys.stdin)))"
    subprocess.run(
        [sys.executable, "-c", validate],
        cwd=ROOT.parent / "workflow-orchestrator/scripts",
        input=WORKFLOW,
        text=True,
        check=True,
    )
    ttk = NODES["verify-ops-test-kit"]
    assert set(ttk["depends_on"]) == {"setup-ops-test-kit", "env-dsl-check"}
    assert '"$PY" -m ttk aclnn' in str(ttk["approach"])
    assert "--seal-design" in NODES["fix-findings"]["approach"][-1]
    assert "setup-xpu-server" in NODES["gen-golden"]["depends_on"]
    for node in (
        "setup-dsl-op-package",
        "init-design-dir",
        "gen-golden",
        "setup-xpu-server",
    ):
        assert "validate-precision" in NODES[node]["depends_on"]
    inputs = {"whitebox-branches", "blackbox-gen", "setup-dsl-op-package"}
    assert set(NODES[MERGE]["depends_on"]) == inputs
    upstream = {"gen-golden", "verify-ops-test-kit"}
    assert set(NODES["blackbox-gen"]["depends_on"]) == upstream
    for stage in ("design", "whitebox"):
        assert NODES[stage + "-branches"]["file"] == f".workflow/{stage}-sub-graph.yaml"
    assert NODES["write-design-api"]["depends_on"] == ["write-design-aclnn-contract"]
    assert NODES["write-design-branch-catalog"]["depends_on"] == ["write-design-api"]
    assert NODES["write-design-whitebox-plan"]["depends_on"] == [
        "write-design-branch-catalog"
    ]
    assert NODES["write-design-api"]["on_exhaust"] == "exit"


def test_stage_resources_are_local_and_visible_to_both_roles():
    assert "references/" not in FLOW["system_prompt"]
    branches = [graph.design_task("tile"), *graph.whitebox_tasks("tile", range(110))]
    for node in [*NODES.values(), *branches]:
        if node["task_type"] == "subgraph":
            continue
        # Verifiers receive Goal and Acceptance but never Approach.
        shared = " ".join(node["goal"] + node["acceptance"])
        for name in re.findall(
            r"\$(CHECK|DSL_SCRIPTS|BASIS|DEFAULTS|ST_CHECK|COMMON)\b", str(node)
        ):
            assert name + "=" in shared, node["id"]
        for script in re.findall(r"\b(dsl_\w+\.(?:py|sh))\b", str(node)):
            assert (ROOT / "scripts" / script).is_file(), (node["id"], script)
    assert "op-develop.yaml" in str(NODES["gen-golden"]["goal"])
    assert all("dsl_run_phase.sh" in str(NODES[key]["goal"]) for key in PHASES)
    assert all("dsl_run_phase.sh" not in str(node) for node in branches)


def test_installed_order_and_recovery():
    chain = [
        "publish-opkit-package",
        "aclnn-impl",
        "replay-merged-whitebox",
        PRE,
        "install-clean-vendor",
        *PHASES,
        "e2e-blackbox",
    ]
    previous = MERGE
    for task in chain:
        assert previous in NODES[task]["depends_on"]
        assert NODES[task]["max_retries"] == 2
        previous = task
    targets = {}
    for task in [*chain, "docs-consistency-check"]:
        if task != PRE:
            targets[task] = MERGE
    targets["generate-spec"] = "analyze-requirements"
    assert {
        k: n["rollback_to"]
        for k, n in NODES.items()
        if n.get("on_exhaust") == "rollback"
    } == targets
    for task in (PRE, "blackbox-gen", "validate-precision"):
        assert NODES[task]["on_exhaust"] == "exit"
    assert NODES["deliver"]["depends_on"] == ["docs-consistency-check"]


def test_validation_commands():
    gates = {
        "detect-npu-arch": "platform npu-arch.json",
        "generate-spec": "--policy-only",
        "validate-precision": "--spec-only",
        "gen-golden": "--golden-only",
        "blackbox-gen": "dsl_check_generated.py",
        MERGE: '"$BASIS" jit',
        "publish-opkit-package": "dsl_release.py",
        "replay-merged-whitebox": "dsl_replay.py",
        PRE: "dsl_preflight.py",
        "e2e-blackbox": "dsl_postcheck.py",
        "docs-consistency-check": "--probes",
        "deliver": '"$BASIS" release',
    }
    for key, command in gates.items():
        assert command in str(NODES[key]["acceptance"]), key
    assert "$COMMON/preflight.py" in str(NODES[PRE]["approach"])
    for key in PHASES:
        phase = key.removeprefix("blackbox-")
        assert f'bash "$DSL_SCRIPTS/dsl_run_phase.sh" {phase} ' in str(
            NODES[key]["approach"]
        )
        assert set(re.findall(r"\$DSL_SCRIPTS/([\w.]+)", str(NODES[key]))) == {
            "dsl_run_phase.sh"
        }


@pytest.mark.parametrize("phase", ["execute", "verify"])
def test_execution_unit_choices_reach_both_roles(phase, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parent / "workflow-orchestrator/scripts"))
    from get_task import build_prompt

    def prompt(node):
        return build_prompt(node, phase, str(tmp_path), "DSL operator")

    overview = prompt(NODES["write-design-dsl-overview"])
    guide_path = "references/dsl-execution-units.md"
    assert (ROOT / guide_path).is_file()
    for key in (
        "write-design-dsl-overview",
        "write-design-api",
        "write-design-branch-catalog",
    ):
        assert f"$SKILLS/ops-registry-invoke/{guide_path}" in prompt(NODES[key])
    api = prompt(NODES["write-design-api"])
    assert (ROOT / "references/dsl-api-review.md").is_file()
    assert "references/dsl-api-review.md" in api
    assert "fused_composite/fa/patterns.md" in api
    assert '"$BASIS" api' in api
    assert '"$BASIS" api' in prompt(NODES["write-design-branch-catalog"])
    assert '"$BASIS" catalog' in prompt(NODES["write-design-branch-catalog"])
    assert "EXCLUDE" in prompt(NODES["write-design-whitebox-plan"])
    for guide in ("stage-cost-model.md", "cv-fusion.md"):
        assert guide in overview
    assert "Vector-only contraction" in overview
    assert "execution unit" in prompt(graph.design_task("tile"))
    assert "execution unit" in prompt(graph.whitebox_tasks("tile")[1])
    for stage in ("publish-opkit-package", "code-review"):
        assert "mixed coreType" in prompt(NODES[stage])


def test_precision_contract_is_visible_to_executors_and_verifiers():
    def shared(key):
        return " ".join(NODES[key]["goal"] + NODES[key]["acceptance"])

    golden = shared("gen-golden")
    assert "cannbot-dsl-test-generator/references/golden.md" in golden
    assert "math_semantics" in golden and "float64-promoted" in golden
    cases = shared("blackbox-gen")
    assert "correlated-inputs.md" in cases and "dsl_preflight.execution" in cases
    assert "NaN/Inf" in cases and "cases.md" in cases
    for key in (
        "blackbox-smoke",
        "blackbox-l0",
        "blackbox-l1",
        "docs-consistency-check",
    ):
        assert "ascendc-precision-debug" in shared(key)
    assert "ascendc-precision-debug" not in shared("blackbox-l2")


@pytest.mark.parametrize("keys", ["", "x,x", "../x", "x && ls", "x\nbranch-keys: y"])
def test_bad_key(keys):
    with pytest.raises(ValueError):
        graph.branch_keys("branch-keys: " + keys)


@pytest.mark.parametrize(
    "count,steps", [(20, []), (21, [20]), (100, [20]), (101, [20, 50])]
)
def test_branch_chain(count, steps):
    catalog = "branch-keys: tile, empty"
    plan = "case-ids: " + json.dumps(
        {"tile": [str(i) for i in range(count)], "empty": ["e"]}
    )
    designs = graph.build_graph("design", catalog)["nodes"]
    assert len(designs) == 2 and not any(n["depends_on"] for n in designs)
    nodes = graph.build_graph("whitebox", catalog, plan)["nodes"]
    tile, empty = nodes[:-3], nodes[-3:]
    for key, chain in (("tile", tile), ("empty", empty)):
        previous = []
        for node in chain:
            assert node["depends_on"] == previous and node["on_exhaust"] == "exit"
            assert f"branches/{key}/" in str(node["out_of_scope"])
            previous = [node["id"]]
        assert chain[-1]["id"].endswith("100pct")
        assert f"--branch {key} --record" in str(chain[-1]["approach"])
    prefixes = tile[2:-1]
    assert len(prefixes) == len(steps)
    for node, pct in zip(prefixes, steps):
        assert f"--limit {(count * pct + 99) // 100}" in str(node["approach"])


@pytest.mark.skipif(
    sys.version_info < (3, 11), reason="PYTHONSAFEPATH requires Python 3.11"
)
def test_probe_cannot_import_sibling_instead_of_stdlib(tmp_path, put):
    proto = graph.whitebox_tasks("tile")[1]
    prefix = "From $WORK_DIR run each probe with "
    step = next(s for s in proto["approach"] if s.startswith(prefix))
    command = step.removeprefix(prefix).split(". ", 1)[0].replace("<name>", "check")
    folder = "branches/tile/proto/probes"
    put(f"{folder}/bisect.py", "raise RuntimeError('shadowed bisect')")
    put(f"{folder}/probe_check.py", "import bisect\nprint(bisect.bisect([1, 3], 2))")
    tokens = shlex.split(command)
    run_env = dict(os.environ, PY=sys.executable)
    while tokens and "=" in tokens[0] and tokens[0].split("=", 1)[0].isidentifier():
        key, value = tokens.pop(0).split("=", 1)
        run_env[key] = value
    argv = [sys.executable if tok == "$PY" else tok for tok in tokens]
    argv[0] = shutil.which(argv[0]) or argv[0]
    result = subprocess.run(
        argv,
        cwd=tmp_path,
        env=run_env,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert result.stdout.strip() == "1"


@pytest.mark.parametrize("stage", ["design", "whitebox"])
def test_graph_drift(stage, tmp_path, put, monkeypatch, run_cli):
    put("design/BranchCatalog.md", "branch-keys: x")
    put("design/WhiteboxPlan.md", 'case-ids: {"x":["a"]}')
    path = tmp_path / f".workflow/{stage}-sub-graph.yaml"
    path.parent.mkdir()
    cmd = ["dsl_subgraph.py", stage, "--work-dir", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", cmd)
    graph.main()
    cmd.append("--check")
    graph.main()
    path.write_text("nodes: []")
    result = run_cli("dsl_subgraph.py", stage, "--work-dir", str(tmp_path), "--check")
    assert result.returncode == 2 and path.read_text() == "nodes: []"
