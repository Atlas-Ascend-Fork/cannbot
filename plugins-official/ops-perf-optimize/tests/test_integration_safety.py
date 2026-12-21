# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

from __future__ import annotations

import importlib.util
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

import pytest

from test_git_validator_clis import fixture_pair, fixture_args


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "ops-perf-optimize-workflow"
    / "scripts"
    / "validate_integration_safety.py"
)
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("validate_integration_safety", SCRIPT)
assert SPEC and SPEC.loader
SAFETY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SAFETY)


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def validate_scope(declaration, baseline, candidate, *args, **kwargs):
    return SAFETY.validate_scope(
        declaration, *fixture_pair(baseline, candidate), *args, **kwargs
    )


def roots(tmp_path: Path) -> tuple[Path, Path]:
    baseline = tmp_path / "baseline"
    candidate = tmp_path / "candidate"
    for root in (baseline, candidate):
        write(root, "op_host/config/ascend910b/op.json", "{}\n")
        write(root, "op_host/config/ascend950/op.json", "{}\n")
        write(
            root,
            "op_host/peer_tiling.cpp",
            "if (soc == ASCEND950) { return Arch35Tiling(); }\nreturn LegacyTiling();\n",
        )
        write(
            root,
            "op_kernel/legacy_kernel.hpp",
            "// legacy kernel remains reachable for non-target SoCs\n",
        )
    write(
        baseline,
        "op_host/test_tiling.cpp",
        "if (soc == ASCEND910B) { return LegacyTiling(); }\nreturn LegacyTiling();\n",
    )
    write(
        candidate,
        "op_host/test_tiling.cpp",
        "if (soc == ASCEND950) { return Arch35Tiling(); }\nreturn LegacyTiling();\n",
    )
    return baseline, candidate


def scope(*, routes: bool) -> dict:
    value = {
        "schema_version": 2,
        "target_socs": ["Ascend950"],
        "verified_socs": ["Ascend950"],
        "supported_socs": [
            {"name": "Ascend910B", "evidence": ["op_host/config/ascend910b/op.json"]},
            {"name": "Ascend950", "evidence": ["op_host/config/ascend950/op.json"]},
        ],
        "project_isolation_style": {
            "kind": "soc-version-route+arch-directory",
            "target_path_markers": ["arch35", "ascend950"],
            "target_route_tokens": ["ASCEND950", "arch35"],
            "evidence": ["op_host/peer_tiling.cpp:1"],
        },
        "shared_file_routes": {},
    }
    if routes:
        value["shared_file_routes"] = {
            "op_host/test_tiling.cpp": {
                "target_guard": ["op_host/test_tiling.cpp:1"],
                "non_target_fallback": ["op_host/test_tiling.cpp:2"],
            }
        }
    return value


def test_unverified_soc_requires_route_and_fallback_for_changed_shared_code(
    tmp_path: Path,
) -> None:
    baseline, candidate = roots(tmp_path)
    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    report = validate_scope(scope(routes=False), baseline, candidate, candidate_safety)
    assert report["decision"] == "fail"
    assert report["unverified_socs"] == ["Ascend910B"]
    assert report["changed_shared_generation_files"] == ["op_host/test_tiling.cpp"]
    assert "lacks SoC-isolation evidence" in report["failures"][0]


def test_target_guard_plus_non_target_fallback_passes_generation_isolation(
    tmp_path: Path,
) -> None:
    baseline, candidate = roots(tmp_path)
    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    report = validate_scope(scope(routes=True), baseline, candidate, candidate_safety)
    assert report["decision"] == "pass"
    assert report["isolation_required"] is True
    assert not report["candidate_safety"]["changed_public_contract_files"]


