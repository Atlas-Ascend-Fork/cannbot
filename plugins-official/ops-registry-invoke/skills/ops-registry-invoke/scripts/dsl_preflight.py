#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Verify the staged OpKit inputs before any TTK ACLNN execution."""

import subprocess
import sys
from pathlib import Path

import yaml
from dsl_check_generated import SUITE, generation_hashes
from dsl_common import check_report, digest, gate_cli, hashes, load, read_cases, require
from dsl_rejection_controls import verify_binding
from dsl_release import aot_identity, published_package, release_identity, verify_aot
from dsl_result import read_rejections


def verify_staged(root):
    tests = root / "op/tests/ttk"
    frozen = root / "blackbox"
    require(
        digest(root / "golden.py") == digest(frozen / "golden.py"), "Golden changed"
    )
    for name in SUITE:
        dest = "cases.csv" if name == "blackbox_l0.csv" else name
        require(digest(frozen / name) == digest(tests / dest), f"{name} changed")


def execution(root):
    env = load(root / "env/dsl-env.json")
    device = str(env["device_id"])
    require(
        device.isdecimal() and env["python"] == sys.executable,
        "unexpected device or interpreter",
    )
    spec = root / "spec/spec.yaml"
    inputs = yaml.safe_load(spec.read_text(encoding="utf-8"))["inputs"]
    normal = any(i.get("data_distribution") == "normal" for i in inputs)
    # TTK derives a per-case seed from a nonzero base seed and testcase_name.
    seed = int(digest(spec)[:8], 16) % 2147483647 or 1
    return dict(
        python=sys.executable,
        device=device,
        seed=seed,
        distribution="normal" if normal else "uniform",
    )


def snapshot(root, vendor, operator):
    tests = root / "op/tests/ttk"
    build = root / "op/build"
    require(vendor.parent == build / "install/vendors", "expected the ST installation")
    verify_staged(root)
    package = published_package(root)
    library = vendor / "op_api/lib/libcust_opapi.so"
    require(
        digest(library) == digest(build / "lib/libcust_opapi.so"), "wrong Host library"
    )
    positive = [tests / "cases.csv", tests / "blackbox_l1.csv"]
    negative = tests / "blackbox_l2_neg.csv"
    factors = tests / "negative-factors.csv"
    report = root / "blackbox/generation.json"
    generation = load(report)
    require(generation["operator"] == operator, "blackbox-gen: operator changed")
    require(
        generation["sha256"] == generation_hashes(root),
        "blackbox-gen: stale generation inputs",
    )
    verify_binding(read_cases(factors), read_rejections(negative))
    release = release_identity(package, vendor)
    proof = tests / "aot-proof.RECORD.md"
    verify_aot(proof, aot_identity(root / "op", vendor, operator, release))
    files = [
        proof,
        library,
        report,
        tests / "golden.py",
        root / "spec/spec.yaml",
        *positive,
        negative,
        negative.with_suffix(".rejections.csv"),
        factors,
    ]
    return {
        "operator": operator,
        "execution": execution(root),
        "package_path": str(package),
        "release": release,
        "inputs": hashes(root, files),
        "coverage": generation["coverage"],
    }


def preflight(root, vendor, operator, check):
    tests = root / "op/tests/ttk"
    report = tests / "preflight.json"
    log = tests / "precision.log"
    settings = tests / "settings.json"
    if not check:
        report.unlink(missing_ok=True)
        settings.unlink(missing_ok=True)
    data = snapshot(root, vendor, operator)
    if not check:
        # Resolve TTK settings in the selected environment, without launching a kernel.
        options = dict(
            settings=settings,
            operator=operator,
            negative_cases=tests / "blackbox_l2_neg.csv",
            spec=root / "spec/spec.yaml",
            repo=root / "ops-test-kit",
            vendor=vendor,
            plugin=tests / "golden.py",
        )
        command = [
            sys.executable,
            Path(__file__).with_name("dsl_check_precision.py"),
            tests / "cases.csv",
            tests / "blackbox_l1.csv",
        ]
        for key, value in options.items():
            command.extend(["--" + key.replace("_", "-"), str(value)])
        with log.open("w", encoding="utf-8") as stream:
            result = subprocess.run(
                command, cwd=root, stdout=stream, stderr=subprocess.STDOUT
            )
            stream.write(f"exit={result.returncode}\n")
        require(result.returncode == 0, f"precision resolution failed: {log}")
        require(
            data == snapshot(root, vendor, operator), "inputs changed during preflight"
        )
    require(
        log.read_text(encoding="utf-8").endswith("precision PASS\nexit=0\n"),
        "missing successful precision check",
    )
    require(
        load(settings) == load(root / "blackbox/generation.json")["settings"],
        "installed comparator settings differ from blackbox-gen",
    )
    data["precision_log_sha256"] = digest(log)
    data["settings_sha256"] = digest(settings)
    check_report(report, data, check, "preflight evidence or inputs changed")
    return data


if __name__ == "__main__":
    gate_cli(lambda **args: preflight(**args)["coverage"], __doc__, flag="check")
