# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0

"""Exercise V1 phase reuse through the same CLI used by the primary agent."""

from dataclasses import dataclass
from pathlib import Path
import subprocess

import pytest

from test_dsl_backend import fixture_evidence, load, write_json
from test_round_performance_report import Run
from baseline_fixture import baseline_artifacts
from validate_execution_identity import file_identity
from workflow_state import check_phase_artifacts


@dataclass
class DeliveryCase:
    run: Run
    tested: str
    delivered: str
    measured: str | None
    recheck: bool


@dataclass
class ReuseCase:
    manifest: Path
    paths: list[str]
    run: Run
    final: Path
    compiled: Path
    report: Path


def acceptance(root, manifest, compiled, collection, soc="Ascend950PR"):
    log = root / "comparator.log"
    log.write_text("case-000 max error 0.0\ncase-001 max error 0.0\n")
    report = root / "acceptance-run-manifest.json"
    write_json(
        report,
        {
            "command": "python checker.py",
            "manifest": file_identity(manifest),
            "execution": file_identity(compiled),
            "collection": collection,
            "results": [
                {
                    "target_soc": soc,
                    "case_id": name,
                    "status": "PASS",
                    "raw_evidence": file_identity(log),
                }
                for name in ("case-000", "case-001")
            ],
        },
    )
    return report


@pytest.fixture
def baseline(tmp_path):
    manifest, evidence = fixture_evidence(tmp_path)
    manifest = manifest.rename(tmp_path / "run-manifest.json")
    value = load(manifest)
    value["schema_version"] = 2
    value["request"] = write_json(tmp_path / "request.json", {})
    value["configuration"]["performance_reference"] = {"kind": "xpu", "target_ratio": 1}
    full = value["collections"]["performance_full"]
    value["collections"].update(functional_acceptance=full, functional_full=full)
    evidence["manifest"] = write_json(manifest, value)
    evidence.update(stage="baseline", collection="functional_acceptance")
    compiled = tmp_path / "dsl-compile-evidence.json"
    write_json(compiled, evidence)
    targets, preflight, workspace, *_ = baseline_artifacts(manifest)
    original = tmp_path / "preflight-environment.json"
    original.write_bytes((tmp_path / "environment.json").read_bytes())
    info = load(preflight)
    info.update(backend="cannbot_dsl", dsl_environment=file_identity(original))
    write_json(preflight, info)
    write_json(
        workspace,
        {
            "source_compatibility": {
                "target_socs": ["Ascend950PR"],
                "public_interface": "flash_attn.flash_attn",
                "shared_routes": "original routes preserved",
            }
        },
    )
    report = acceptance(tmp_path, manifest, compiled, "functional_acceptance")
    paths = [str(p) for p in (targets, preflight, workspace, compiled, report)]
    return manifest, paths


def mark(run, stage, *paths):
    run.command(
        "mark",
        "--stage",
        stage,
        "--status",
        "complete",
        *(item for path in paths for item in ("--artifact", path)),
    )


def test_scheduled_prototype_can_start_but_not_claim_formal_acceptance(tmp_path):
    from test_schedule_contract import fixture

    run = Run(tmp_path, manifest=fixture(tmp_path).manifest)
    command = ("mark", "--stage", "phase.implementation", "--status")
    run.command(*command, "in_progress")
    error = run.command(*command, "complete", expected=2)
    assert "schedule analysis handoff incomplete" in error["error"]