@pytest.fixture
def standalone_project(tmp_path, monkeypatch):
    baseline, candidate = roots(tmp_path)
    value = scope(routes=False)
    sku = "Ascend950PR_9579"
    sdk = tmp_path / "sdk"
    configs = sdk / f"{platform.machine()}-linux/data/platform_config"
    for full, short, arch in [
        (sku, "Ascend950", "3510"),
        ("Ascend910A", "Ascend910", "1001"),
        ("Ascend350_354f", "Ascend350", "3510"),
        ("Ascend910B", "Ascend910", "1001"),
        ("Ascend910B1", "Ascend910B", "2201"),
        ("Ascend910_9392", "Ascend910_93", "2201"),
    ]:
        write(
            configs,
            full + ".ini",
            f"[version]\nSoC_version={full}\nShort_SoC_version={short}\nNpuArch={arch}\n",
        )
    monkeypatch.delenv("ASCEND_HOME_PATH", raising=False)
    preflight = tmp_path / "preflight.json"
    preflight.write_text(
        json.dumps(
            {"checks": [{"name": "cann-env", "status": "ok", "detail": str(sdk)}]}
        )
    )
    safety = SAFETY.validate_candidate_safety(*fixture_pair(baseline, candidate))

    return baseline, candidate, value, preflight, safety


def test_standalone_sku_and_arch_match(standalone_project):
    baseline, candidate, value, preflight, safety = standalone_project
    sku = "Ascend950PR_9579"

    def check(target, declaration):
        value.update(target_socs=[target], verified_socs=[target])
        value["supported_socs"] = [
            {"name": declaration, "evidence": ["CMakeLists.txt:1"]}
        ]
        for root in (baseline, candidate):
            write(
                root,
                "CMakeLists.txt",
                f"set(COMPILE_TARGET {declaration.replace('Ascend950', 'Ascend 950')})\n",
            )
        return validate_scope(
            value, baseline, candidate, safety, [target], preflight=preflight
        )

    for target, declaration in (
        (sku, "dav-3510"),
        (sku, "Ascend950"),
        ("Ascend910B1", "dav-2201"),
        ("Ascend910B", "dav-1001"),
    ):
        result = check(target, declaration)
        assert result["decision"] == "pass"
        assert result["verified_socs"] == [target]
        assert result["unverified_socs"] == []
        assert not result["isolation_required"]
    for target, declaration in (
        (sku, "Ascend910B"),
        ("Ascend910B1", "Ascend910B"),
        ("Ascend910B", "dav-2201"),
        ("UnknownSKU", "dav-3510"),
    ):
        with pytest.raises(SAFETY.ContractError, match="absent from supported_socs"):
            check(target, declaration)


def test_standalone_short_name_also_covers_its_socversion_enum(standalone_project):
    baseline, candidate, value, preflight, safety = standalone_project
    value["supported_socs"] = [{"name": "Ascend950", "evidence": ["decl.cpp:1"]}]
    for root in (baseline, candidate):
        write(root, "decl.cpp", "auto a = SocVersion::ASCEND950; // Ascend950\n")
    result = validate_scope(value, baseline, candidate, safety, preflight=preflight)
    assert result["verified_socs"] == ["Ascend950"]
    assert result["unverified_socs"] == []
    assert not result["isolation_required"]


def test_standalone_declaration_identity(standalone_project):
    baseline, candidate, value, preflight, safety = standalone_project
    value.update(target_socs=["Ascend910A"], verified_socs=["Ascend910A"])
    for root in (baseline, candidate):
        write(root, "decl.cpp", "auto a = SocVersion::ASCEND910B;\n")
        write(root, "targets.txt", "Ascend910A\n")
        write(root, "CMakeLists.txt", "set(SOC_VERSION Ascend910B1)\n")
    value["supported_socs"] = [{"name": "Ascend910", "evidence": ["CMakeLists.txt:1"]}]
    with pytest.raises(SAFETY.ContractError, match="does not name"):
        validate_scope(value, baseline, candidate, safety, preflight=preflight)
    value["supported_socs"] = [
        {"name": "Ascend910A", "evidence": ["targets.txt:1"]},
        {"name": "Ascend910B", "evidence": ["decl.cpp:1"]},
    ]
    assert validate_scope(value, baseline, candidate, safety, preflight=preflight)[
        "isolation_required"
    ]
    value.update(target_socs=["Ascend910B"], verified_socs=["Ascend910B"])
    value["supported_socs"] = value["supported_socs"][1:]
    with pytest.raises(SAFETY.ContractError, match="absent from supported_socs"):
        validate_scope(value, baseline, candidate, safety, preflight=preflight)
    for target, accepted in (("Ascend910_9392", True), ("Ascend910B", False)):
        value.update(target_socs=[target], verified_socs=[target])
        if accepted:
            assert (
                validate_scope(value, baseline, candidate, safety, preflight=preflight)[
                    "decision"
                ]
                == "pass"
            )
        else:
            with pytest.raises(SAFETY.ContractError):
                validate_scope(value, baseline, candidate, safety, preflight=preflight)

    write(baseline, "legacy.txt", "Ascend910B")
    value["supported_socs"][0]["evidence"].append("legacy.txt:1")
    for target in ("Ascend910B1", "Ascend910B"):
        value.update(target_socs=[target], verified_socs=[target])
        result = validate_scope(value, baseline, candidate, safety, preflight=preflight)
        assert result["isolation_required"] and result["decision"] == "fail"


