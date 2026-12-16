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

import csv
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL = (
    ROOT / "skills" / "ops-perf-optimize-workflow" / "scripts" / "prepare_case_sets.py"
)
STATE_TOOL = (
    ROOT / "skills" / "ops-perf-optimize-workflow" / "scripts" / "workflow_state.py"
)
sys.path.insert(0, str(TOOL.parent))

from prepare_case_sets import _validate_objective, load_request  # noqa: E402


def write_cases(path: Path, count: int, *, include_l1: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["case_id", "shape", "dtype", "mode", "level"]
        )
        writer.writeheader()
        for index in range(count):
            writer.writerow(
                {
                    "case_id": f"case-{index:03d}",
                    "shape": f"[{1 if index % 7 == 0 else index + 2}, {16 if index % 2 == 0 else 17}]",
                    "dtype": "float16" if index % 3 else "float32",
                    "mode": "tail" if index % 2 else "aligned",
                    "level": "L1" if include_l1 and index == count - 1 else "L0",
                }
            )


def write_competitor(path: Path, count: int, *, alias_columns: bool = False) -> None:
    id_field = "testcase_name" if alias_columns else "case_id"
    time_field = "gpu_time_us" if alias_columns else "gpu_total_us"
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=[id_field, time_field])
        writer.writeheader()
        for index in range(count):
            writer.writerow(
                {id_field: f"case-{index:03d}", time_field: str(index + 1.5)}
            )


def run(*args: str | Path) -> dict:
    result = subprocess.run(
        [sys.executable, str(TOOL), *(str(arg) for arg in args)],
        check=True,
        text=True,
        capture_output=True,
    )
    return json.loads(result.stdout)


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def create_request(
    path: Path,
    code: Path,
    performance: Path | None,
    *,
    functional_mode: str | None = "reuse_performance",
    functional_cases: Path | None = None,
    confirmed_by: str = "user",
    extra: tuple[str, ...] = (),
) -> dict:
    args: list[str | Path] = [
        "create-request",
        "--confirmed-by",
        confirmed_by,
        "--request",
        path,
        "--operator-name",
        "test_op",
        "--target-soc",
        "Ascend950",
        "--code-dir",
        code,
        "--python-executable",
        sys.executable,
        "--cann-env-command",
        "inherit",
        *extra,
    ]
    if functional_mode:
        args.extend(("--functional-mode", functional_mode))
    if performance:
        args.extend(("--performance-cases", performance))
    if functional_cases:
        args.extend(("--functional-cases", functional_cases))
    return run(*args)