def test_reuse_registered_round_and_full_measurements(tmp_path, baseline):
    case = _prepare_reuse_case(tmp_path, baseline)
    manifest, paths, run, final, compiled, report = (
        case.manifest, case.paths, case.run, case.final, case.compiled, case.report
    )
    state = load(run.state)
    notes = tmp_path / "round1" / "analysis.md"
    original = notes.read_text()
    notes.write_text("unregistered revision")
    with pytest.raises(ValueError, match="analysis evidence changed"):
        check_phase_artifacts("analysis", [], manifest, state=state)
    notes.write_text(original)
    report = acceptance(final, manifest, compiled, "functional_full")
    state["stages"]["final.performance"]["status"] = "invalid"
    with pytest.raises(ValueError, match="full final.performance"):
        check_phase_artifacts("implementation", [str(compiled), str(report)], manifest, state=state)
    legacy = final / "final-functional-regression.md"
    legacy.write_text("Both frozen cases passed the original comparator.")
    mark(run, "phase.implementation", compiled, report, legacy)
    assert load(run.state)["stages"]["phase.implementation"]["checked_functional"] is True
    mark(run, "phase.implementation", compiled, legacy)
    assert load(run.state)["stages"]["phase.implementation"]["checked_functional"] is False
    mark(run, "phase.implementation", compiled, report)
    assert run.command("verify")["status"] == "valid"
    (final / "comparator.log").write_text("stale")
    assert run.command("verify", expected=2)["status"] == "invalid"


def _prepare_reuse_case(tmp_path, baseline):
    manifest, paths = baseline
    run = Run(tmp_path, manifest=manifest)
    mark(run, "phase.baseline", *paths)
    notes = tmp_path / "round1" / "analysis.md"
    notes.parent.mkdir()
    notes.write_text("Test whether the prefetch shortened the measured dependency.")
    mark(run, "round1.analysis", notes)
    mark(run, "phase.analysis")
    ids = ["case-000", "case-001"]
    summary = run.effects(
        "effects",
        run.performance("base", [100, 90], ids),
        run.performance("new", [80, 80], ids),
    )
    run.complete("final.performance", (summary, summary), scope="full")
    final = tmp_path / "implementation"
    final.mkdir()
    evidence = load(tmp_path / "dsl-compile-evidence.json")
    evidence.update(stage="implementation", collection="performance_full")
    compiled = final / "dsl-compile-evidence.json"
    write_json(compiled, evidence)
    report = acceptance(final, manifest, compiled, "functional_full")
    state = load(run.state)
    data = load(report)
    data["results"][0]["raw_evidence"] = file_identity(tmp_path / "workspace-manifest.json")
    write_json(report, data)
    return ReuseCase(manifest, paths, run, final, compiled, report)


def test_report_cannot_hide_bad_structured_result_but_keeps_legacy_logs(tmp_path, baseline):
    manifest, paths = baseline
    paths = [*paths, str(tmp_path / "functional-acceptance.md")]
    report = tmp_path / "acceptance-run-manifest.json"
    data = load(report)
    data["results"][0]["status"] = "FAIL"
    write_json(report, data)
    with pytest.raises(ValueError, match="failed functional"):
        check_phase_artifacts("baseline", paths, manifest)
    write_json(report, {"results": "old runner file"})
    check_phase_artifacts("baseline", paths, manifest)


@pytest.mark.parametrize("order", ["first", "last"])
def test_distinct_acceptance_reports_cannot_shadow_each_other(tmp_path, baseline, order):
    manifest, paths = baseline
    report = tmp_path / "acceptance-run-manifest.json"
    other = tmp_path / "other" / report.name
    other.parent.mkdir()
    data = load(report)
    data["results"][0]["status"] = "FAIL"
    write_json(other, data)
    both = [str(other), *paths] if order == "first" else [*paths, str(other)]
    with pytest.raises(ValueError, match="multiple.*acceptance-run-manifest"):
        check_phase_artifacts("baseline", both, manifest)
    # Repeated references are idempotent. The check is limited to the user's
    # registration, as a schedule closure can include files from another round.
    registered = [*paths, str(report)]
    check_phase_artifacts("baseline", registered, manifest)
    check_phase_artifacts("baseline", both, manifest, user_paths=paths)