def test_standalone_isolation_by_arch(standalone_project):
    baseline, candidate, value, preflight, safety = standalone_project
    sku = "Ascend950PR_9579"
    value.update(target_socs=[sku], verified_socs=[sku])
    write(baseline, "CMakeLists.txt", "set(ARCH dav-3510)")
    value["supported_socs"] = [{"name": "dav-3510", "evidence": ["CMakeLists.txt:1"]}]
    for root in (baseline, candidate):
        write(root, "targets.txt", "Ascend350_354f\n")
    value["supported_socs"].append(
        {"name": "Ascend350_354f", "evidence": ["targets.txt:1"]}
    )
    result = validate_scope(
        value, baseline, candidate, safety, [sku], preflight=preflight
    )
    assert result["unverified_socs"] == ["Ascend350_354f"]
    assert not result["isolation_required"]
    value["supported_socs"].append(
        {"name": "Ascend910B", "evidence": ["op_host/config/ascend910b/op.json"]}
    )
    result = validate_scope(
        value, baseline, candidate, safety, [sku], preflight=preflight
    )
    assert result["isolation_required"] and result["decision"] == "fail"


def test_archived_review_does_not_shadow_registered_report(tmp_path):
    from test_merge_equivalence_gate import equivalence, manifest, report, reused_gate
    from workflow_state import _verify_stage_evidence, artifact_identity

    manifest_path = manifest(tmp_path)
    payload = json.loads(manifest_path.read_text())
    payload["configuration"]["code_review_skill"] = "ascendc-code-review"
    manifest_path.write_text(json.dumps(payload))
    paths = [
        report(tmp_path),
        equivalence(tmp_path),
        Path(reused_gate(tmp_path, manifest_path)),
    ]
    review = tmp_path / "integration/code-review.md"
    archived = tmp_path / "archive/code-review.md"
    for path in (review, archived):
        path.parent.mkdir(exist_ok=True)
        path.write_text("Reviewed")
    state = {
        "manifest": artifact_identity(manifest_path),
        "code_review_skill": "ascendc-code-review",
    }
    shadow_gate = archived.parent / paths[-1].name
    shadow_gate.write_text("{}")
    paths.append(shadow_gate)
    for reports in ([review, archived], [archived, review], [archived]):
        record = {
            "status": "complete",
            "artifacts": [artifact_identity(p) for p in paths + reports],
        }
        invalid = []
        _verify_stage_evidence(state, "phase.integration", record, invalid)
        assert bool(invalid) == (review not in reports)