@pytest.mark.parametrize("confirmed_by", ["user", "Agent（用户授权全自动执行）"])
def test_large_performance_selection_is_deterministic_and_confirmed_explicitly(
    tmp_path: Path,
    confirmed_by: str,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    cases = tmp_path / "performance.csv"
    write_cases(cases, 60)
    request = tmp_path / "optimization-request.json"
    result = create_request(request, code, cases, confirmed_by=confirmed_by)
    assert result["summary"]["confirmation"]["confirmed_by"] == confirmed_by
    assert result["summary"]["optimization_objective"] == {
        "mode": "fixed_rounds",
        "rounds": 5,
    }
    assert result["summary"]["target_socs"] == ["Ascend950"]
    assert "precision_diagnosis_policy" not in result["summary"]
    assert result["summary"]["python"]["executable"] == str(
        Path(sys.executable).resolve()
    )
    assert result["summary"]["cann"]["setup_command"] == "inherit"
    assert "precision_diagnosis_policy" not in load(request)
    assert run("validate-request", "--request", request)["status"] == "valid"

    selections = []
    for name in ("run-a", "run-b"):
        output = tmp_path / name
        result = run(
            "freeze",
            "--output-dir",
            output,
            "--request",
            request,
        )
        assert result["confirmation"] == "pending"
        manifest = load(output / "run-manifest.json")
        assert manifest["collections"]["performance_full"]["count"] == 60
        tuning = manifest["collections"]["performance_tuning"]
        assert tuning["count"] == 50
        assert tuning["selection"]["algorithm"] == "coverage-v1"
        assert tuning["selection"]["confirmation"] == "pending"
        assert manifest["configuration"]["optimization_objective"]["rounds"] == 5
        assert manifest["configuration"]["target_socs"] == ["Ascend950"]
        assert load(output / "optimization-request.json") == load(request)
        selections.append([item["case_id"] for item in tuning["selection"]["selected"]])
    assert selections[0] == selections[1]

    manifest_path = tmp_path / "run-a" / "run-manifest.json"
    run("confirm-performance", "--manifest", manifest_path, "--by", confirmed_by)
    selection = load(manifest_path)["collections"]["performance_tuning"]["selection"]
    assert selection["confirmation"] == "confirmed"
    assert selection["confirmed_by"] == confirmed_by


def test_existing_inventory_freezes_full_set_and_selects_only_l0(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    performance = tmp_path / "performance.csv"
    functional = tmp_path / "functional.csv"
    write_cases(performance, 5)
    write_cases(functional, 46, include_l1=True)
    output = tmp_path / "run"
    request = tmp_path / "existing-request.json"
    create_request(
        request,
        code,
        performance,
        functional_mode="existing",
        functional_cases=functional,
    )

    run(
        "freeze",
        "--output-dir",
        output,
        "--request",
        request,
    )
    manifest = load(output / "run-manifest.json")
    assert manifest["configuration"]["precision_diagnosis_policy"] == "persistent"
    assert manifest["collections"]["functional_full"]["count"] == 46
    acceptance = manifest["collections"]["functional_acceptance"]
    assert acceptance["count"] == 40
    assert acceptance["selection"]["l0_count"] == 45
    with (output / "baseline" / "functional-acceptance-cases.csv").open(
        encoding="utf-8"
    ) as stream:
        assert {row["level"] for row in csv.DictReader(stream)} == {"L0"}


def test_generate_mode_attaches_inventory_without_a_second_manifest(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    performance = tmp_path / "performance.csv"
    generated = tmp_path / "generated.csv"
    write_cases(performance, 3)
    write_cases(generated, 4, include_l1=True)
    output = tmp_path / "run"
    request = tmp_path / "generate-request.json"
    create_request(request, code, performance, functional_mode="generate")

    run(
        "freeze",
        "--output-dir",
        output,
        "--request",
        request,
    )
    manifest_path = output / "run-manifest.json"
    assert load(manifest_path)["functional_preparation"]["status"] == "pending"
    run(
        "attach-functional",
        "--manifest",
        manifest_path,
        "--functional-cases",
        generated,
    )
    manifest = load(manifest_path)
    assert manifest["functional_preparation"]["status"] == "complete"
    assert manifest["collections"]["functional_full"]["count"] == 4
    assert manifest["collections"]["functional_acceptance"]["count"] == 3
    assert not (output / "functional-preparation.json").exists()
    assert not (output / "functional-acceptance-selection.json").exists()


def _assert_target_request(payload: dict) -> None:
    assert payload["optimization_objective"] == {
        "mode": "target",
        "scope": "aggregate",
        "metric": "effective_geomean_speedup",
        "comparison": "ge",
        "value": 1.2,
        "unit": "ratio",
        "max_rounds": 5,
    }
    assert (
        payload["environments"]["python"]["activation_command"]
        == "source /opt/venv/bin/activate"
    )
    assert payload["confirmation"]["status"] == "confirmed"


def test_target_objective_and_environment_are_reusable(tmp_path: Path) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    performance = tmp_path / "performance.csv"
    write_cases(performance, 2)
    request = tmp_path / "target-request.json"

    create_request(
        request,
        code,
        performance,
        extra=(
            "--optimization-mode",
            "target",
            "--target-metric",
            "effective_geomean_speedup",
            "--target-comparison",
            "ge",
            "--target-value",
            "1.2",
            "--target-unit",
            "ratio",
            # An aggregate metric is an explicit user choice (issue #205);
            # without this flag the request defaults to the per_case scope.
            "--objective-scope",
            "aggregate",
            "--max-rounds",
            "5",
            "--python-activation-command",
            "source /opt/venv/bin/activate",
        ),
    )
    payload = load(request)
    _assert_target_request(payload)

    for name in ("first", "second"):
        output = tmp_path / name
        run("freeze", "--output-dir", output, "--request", request)
        manifest = load(output / "run-manifest.json")
        assert manifest["configuration"]["optimization_objective"]["value"] == 1.2
        assert (
            manifest["configuration"]["environments"]["cann"]["setup_command"]
            == "inherit"
        )


def test_load_request_validates_target_scope_and_loads_legacy_requests(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    performance = tmp_path / "performance.csv"
    write_cases(performance, 2)
    request = tmp_path / "target-scope-request.json"
    create_request(
        request,
        code,
        performance,
        extra=(
            "--optimization-mode",
            "target",
            "--target-metric",
            "effective_geomean_speedup",
            "--target-value",
            "1.2",
            "--target-unit",
            "ratio",
        ),
    )
    payload = load(request)
    assert payload["optimization_objective"]["scope"] == "per_case"
    assert payload["optimization_objective"]["comparison"] == "ge"
    assert (
        load_request(request, validate_live=False)["optimization_objective"]["scope"]
        == "per_case"
    )

    for scope in (None, "", "global"):
        payload["optimization_objective"]["scope"] = scope
        request.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError, match="target objective scope"):
            load_request(request, validate_live=False)

    del payload["optimization_objective"]["scope"]
    request.write_text(json.dumps(payload), encoding="utf-8")
    legacy = load_request(request, validate_live=False)
    assert legacy["optimization_objective"]["scope"] == "aggregate"


def test_fixed_rounds_rejects_target_only_fields(tmp_path: Path) -> None:
    target_fields = (
        ("scope", "aggregate"),
        ("metric", "effective_geomean_speedup"),
        ("value", 1.2),
        ("unit", "ratio"),
        ("comparison", "ge"),
        ("max_rounds", 5),
    )
    for field, value in target_fields:
        request = {
            "optimization_objective": {
                "mode": "fixed_rounds",
                "rounds": 5,
                field: value,
            }
        }
        with pytest.raises(ValueError, match="target fields are valid only"):
            _validate_objective(request)

    result = run_create_request(
        tmp_path,
        (
            "--target-soc",
            "Ascend950",
            "--functional-mode",
            "reuse_performance",
            "--cann-env-command",
            "inherit",
            "--target-comparison",
            "le",
        ),
    )
    assert result.returncode == 2
    assert "target fields are valid only" in result.stdout


def test_unconfirmed_request_is_rejected(tmp_path: Path) -> None:
    code = tmp_path / "code"
    code.mkdir()
    performance = tmp_path / "performance.csv"
    write_cases(performance, 1)
    request = tmp_path / "request.json"
    create_request(request, code, performance)
    payload = load(request)
    payload["confirmation"]["status"] = "pending"
    request.write_text(json.dumps(payload), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "freeze",
            "--output-dir",
            str(tmp_path / "run"),
            "--request",
            str(request),
        ],
        check=False,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 2
    assert "must be confirmed" in result.stdout


def test_precision_diagnosis_policy_is_not_a_request_input() -> None:
    result = subprocess.run(
        [sys.executable, str(TOOL), "create-request", "--help"],
        check=True,
        text=True,
        capture_output=True,
    )
    assert "precision-diagnosis-policy" not in result.stdout


def test_changed_inherited_cann_environment_is_rejected(tmp_path: Path) -> None:
    code = tmp_path / "code"
    code.mkdir()
    performance = tmp_path / "performance.csv"
    write_cases(performance, 1)
    request = tmp_path / "request.json"
    create_request(request, code, performance)
    payload = load(request)
    snapshot = payload["environments"]["cann"]["snapshot_at_confirmation"]
    snapshot["ASCEND_HOME_PATH"] = f"{snapshot['ASCEND_HOME_PATH'] or ''}/changed"
    request.write_text(json.dumps(payload), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(TOOL), "validate-request", "--request", str(request)],
        check=False,
        text=True,
        capture_output=True,
    )
    assert result.returncode == 2
    assert "inherited CANN environment changed" in result.stdout


def start_state(output: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            str(STATE_TOOL),
            "start",
            "--state",
            str(output / "workflow-state.json"),
            "--manifest",
            str(output / "run-manifest.json"),
        ],
        check=True,
        text=True,
        capture_output=True,
    )


def test_generalization_provided_inventory_and_file_competitor_are_frozen(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    cases = tmp_path / "generalization.csv"
    competitor = tmp_path / "competitor.csv"
    write_cases(cases, 45, include_l1=True)
    write_competitor(competitor, 45)
    request = tmp_path / "generalization-request.json"

    result = create_request(
        request,
        code,
        cases,
        functional_mode=None,
        extra=(
            "--tuning-mode",
            "generalization",
            "--competitor-perf",
            str(competitor),
        ),
    )
    assert result["summary"]["tuning_mode"] == "generalization"

    output = tmp_path / "run"
    run("freeze", "--output-dir", output, "--request", request)
    manifest = load(output / "run-manifest.json")
    assert manifest["configuration"]["tuning_mode"] == "generalization"
    assert manifest["configuration"]["functional_mode"] == "reuse_performance"
    assert manifest["collections"]["generalization_full"]["count"] == 45
    assert (
        manifest["collections"]["functional_full"]["shared_with"]
        == "generalization_full"
    )
    assert manifest["collections"]["functional_acceptance"]["count"] == 40
    assert manifest["collections"]["competitor_performance"]["count"] == 45
    assert manifest["collections"]["competitor_performance"]["validation"] == {
        "status": "complete",
        "matched_count": 45,
    }
    assert manifest["generalization_preparation"]["competitor"]["status"] == "complete"
    start_state(output)
    report = (output / "性能调优报告.md").read_text(encoding="utf-8")
    assert "调优模式：`generalization`" in report
    assert "竞品来源：`file`" in report
    assert "泛化全集 | 45" in report


def test_generalization_generated_cases_and_external_competitor_are_attached(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    request = tmp_path / "generalization-request.json"
    early_competitor = tmp_path / "early-competitor.csv"
    write_competitor(early_competitor, 4)
    create_request(
        request,
        code,
        None,
        functional_mode=None,
        extra=(
            "--tuning-mode",
            "generalization",
            "--competitor-source",
            "file",
            "--competitor-perf",
            str(early_competitor),
        ),
    )
    output = tmp_path / "run"
    run("freeze", "--output-dir", output, "--request", request)
    manifest_path = output / "run-manifest.json"
    pending = load(manifest_path)
    assert pending["generalization_preparation"] == {
        "cases": {"status": "pending"},
        "competitor": {"status": "pending_cases"},
    }
    assert pending["configuration"]["generalization"]["target_case_count"] == 1000
    assert pending["configuration"]["functional_mode"] == "reuse_performance"

    generated = tmp_path / "generated.csv"
    write_cases(generated, 4)
    run("attach-generalization", "--manifest", manifest_path, "--cases", generated)
    manifest = load(manifest_path)
    assert manifest["collections"]["generalization_full"]["count"] == 4
    assert (
        manifest["collections"]["competitor_performance"]["validation"]["status"]
        == "complete"
    )
    assert manifest["generalization_preparation"]["cases"]["status"] == "complete"
    assert manifest["generalization_preparation"]["competitor"]["status"] == "complete"
    with (output / "baseline" / "competitor-performance.csv").open(
        encoding="utf-8"
    ) as stream:
        assert csv.DictReader(stream).fieldnames == ["case_id", "gpu_total_us"]


def run_create_request(
    tmp_path: Path, extra: tuple[str, ...], *, confirmed: bool = True
) -> subprocess.CompletedProcess:
    code = tmp_path / "code"
    code.mkdir()
    cases = tmp_path / "cases.csv"
    write_cases(cases, 1)
    return subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "create-request",
            *(("--confirmed-by", "user") if confirmed else ()),
            "--request",
            str(tmp_path / "request.json"),
            "--code-dir",
            str(code),
            "--performance-cases",
            str(cases),
            *extra,
        ],
        check=False,
        text=True,
        capture_output=True,
    )


def test_create_request_requires_explicit_confirmation(tmp_path: Path) -> None:
    result = run_create_request(
        tmp_path,
        (
            "--target-soc",
            "Ascend950",
            "--functional-mode",
            "reuse_performance",
            "--cann-env-command",
            "inherit",
        ),
        confirmed=False,
    )
    assert result.returncode == 2
    assert "--confirmed-by" in result.stderr
    assert not (tmp_path / "request.json").exists()


def test_generalization_rejects_non_reuse_functional_mode(tmp_path: Path) -> None:
    result = run_create_request(
        tmp_path,
        (
            "--target-soc",
            "Ascend950",
            "--tuning-mode",
            "generalization",
            "--functional-mode",
            "generate",
            "--competitor-perf",
            str(tmp_path / "cases.csv"),
            "--cann-env-command",
            "inherit",
        ),
    )
    assert result.returncode == 2
    assert "fixes functional mode to reuse_performance" in result.stdout


def test_target_soc_is_required_and_frozen_as_verified_scope(tmp_path: Path) -> None:
    result = run_create_request(
        tmp_path,
        (
            "--functional-mode",
            "reuse_performance",
            "--cann-env-command",
            "inherit",
        ),
    )
    assert result.returncode == 2
    assert "--target-soc" in result.stderr
    code = tmp_path / "code"
    cases = tmp_path / "cases.csv"

    request = tmp_path / "multi-soc-request.json"
    create_request(
        request,
        code,
        cases,
        extra=("--target-soc", "Ascend910B", "--target-soc", "Ascend950"),
    )
    # create_request already supplies Ascend950; duplicates are removed without
    # changing the user-confirmed order.
    assert load(request)["target_socs"] == ["Ascend950", "Ascend910B"]
    output = tmp_path / "run"
    run("freeze", "--output-dir", output, "--request", request)
    assert load(output / "run-manifest.json")["configuration"]["target_socs"] == [
        "Ascend950",
        "Ascend910B",
    ]


def test_reference_configuration_is_copied_into_request_and_frozen_manifest(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// original\n")
    cases = tmp_path / "cases.csv"
    write_cases(cases, 2)
    reference = tmp_path / "reference.json"
    reference.write_text(json.dumps({"kind": "unfused", "target_ratio": 2.0}))
    request = tmp_path / "request.json"
    create_request(
        request, code, cases, extra=("--performance-reference", str(reference))
    )
    # External config edits do not silently change the confirmed request.
    reference.write_text(json.dumps({"kind": "unfused", "target_ratio": 3.0}))
    output = tmp_path / "run"
    run("freeze", "--request", request, "--output-dir", output)
    assert load(output / "run-manifest.json")["configuration"][
        "performance_reference"
    ] == {
        "kind": "unfused",
        "target_ratio": 2.0,
    }


@pytest.mark.parametrize(
    ("extra", "expected_mode", "expected_level"),
    [
        ((), False, None),
        (("--strict-precision-mode",), True, "L2"),
        (("--strict-precision-mode", "--strict-precision-level", "L0"), True, "L0"),
        (("--strict-precision-level", "L1"), False, "L1"),
    ],
)
def test_strict_precision_request_and_manifest_settings(
    tmp_path: Path,
    extra: tuple[str, ...],
    expected_mode: bool,
    expected_level: str | None,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n")
    cases = tmp_path / "cases.csv"
    write_cases(cases, 2)
    request = tmp_path / "request.json"
    created = create_request(request, code, cases, extra=extra)
    saved = load(request)
    if not extra:
        del saved["strict_precision_mode"]
        request.write_text(json.dumps(saved))
        saved = {**saved, "strict_precision_mode": False}
    valid = run("validate-request", "--request", request)
    output = tmp_path / "run"
    run("freeze", "--request", request, "--output-dir", output)
    for record in (
        created["summary"],
        saved,
        valid["summary"],
        load(output / "optimization-request.json"),
        load(output / "run-manifest.json")["configuration"],
    ):
        assert record["strict_precision_mode"] is expected_mode
        assert record.get("strict_precision_level") == expected_level


def test_custom_limits_confirmation_and_freeze(tmp_path):
    code = tmp_path / "code"
    code.mkdir()
    csv_path = tmp_path / "cases.csv"
    write_cases(csv_path, 1)
    path = tmp_path / "request.json"
    flags = (
        "--strict-precision-mode",
        "--strict-precision-level",
        "CUSTOM",
        "--strict-precision-limits",
        "11",
        "1.25",
        "1",
    )
    with pytest.raises(subprocess.CalledProcessError) as error:
        create_request(path, code, csv_path, extra=flags)
    assert "--confirm-loose-precision" in (error.value.stdout + error.value.stderr)
    assert not path.exists()
    created = create_request(
        path, code, csv_path, extra=(*flags, "--confirm-loose-precision")
    )
    run("freeze", "--request", path, "--output-dir", tmp_path / "run")
    for settings in (
        load(path),
        created["summary"],
        run("validate-request", "--request", path)["summary"],
        load(tmp_path / "run/run-manifest.json")["configuration"],
    ):
        assert settings["strict_precision_mode"] is True
        assert settings["strict_precision_level"] == "CUSTOM"
        assert settings["strict_precision_limits"] == {
            "mare_ratio": 11,
            "mere_ratio": 1.25,
            "rmse_ratio": 1,
        }


def test_new_effect_policy_default_override_and_legacy_missing_field(
    tmp_path: Path,
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// synthetic kernel\n")
    cases = tmp_path / "cases.csv"
    write_cases(cases, 2)
    request = tmp_path / "request.json"
    create_request(request, code, cases)
    assert load(request)["performance_effect_policy"] == {
        "id": "median_v1",
        "version": 1,
    }
    run("freeze", "--request", request, "--output-dir", tmp_path / "new")
    frozen_manifest = load(tmp_path / "new/run-manifest.json")
    assert (
        frozen_manifest["configuration"]["performance_effect_policy"]["id"]
        == "median_v1"
    )
    create_request(
        request,
        code,
        cases,
        extra=("--performance-effect-policy", "confidence_effect_v1"),
    )
    assert load(request)["performance_effect_policy"]["id"] == "confidence_effect_v1"
    run("freeze", "--request", request, "--output-dir", tmp_path / "explicit")
    assert (
        load(tmp_path / "explicit/run-manifest.json")["configuration"][
            "performance_effect_policy"
        ]["id"]
        == "confidence_effect_v1"
    )
    legacy = load(request)
    legacy.pop("performance_effect_policy")
    request.write_text(json.dumps(legacy))
    run("freeze", "--request", request, "--output-dir", tmp_path / "legacy")
    assert (
        "performance_effect_policy"
        not in load(tmp_path / "legacy/run-manifest.json")["configuration"]
    )


def _assert_frozen_choices_cannot_change(
    started: dict, frozen: dict, *, review: bool, reflux: str, strict: bool
) -> None:
    from workflow_state import validate_frozen_effect_policy

    assert frozen["configuration"]["strict_precision_mode"] is strict
    assert started["strict_precision"]["strict_precision_mode"] is strict
    validate_frozen_effect_policy(started, frozen)
    changed_strict = json.loads(json.dumps(frozen))
    changed_strict["configuration"]["strict_precision_mode"] = not strict
    with pytest.raises(ValueError, match="strict precision settings changed"):
        validate_frozen_effect_policy(started, changed_strict)
    changed = json.loads(json.dumps(frozen))
    changed["configuration"]["experience_policy"] = (
        {"id": "evidence_lessons_v2", "version": 2}
        if reflux == "disabled"
        else {"id": "disabled", "version": 1}
    )
    with pytest.raises(ValueError, match="knowledge reflux choice changed"):
        validate_frozen_effect_policy(started, changed)
    if review:
        del frozen["configuration"]["code_review_skill"]
        with pytest.raises(ValueError, match="code review skill changed"):
            validate_frozen_effect_policy(started, frozen)


@pytest.mark.parametrize("review", [False, True])
@pytest.mark.parametrize("reflux", ["default", "enabled", "disabled", "legacy"])
@pytest.mark.parametrize("strict", [False, True])
def test_review_and_reflux_choices_survive_request_freeze_and_state(
    tmp_path: Path, review: bool, reflux: str, strict: bool
) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// fixture")
    cases = tmp_path / "cases.csv"
    write_cases(cases, 2)
    request = tmp_path / "request.json"
    extra = ("--code-review",) if review else ()
    if strict:
        extra += ("--strict-precision-mode",)
    if reflux in ("enabled", "disabled"):
        extra += (
            "--knowledge-reflux" if reflux == "enabled" else "--no-knowledge-reflux",
        )
    created = create_request(request, code, cases, extra=extra)
    expected = (
        {"id": "disabled", "version": 1}
        if reflux == "disabled"
        else {"id": "evidence_lessons_v2", "version": 2}
    )
    assert created["summary"]["experience_policy"] == expected
    if reflux == "legacy":
        body = load(request)
        del body["experience_policy"]
        request.write_text(json.dumps(body))
    output = tmp_path / "run"
    run("freeze", "--request", request, "--output-dir", output)
    manifest = output / "run-manifest.json"
    state = output / "workflow-state.json"
    subprocess.run(
        [sys.executable, STATE_TOOL, "start", "--manifest", manifest, "--state", state],
        check=True,
    )
    frozen = load(manifest)
    started = load(state)
    assert created["summary"]["strict_precision_mode"] is strict
    for record in (load(request), frozen["configuration"], started):
        if reflux == "legacy":
            assert "experience_policy" not in record
        else:
            assert record["experience_policy"] == expected
        assert ("code_review_skill" in record) == review
        if review:
            assert record["code_review_skill"] == "ascendc-code-review"
    _assert_frozen_choices_cannot_change(
        started, frozen, review=review, reflux=reflux, strict=strict
    )


def test_freeze_rejects_a_failed_preflight_report(tmp_path: Path) -> None:
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    performance = tmp_path / "performance.csv"
    write_cases(performance, 5)
    request = tmp_path / "request.json"
    create_request(request, code, performance)
    output = tmp_path / "run"
    baseline_dir = output / "baseline"
    baseline_dir.mkdir(parents=True)
    (baseline_dir / "preflight-report.json").write_text(
        json.dumps(
            {
                "summary": {
                    "status": "fail",
                    "fail_count": 2,
                    "warn_count": 0,
                    "checks": [],
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(subprocess.CalledProcessError) as failure:
        run("freeze", "--output-dir", output, "--request", request)
    assert "preflight failed with 2 failure" in failure.value.stdout
    # A passing report (or no report at all) still freezes.
    (baseline_dir / "preflight-report.json").write_text(
        json.dumps(
            {
                "summary": {
                    "status": "pass",
                    "fail_count": 0,
                    "warn_count": 1,
                    "checks": [],
                }
            }
        ),
        encoding="utf-8",
    )
    result = run("freeze", "--output-dir", output, "--request", request)
    assert result["status"] == "frozen"


def test_freeze_identity_ignores_test_artifact_dirs(tmp_path: Path) -> None:
    """Freezing source identity excludes generated TTK golden caches, even for source-like files."""
    code = tmp_path / "code"
    code.mkdir()
    (code / "kernel.cpp").write_text("// kernel\n", encoding="utf-8")
    performance = tmp_path / "performance.csv"
    write_cases(performance, 5)
    request = tmp_path / "request.json"
    create_request(request, code, performance)
    run("freeze", "--output-dir", tmp_path / "run-clean", "--request", request)
    baseline_sha = load(tmp_path / "run-clean" / "run-manifest.json")["inputs"]["code"][
        "sha256"
    ]
    # Test artifacts (source-suffix files under golden_cache/) appear after the
    # functional baseline ran pytest inside the worktree.
    cache = code / "golden_cache" / "case-000"
    cache.mkdir(parents=True)
    (cache / "golden_case.py").write_text("# generated\n", encoding="utf-8")
    (cache / "meta.cpp").write_text("// generated\n", encoding="utf-8")
    dirty = run("freeze", "--output-dir", tmp_path / "run-dirty", "--request", request)
    assert dirty["status"] == "frozen"
    assert (
        load(tmp_path / "run-dirty" / "run-manifest.json")["inputs"]["code"]["sha256"]
        == baseline_sha
    )