@pytest.mark.parametrize(
    "filename",
    [
        "cases.csv",
        "request.json",
        "environment.json",
        "run-manifest.json",
        "preflight-report.json",
        "workspace-manifest.json",
        "performance-targets.json",
        "dsl-compile-evidence.json",
        "config.json",
        "runtime.json",
        "build.log",
        "program.so",
        "renamed-inventory.log",
    ],
)
def test_frozen_inputs_and_receipts_are_not_comparator_logs(tmp_path, baseline, filename):
    manifest, paths = baseline
    report = tmp_path / "acceptance-run-manifest.json"
    data = load(report)
    bad = tmp_path / filename
    if filename == "renamed-inventory.log":
        bad.write_bytes((tmp_path / "cases.csv").read_bytes())
    data["results"][0]["raw_evidence"] = file_identity(bad)
    write_json(report, data)
    with pytest.raises(ValueError, match="comparator evidence"):
        check_phase_artifacts("baseline", paths, manifest)


def test_comparator_log_can_also_be_an_explicit_artifact(tmp_path, baseline):
    manifest, paths = baseline
    log = str(tmp_path / "comparator.log")
    frozen = check_phase_artifacts("baseline", [*paths, log], manifest)
    assert frozen.count(log) == 1


@pytest.mark.parametrize("role", ["input", "golden", "output"])
def test_comparison_log_cannot_be_a_tensor_from_another_case(tmp_path, baseline, role):
    manifest, paths = baseline
    tensor = tmp_path / "tensor.bin"
    tensor.write_bytes(b"sample fixture")
    report = tmp_path / "acceptance-run-manifest.json"
    data = load(report)
    data["results"][0]["raw_evidence"] = file_identity(tensor)
    data["results"][1][role] = file_identity(tensor)
    write_json(report, data)
    with pytest.raises(ValueError, match="comparator evidence"):
        check_phase_artifacts("baseline", paths, manifest)


def test_preflight_copy_requires_same_frozen_environment(tmp_path, baseline):
    manifest, paths = baseline
    # Exercise the legacy path without any optional structured replacements.
    legacy_names = (
        "环境检查报告.md",
        "性能目标.md",
        "source-compatibility.md",
        "functional-acceptance.md",
    )
    legacy_paths = []
    for name in legacy_names:
        legacy_paths.append(str(tmp_path / name))
    paths = paths[:-1] + legacy_paths
    check_phase_artifacts("baseline", paths, manifest)
    preflight = tmp_path / "preflight-report.json"
    info = load(preflight)
    info["dsl_environment"] = write_json(
        tmp_path / "other.json", {"dsl_version": "other"}
    )
    write_json(preflight, info)
    with pytest.raises(ValueError, match="preflight.*frozen"):
        check_phase_artifacts("baseline", paths, manifest)


@pytest.mark.parametrize(
    "failure",
    ["missing", "wrong_soc", "wrong_source", "repeated", "failed", "stale", "conflict"],
)
def test_structured_acceptance_rejects_missing_or_bad_evidence(tmp_path, baseline, failure):
    manifest, paths = baseline
    check_phase_artifacts("baseline", paths, manifest)
    report = tmp_path / "acceptance-run-manifest.json"
    data = load(report)
    if failure == "missing":
        data["results"].pop()
    elif failure == "wrong_soc":
        data["results"][0]["target_soc"] = "Ascend910"
    elif failure == "wrong_source":
        data["execution"] = file_identity(tmp_path / "environment.json")
    elif failure == "repeated":
        data["results"].append(data["results"][0])
    elif failure == "failed":
        data["results"][0]["status"] = "SKIP"
    elif failure == "conflict":
        data["results"][1]["raw_evidence"]["sha256"] = "0" * 64
    else:
        (tmp_path / "comparator.log").write_text("rewritten")
    write_json(report, data)
    with pytest.raises(ValueError):
        check_phase_artifacts("baseline", paths, manifest)


def test_incomplete_compatibility_or_empty_note_cannot_replace_evidence(tmp_path, baseline):
    manifest, paths = baseline
    write_json(tmp_path / "workspace-manifest.json", {"source_compatibility": {}})
    with pytest.raises(ValueError, match="compatibility"):
        check_phase_artifacts("baseline", paths, manifest)
    notes = tmp_path / "analysis.md"
    notes.write_text("\n")
    with pytest.raises(ValueError, match="analysis"):
        check_phase_artifacts("analysis", [str(notes)], manifest)