def test_cli_rejects_shared_helper_edit_outside_host_and_kernel(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    write(baseline, "common/helper.h", "constexpr int block = 128;\n")
    write(candidate, "common/helper.h", "constexpr int block = 256;\n")
    base, changed = fixture_pair(baseline, candidate)
    isolation_scope = {
        "schema_version": 2,
        "target_socs": ["Ascend950"],
        "baseline_commit": base.commit,
        "editable_ranges": {
            "op_host/test_tiling.cpp": [
                {
                    "start": 1,
                    "end": 1,
                    "kind": "routing",
                    "reason": "Target dispatch only",
                }
            ]
        },
        "new_files": {},
    }
    command = [
        sys.executable,
        str(SCRIPT),
        *fixture_args(base, changed),
    ]
    for name, value in {
        "scope": scope(routes=True),
        "isolation-scope": isolation_scope,
        "manifest": {"configuration": {"target_socs": ["Ascend950"]}},
    }.items():
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        command.extend([f"--{name}", str(path)])
    out = tmp_path / "gate.json"
    command.extend(["--out", str(out)])
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 1, result.stderr
    gate = json.loads(out.read_text())
    assert gate["decision"] == "fail"
    assert any(
        "common/helper.h" in error for error in gate["source_isolation"]["failures"]
    )
    write(candidate, "common/helper.h", "constexpr int block = 128;\n")
    command[command.index("--candidate-rev") + 1] = fixture_pair(baseline, candidate)[
        1
    ].commit
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert json.loads(out.read_text())["source_isolation"]["decision"] == "pass"


def test_scope_target_soc_must_match_run_manifest(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    try:
        validate_scope(
            scope(routes=True),
            baseline,
            candidate,
            candidate_safety,
            ["Ascend910B"],
        )
    except SAFETY.ContractError as error:
        assert "RUN_MANIFEST" in str(error)
    else:
        raise AssertionError("integration scope cannot switch the frozen target SoC")


def test_supported_soc_list_cannot_omit_uncommented_add_config(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    for root in (baseline, candidate):
        write(
            root,
            "op_host/test_def.cpp",
            'this->AICore().AddConfig("ascend910b");\n'
            'this->AICore().AddConfig("ascend950");\n'
            '// this->AICore().AddConfig("commented_soc");\n',
        )
    value = scope(routes=True)
    value["supported_socs"] = [value["supported_socs"][1]]
    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    try:
        validate_scope(value, baseline, candidate, candidate_safety)
    except SAFETY.ContractError as error:
        assert "exactly match uncommented AddConfig" in str(error)
        assert "ascend910b" in str(error)
        assert "commented_soc" not in str(error)
    else:
        raise AssertionError(
            "supported_socs cannot hide a declared non-target generation"
        )


def test_supported_soc_evidence_must_name_the_soc(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    value = scope(routes=True)
    value["supported_socs"][0]["evidence"] = ["op_kernel/legacy_kernel.hpp"]
    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    try:
        validate_scope(value, baseline, candidate, candidate_safety)
    except SAFETY.ContractError as error:
        assert "does not name Ascend910B" in str(error)
    else:
        raise AssertionError("unrelated files cannot prove SoC support")


def test_route_evidence_must_be_local_to_each_changed_file(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    value = scope(routes=True)
    value["shared_file_routes"]["op_host/test_tiling.cpp"]["target_guard"] = [
        "op_host/peer_tiling.cpp:1"
    ]
    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    try:
        validate_scope(value, baseline, candidate, candidate_safety)
    except SAFETY.ContractError as error:
        assert "must point into changed file" in str(error)
    else:
        raise AssertionError(
            "unrelated target guards cannot justify a changed shared file"
        )


def test_integration_gate_rejects_interface_drift(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    for root, dtype in ((baseline, "DT_FLOAT16"), (candidate, "DT_FLOAT16, DT_INT32")):
        write(root, "op_host/op_api/aclnn_test.cpp", f"supported = {{{dtype}}};\n")
    value = scope(routes=True)

    candidate_safety = SAFETY.validate_candidate_safety(
        *fixture_pair(baseline, candidate)
    )
    report = validate_scope(value, baseline, candidate, candidate_safety)
    assert report["decision"] == "fail"
    assert report["candidate_safety"]["changed_public_contract_files"] == [
        "op_host/op_api/aclnn_test.cpp"
    ]


def external_scope(tmp_path: Path) -> tuple[dict, dict]:
    declaration = tmp_path / "upstream-README.md"
    declaration.write_text(
        "Ascend910B and Ascend950 supported. ASCEND950 arch35 isolated route.\n"
    )
    receipt = {
        "kind": "external_dsl_declaration",
        "path": str(declaration),
        "sha256": hashlib.sha256(declaration.read_bytes()).hexdigest(),
    }
    value = scope(routes=True)
    for entry in value["supported_socs"]:
        entry["evidence"] = [receipt]
    value["project_isolation_style"]["evidence"] = [receipt]
    return value, receipt


def test_dsl_external_sha_declarations_preserve_route_gate(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    value, receipt = external_scope(tmp_path)
    safety = SAFETY.validate_candidate_safety(*fixture_pair(baseline, candidate))
    report = validate_scope(value, baseline, candidate, safety, backend="cannbot_dsl")
    assert report["decision"] == "pass"
    assert report["external_declaration_receipts"] == [
        {"path": receipt["path"], "sha256": receipt["sha256"]}
    ]
    value["shared_file_routes"] = {}
    assert (
        validate_scope(value, baseline, candidate, safety, backend="cannbot_dsl")[
            "decision"
        ]
        == "fail"
    )


def test_external_declarations_require_manifest_dsl_backend(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    value, _receipt = external_scope(tmp_path)
    value["backend"] = "cannbot_dsl"  # Scope cannot override the caller/manifest.
    safety = SAFETY.validate_candidate_safety(*fixture_pair(baseline, candidate))
    with pytest.raises(SAFETY.ContractError, match="manifest backend cannbot_dsl"):
        validate_scope(value, baseline, candidate, safety)


@pytest.mark.parametrize(
    "defect", ["modified", "missing", "relative", "digest", "kind", "unnamed"]
)
def test_external_dsl_declaration_invalid_receipts_fail(
    tmp_path: Path, defect: str
) -> None:
    baseline, candidate = roots(tmp_path)
    value, receipt = external_scope(tmp_path)
    path = Path(receipt["path"])
    if defect == "modified":
        path.write_text(path.read_text() + "changed\n")
    elif defect == "missing":
        path.unlink()
    elif defect == "relative":
        receipt["path"] = "upstream-README.md"
    elif defect == "digest":
        receipt["sha256"] = ""
    elif defect == "kind":
        receipt["kind"] = "unbound"
    elif defect == "unnamed":
        path.write_text("Unrelated statement.\n")
        receipt["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    safety = SAFETY.validate_candidate_safety(*fixture_pair(baseline, candidate))
    with pytest.raises(SAFETY.ContractError):
        validate_scope(value, baseline, candidate, safety, backend="cannbot_dsl")


def test_external_file_name_cannot_prove_soc_support(tmp_path: Path) -> None:
    baseline, candidate = roots(tmp_path)
    value, receipt = external_scope(tmp_path)
    path = tmp_path / "Ascend910B-Ascend950-ARCH35.md"
    path.write_text("No hardware support declarations.\n")
    receipt.update(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    safety = SAFETY.validate_candidate_safety(*fixture_pair(baseline, candidate))
    with pytest.raises(SAFETY.ContractError, match="does not name"):
        validate_scope(value, baseline, candidate, safety, backend="cannbot_dsl")


def test_registered_target_uses_the_sdk_short_name_only(standalone_project):
    baseline, candidate, value, preflight, safety = standalone_project

    def check(sku, *registered, sdk=preflight):
        value["target_socs"] = value["verified_socs"] = [sku]
        path = "op_host/op_def.cpp"
        for root in (baseline, candidate):
            write(
                root,
                path,
                "".join(f'this->AICore().AddConfig("{s}");\n' for s in registered),
            )
        value["supported_socs"] = [{"name": s, "evidence": [path]} for s in registered]
        return validate_scope(value, baseline, candidate, safety, [sku], preflight=sdk)

    sku = "Ascend950PR_9579"
    result = check(sku, "ascend950")
    assert result["decision"] == "pass" and result["verified_socs"] == [sku]
    assert not result["unverified_socs"]
    assert check(sku, sku)["decision"] == "pass"
    other = check(sku, "ascend950", "Ascend350_354f")
    assert other["isolation_required"] and other["unverified_socs"] == [
        "Ascend350_354f"
    ]
    assert other["decision"] == "fail"  # shared changes still need explicit fallback
    for target, registered in (
        (sku, "Ascend350_354f"),  # same architecture
        (sku, "Ascend950PR_9578"),
        ("Ascend950PR_not_a_product", "ascend950"),
        ("Ascend910B1", "Ascend910B"),  # the short name is also another arch's full SKU
    ):
        with pytest.raises(SAFETY.ContractError, match="absent from supported_socs"):
            check(target, registered)
    absent = preflight.parent / "missing-sdk.json"
    absent.write_text(
        json.dumps(
            {
                "checks": [
                    {
                        "name": "cann-env",
                        "status": "ok",
                        "detail": str(preflight.parent / "absent"),
                    }
                ]
            }
        )
    )
    with pytest.raises(SAFETY.ContractError, match="absent from supported_socs"):
        check(sku, "ascend950", sdk=absent)
