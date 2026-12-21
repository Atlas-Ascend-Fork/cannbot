# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0

"""Build registered baseline evidence for offline workflow tests."""

import json

from test_prepare_case_sets import create_request, run
from build_performance_targets import build
from prepare_case_sets import case_ids_from_collection, load_manifest


def _write(path, payload):
    path.write_text(json.dumps(payload))
    return path


def freeze_baseline(root, code, cases, *, extra=()):
    reference = _write(root / "reference.json", {"kind": "xpu", "target_ratio": 1})
    request = root / "request.json"
    create_request(
        request, code, cases, extra=("--performance-reference", reference, *extra)
    )
    run("freeze", "--request", request, "--output-dir", root, "--confirm-performance")
    return root / "run-manifest.json"


def baseline_artifacts(manifest_path, target_us=100):
    root = manifest_path.parent
    manifest = load_manifest(manifest_path)
    config = manifest["configuration"]
    collection = (
        manifest["collections"].get("performance_full")
        or manifest["collections"]["generalization_full"]
    )
    source = _write(root / "xpu-times.json", {"reference_us": target_us})
    evidence = _write(
        root / "reference-evidence.json",
        {
            "cases": [
                dict(
                    case_id=case,
                    target_soc=soc,
                    reference_us=target_us,
                    kind="xpu",
                    method="offline fixture",
                    source_artifacts=[str(source)],
                )
                for case in sorted(case_ids_from_collection(collection))
                for soc in config["target_socs"]
            ]
        },
    )
    paths = [
        _write(root / "performance-targets.json", build(manifest_path, evidence)),
        _write(
            root / "preflight-report.json",
            {
                "status": "pass",
                "fail_count": 0,
                "request_sha256": manifest["request"]["sha256"],
            },
        ),
        _write(
            root / "workspace-manifest.json", manifest["inputs"].get("workspace", {})
        ),
    ]
    for name in (
        "环境检查报告.md",
        "性能目标.md",
        "functional-acceptance.md",
        "source-compatibility.md",
    ):
        path = root / name
        path.write_text("PASS (offline fixture)")
        paths.append(path)
    return paths


def complete_phases(manifest, cli, candidate):
    from validate_postprocess_performance import validate

    root = manifest.parent
    config = load_manifest(manifest)
    ids = sorted(case_ids_from_collection(config["collections"]["performance_full"]))

    def write_times(name, values):
        path = root / name
        path.write_text(
            "case_id,total_us\n"
            + "".join(f"{case},{value}\n" for case, value in zip(ids, values))
        )
        return path

    paths = (
        write_times("integration-base.csv", [100] * len(ids)),
        write_times("integration-candidate.csv", candidate),
    )
    gate = validate(manifest, "Ascend950", dict(functional=paths, performance=paths))
    gate_path = _write(root / "postprocess-performance-Ascend950.json", gate)
    for stage, names in [
        ("analysis", ["analysis.md"]),
        (
            "implementation",
            ["final-functional-regression.md", "final-performance-comparison.md"],
        ),
        ("integration", ["VERIFY_REPORT.md"]),
    ]:
        args = []
        for name in names:
            path = root / name
            path.write_text("offline phase evidence")
            args.extend(["--artifact", path])
        if stage == "integration":
            args.extend(["--artifact", gate_path])
            if "code_review_skill" in config["configuration"]:
                review = root / "integration/code-review.md"
                review.parent.mkdir(exist_ok=True)
                review.write_text("offline change review")
                args.extend(["--artifact", review])
        cli("mark", "--stage", "phase." + stage, "--status", "complete", *args)