def test_analysis_accepts_validated_contract_but_not_just_a_scheme_id(tmp_path):
    from test_five_stage_workflow import fixture
    from test_implementation_conformance import contract

    manifest, _ = fixture(tmp_path)
    path = tmp_path / "implementation-contract-01.json"
    write_json(path, contract())
    assert check_phase_artifacts("analysis", [str(path)], manifest) == [str(path)]
    write_json(path, {"scheme_id": "01"})
    with pytest.raises(ValueError, match="schema_version"):
        check_phase_artifacts("analysis", [str(path)], manifest)


def test_ascendc_reuses_bound_conformance_for_functional_checks(tmp_path):
    from test_implementation_conformance import saved_gate
    from prepare_case_sets import identity
    from test_prepare_case_sets import write_cases

    command, gate = saved_gate(tmp_path)
    manifest = tmp_path / "manifest.json"
    inventory = tmp_path / "functional-dir"
    inventory.mkdir()
    write_cases(inventory / "cases.csv", 2)
    value = load(manifest)
    value["configuration"].update(
        precision_diagnosis_policy="persistent",
        experience_policy={"id": "disabled", "version": 1},
    )
    value.update(inputs={}, collections={"functional_full": identity(inventory)})
    write_json(manifest, value)
    report = acceptance(tmp_path, manifest, gate, "functional_full", "Ascend950")
    summary = tmp_path / "final-performance-comparison.md"
    summary.write_text("No regression against baseline.")
    paths = [str(report), str(summary)]
    with pytest.raises(ValueError, match="stale"):
        check_phase_artifacts("implementation", paths, manifest)
    subprocess.run(command + ["--out", str(gate)], check=True, capture_output=True)
    acceptance(tmp_path, manifest, gate, "functional_full", "Ascend950")
    frozen = check_phase_artifacts("implementation", paths, manifest)
    assert str(tmp_path / "feature-evidence/compile.json") in frozen
    data = load(report)
    data["results"][0]["raw_evidence"] = file_identity(inventory / "cases.csv")
    write_json(report, data)
    with pytest.raises(ValueError, match="comparator evidence"):
        check_phase_artifacts("implementation", paths, manifest)


def _dsl_build(root, stage, version, *, git):
    """Give each build its own synthetic receipts under the frozen environment."""
    from prepare_case_sets import code_identity
    from test_git_validator_clis import commit_fixture

    folder = root / stage
    folder.mkdir()

    def artifact(name, text):
        path = folder / name
        path.write_text(text)
        return file_identity(path)

    source = root / f"source-{version}"
    if not source.exists():
        source.mkdir()
        (source / "op.py").write_text(f"def run(x): return x + {version}\n")
        if git:
            commit_fixture(source)
    identity = code_identity(source)
    evidence = load(root / "dsl-compile-evidence.json")
    evidence.update(stage=stage, collection="performance_full", source=identity)
    variant = evidence["variants"][0]
    config = dict(load(root / "config.json"), source=identity)
    cfg = write_json(folder / "config.json", config)
    binary = artifact("program.so", f"synthetic binary {version}")
    generated = artifact("kernel.asc", f"// synthetic kernel {version}")
    hashes = [r["sha256"] for r in (identity, cfg, generated, binary)]
    log = artifact("runtime.log", f"loaded {binary['path']} sha256={binary['sha256']}")
    runtime = load(root / "runtime.json")
    runtime.update(
        compile_config=cfg, loaded_artifacts=[binary], source_artifacts=[log]
    )
    variant.update(
        compile_config=cfg,
        built_artifacts=[binary],
        generated_sources=[generated],
        build_log=artifact("build.log", "\n".join(hashes)),
        runtime_evidence=write_json(folder / "runtime.json", runtime),
    )
    compiled = folder / "dsl-compile-evidence.json"
    write_json(compiled, evidence)
    return compiled, identity["git"]["head_commit"] if git else identity["sha256"]


def _prepare_delivery_case(tmp_path, baseline, mode):
    from validate_postprocess_performance import validate

    manifest, paths = baseline
    run = Run(tmp_path, manifest=manifest)
    objective = (
        '{"objective":{"mode":"target","scope":"aggregate",'
        '"metric":"geomean_speedup","comparison":"ge",'
        '"value":1.1,"unit":"x"}}'
    )
    run.command("decision", "--decision", "target 1.1x", "--performance-standard", objective)
    mark(run, "phase.baseline", *paths)
    notes = tmp_path / "analysis.md"
    notes.write_text("Measure the integrated build.")
    mark(run, "phase.analysis", notes)
    git = mode != "no_git"
    compiled, tested = _dsl_build(tmp_path, "implementation", 1, git=git)
    ids = ["case-000", "case-001"]
    base = run.performance("base", [100, 100], ids)
    trial = run.performance("trial", [80, 80], ids)
    summary = run.effects("trial-effect", base, trial)
    run.complete("final.performance", (summary, summary), tested, scope="full")
    checks = acceptance(compiled.parent, manifest, compiled, "functional_full")
    mark(run, "phase.implementation", compiled, checks)
    reuse = mode == "same_version"
    installed, delivered = _dsl_build(tmp_path, "integration", 1 if reuse else 2, git=git)
    measured = tested if mode == "cross_version" else delivered
    if measured != tested and mode != "ambiguous_timing":
        trial = run.performance("rebuilt", [85, 85], ids)
        summary = run.effects("rebuilt-effect", base, trial)
    soc = "Ascend950PR"
    if not reuse:
        run.complete(f"integration.performance.{soc}", (summary, summary), measured, scope="full")
    if mode == "ambiguous_timing":
        measured = None
    if mode == "unbound_timing":
        trial = run.performance("unlabelled", [84, 84], ids)
        measured = None
    gate = tmp_path / f"postprocess-performance-{soc}.json"
    write_json(gate, validate(manifest, soc, dict(functional=(base, trial), performance=(base, trial))))
    report = tmp_path / "VERIFY_REPORT.md"
    report.write_text("Evidence for the integrated build")
    recheck = mode in ("rechecked", "no_git", "same_version")
    extra = [acceptance(installed.parent, manifest, installed, "functional_full")] if recheck else []
    if mode == "old_checks":
        extra.append(checks)
    mark(run, "phase.integration", report, gate, installed, *extra)
    return DeliveryCase(run, tested, delivered, measured, recheck)


@pytest.mark.parametrize(
    "mode",
    [
        "cross_version",
        "retimed",
        "old_checks",
        "unbound_timing",
        "ambiguous_timing",
        "rechecked",
        "no_git",
        "same_version",
    ],
)
def test_delivery_evidence_versions(tmp_path, baseline, mode):
    from test_workflow_terminal import close

    case = _prepare_delivery_case(tmp_path, baseline, mode)
    run, tested, delivered, measured, recheck = (
        case.run, case.tested, case.delivered, case.measured, case.recheck
    )
    assert close(run)["status"] == "success"
    if recheck:
        state = load(run.state)
        state["stages"]["phase.integration"].pop("checked_functional", None)
        state["terminal"].pop("evidence", None)
        write_json(run.state, state)
    assert run.command("verify")["status"] == "valid"
    terminal = run.command("inspect")["terminal"]
    assert terminal["execution_complete"] is True
    assert terminal["implementation"] == delivered
    assert terminal["functional_acceptance"] == ("verified" if recheck else None)
    expected = True if measured == delivered else None
    assert terminal["performance_accepted"] is expected
    assert terminal["target_met"] is expected
    assert terminal["evidence"] == {
        "functional": delivered if recheck else tested,
        "performance": {"Ascend950PR": measured},
        "delivery": delivered,
    }
    if recheck:
        (tmp_path / "integration" / "comparator.log").unlink()
        for _ in range(2):
            assert run.command("verify", expected=2)["status"] == "invalid"
            assert not load(run.state).get("terminal")
