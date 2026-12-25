#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Read-only OpKit checks over raw blackbox-tester and st-verifier evidence."""

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

from dsl_common import digest, gate_cli, load, read_cases, require
from dsl_preflight import preflight
from dsl_rejection_controls import load_controls, verify_pairs
from dsl_release import release_identity
from dsl_result import check_result, positive_results, read_rejections

SKILLS = Path(__file__).absolute().parents[2]
SHARED = SKILLS / "blackbox-tester"
ST_CHECK = SKILLS / "st-verifier/scripts/check_runtime_result.py"


def attempt(folder, root, phase):
    name = (folder / f"{phase}.path").read_text(encoding="utf-8").strip()
    directory = (root / name).resolve()
    require(
        not Path(name).is_absolute()
        and directory.parent == folder
        and directory.name.startswith(phase + "-"),
        f"invalid {phase} attempt",
    )
    return directory


def verify_hashes(path, expected):
    """Check GNU sha256sum output against an independent set of file names."""
    entries = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        sha, sep, name = line.partition("  ")
        require(sep and name not in entries, f"{path}: invalid or repeated file")
        entries[name] = sha
    require(entries.keys() == expected.keys(), f"{path}: changed file list")
    for name, source in expected.items():
        require(entries[name] == digest(source), f"{path}: changed {name}")


def verify_origin(directory, vendor, operator):
    result = subprocess.run(
        [
            sys.executable,
            str(SHARED / "check_op_binpath.py"),
            str(directory / "run.log"),
            "--optype",
            operator,
            "--expect-dir",
            str(vendor),
        ],
        capture_output=True,
        text=True,
    )
    # 2 means OpKit emitted no recognizable bin path. Never accept a mismatched path.
    require(
        result.returncode == 0
        or (
            result.returncode == 2
            and "[check-origin] WARN:" in result.stdout + result.stderr
        ),
        result.stderr or result.stdout or "wrong kernel origin",
    )
    return "bin-path" if result.returncode == 0 else "loader-and-isolated-aot"


def verify_loader(directory, library, phase):
    loaded = (directory / "loaded.log").read_text(encoding="utf-8").splitlines()
    suffix = "calling init: " + str(library)
    require(
        loaded and all(line.strip().endswith(suffix) for line in loaded),
        f"{phase}: wrong loaded library",
    )


def _null_guard(wrapper, operator, name, case, row, expected):
    slot = re.fullmatch(r"tensor_view_shapes\[(\d+)\]", expected["invalid_factor"])
    require(
        slot and re.fullmatch(r"[\w.-]+", name) and name not in (".", ".."),
        f"{name}: missing plog for a non-null rejection",
    )
    index = int(slot[1])
    shapes = ast.literal_eval(case["tensor_view_shapes"])
    require(
        [i for i, shape in enumerate(shapes) if shape is None] == [index]
        and shapes == ast.literal_eval(row["tensor_view_shapes"]),
        f"{name}: expected exactly one null tensor at slot {index}",
    )
    source = wrapper.read_text(encoding="utf-8")
    function = re.search(
        rf"\baclnn{re.escape(operator)}GetWorkspaceSize\s*\(([^)]*)\)\s*\{{(.*?)(?=\n\}})",
        source,
        re.S,
    )
    require(function, f"{name}: missing generated prepare wrapper")
    tensors = re.findall(r"\baclTensor\s*\*\s*(\w+)", function[1])
    require(len(tensors) == len(shapes), f"{name}: tensor slot mismatch")
    arg = tensors[index]
    guard = expected["expected_reason"].strip()
    checks = re.findall(
        r"if\s*\(([^()]+)\)\s*\{\s*return\s+ACLNN_ERR_PARAM_NULLPTR\s*;\s*\}",
        function[2],
    )
    require(
        guard in [g.strip() for g in checks]
        and "!" + arg in [t.strip() for t in guard.split("||")],
        f"{name}: wrong wrapper guard for {arg}",
    )
    return guard, arg


def verify_null_probe(
    directory, vendor, package, wrapper, operator, name, case, row, expected
):
    """Require an independent prepare call and its valid control for a silent null guard."""
    guard, arg = _null_guard(wrapper, operator, name, case, row, expected)
    proof = directory / "native-null" / name
    library = vendor / "op_api/lib/libcust_opapi.so"
    files = [
        library,
        package,
        wrapper,
        directory / "input.csv",
        directory / "input.rejections.csv",
    ]
    for filename in ("probe.cpp", "probe", "probe.log", "loaded.log", "exit.code"):
        files.append(proof / filename)
    verify_hashes(proof / "proof.sha256", {str(p): p for p in files})
    verify_loader(proof, library, name)
    log = (proof / "probe.log").read_text(encoding="utf-8").splitlines()
    require(
        (proof / "exit.code").read_text().strip() == "0"
        and (proof / "probe").stat().st_size
        and f"aclnn{operator}GetWorkspaceSize" in (proof / "probe.cpp").read_text()
        and log
        == [
            f"NULL {name} {arg} status=161001 workspace=0 executor=null",
            f"CONTROL {expected['control_id']} status=0 executor=nonnull",
        ],
        f"{name}: invalid native null evidence or control",
    )
    return guard, digest(proof / "proof.sha256")


def verify_run(
    directory,
    phase,
    snapshot,
    plugin,
    library,
    root,
    expected_exit,
    execution,
    ids=None,
    trace_count=0,
):
    verify_loader(directory, library, phase)
    argv = (directory / "argv").read_bytes().decode().rstrip("\0").split("\0")
    repeat = (
        ["--dl=1", "--run=10"]
        if phase in {"determinism", "docs-determinism"}
        else ["--run=1"]
    )
    mode = ["--compare", "cross_check" if ids else "mixed"]
    if ids:
        mode += ["--config", str(root / "ttk.conf.yaml"), "-t", ",".join(ids)]
    args = (
        ["-i", str(snapshot)]
        + ["--pc=1", "--task-prof=false", "--warmup=false"]
        + ["--device-whitelist", execution["device"], "--seed", str(execution["seed"])]
        + ["--input-dist", execution["distribution"], *repeat, "--plugin", str(plugin)]
        + mode
    )
    result = str(directory / "result.csv")
    if trace_count:
        expected = [
            execution["python"],
            str(SHARED / "run_negative.py"),
            "--expect-total",
            str(trace_count),
            result,
            *args,
        ]
    else:
        expected = [execution["python"], "-m", "ttk", "aclnn", *args, "-o", result]
    require(argv == expected, f"{phase}: unexpected TTK command or execution settings")
    require(
        int((directory / "exit.code").read_text()) == expected_exit,
        f"{phase}: TTK exit code",
    )


def verify_observed_calls(directory, rows, native):
    """Bind the shared runner's API observations to the original TTK rows."""
    raw = read_cases(directory / "result.ttk.csv", result=True)
    require(raw.keys() == rows.keys(), "raw TTK case IDs changed")
    for name, row in rows.items():
        calls = json.loads(row.get("observed_api_calls") or "[]")
        require(
            {k: v for k, v in row.items() if k != "observed_api_calls"} == raw[name],
            f"{name}: raw TTK result changed",
        )
        expected = {
            "api": row["api_name"] + "GetWorkspaceSize",
            "return_code": 161001 if name in native else 161002,
        }
        require(
            isinstance(calls, list)
            and calls
            and all(call == expected for call in calls),
            f"{name}: missing or conflicting GetWorkspaceSize rejection",
        )


def _attempt_inputs(directory, phase, source, root, vendor, pre, negative):
    tests = root / "op/tests/ttk"
    plugin = tests / "golden.py"
    library = vendor / "op_api/lib/libcust_opapi.so"
    kernel = vendor / "op_impl/ai_core/tbe/kernel"
    files = [
        source,
        plugin,
        library,
        Path(pre["package_path"]),
        root / "spec/spec.yaml",
        tests / "preflight.json",
        tests / "settings.json",
        tests / "aot-proof.RECORD.md",
    ]
    if phase in {"positive", "docs-determinism"}:
        files.append(root / "docs-consistency/settings.json")
    if negative:
        guards = source.with_suffix(".rejections.csv")
        files.append(guards)
        require(
            digest(guards) == digest(directory / "input.rejections.csv"),
            "changed rejection map",
        )
    files.extend(p for p in kernel.rglob("*") if p.is_file())
    verify_hashes(directory / "inputs.sha256", {str(p): p for p in files})
    snapshot, result = directory / "input.csv", directory / "result.csv"
    require(digest(snapshot) == digest(source), f"{phase}: stale input snapshot")
    return plugin, library, snapshot, result


def _negative_results(directory, root, vendor, pre, operator, snapshot, result):
    native = {}

    def null_probe(name, case, row, expected):
        wrapper = (
            root
            / "op/build/opkit/aclnn"
            / vendor.name
            / "op_api"
            / f"aclnn_{vendor.name}.cpp"
        )
        guard, native[name] = verify_null_probe(
            directory,
            vendor,
            Path(pre["package_path"]),
            wrapper,
            operator,
            name,
            case,
            row,
            expected,
        )
        return guard

    rows = check_result(
        result, cases=snapshot, opkit=operator, negative=True, null_probe=null_probe
    )
    if (SHARED / "run_negative.py").is_file():
        verify_observed_calls(directory, rows, native)
        return native, len(rows)
    return native, 0


def _verify_attempt_files(directory, phase, trace_count, failed):
    files_per_run = "result.csv run.log loaded.log gate.log exit.code argv".split()
    raw = ["input.csv", "inputs.sha256", *files_per_run]
    if trace_count:
        raw.append("result.ttk.csv")
    if failed:
        raw.extend("cross/" + name for name in files_per_run)
        raw.append("cross/config.sha256")
    verify_hashes(
        directory / "evidence.sha256", {name: directory / name for name in raw}
    )
    require(
        all((directory / name).stat().st_size for name in raw),
        f"{phase}: empty evidence",
    )


def _verify_determinism(directory, snapshot, result):
    checked = subprocess.check_output(
        [
            sys.executable,
            str(ST_CHECK),
            "determinism",
            "--cases",
            str(snapshot),
            "--attempt",
            str(result),
            str(directory / "run.log"),
        ],
        text=True,
    )
    require(
        json.loads(checked) == load(directory / "determinism.json"),
        "stale repeat report",
    )


def verify_attempt(directory, phase, source, root, vendor, pre, operator, settings):
    negative = phase in {"negative", "l2"}
    plugin, library, snapshot, result = _attempt_inputs(
        directory, phase, source, root, vendor, pre, negative
    )
    if negative:
        native, trace_count = _negative_results(
            directory, root, vendor, pre, operator, snapshot, result
        )
        failed = []
    else:
        native = {}
        trace_count = 0
        failed = positive_results(directory, operator, settings)
    _verify_attempt_files(directory, phase, trace_count, failed)
    verify_run(
        directory,
        phase,
        snapshot,
        plugin,
        library,
        root,
        int((negative and not trace_count) or bool(failed)),
        pre["execution"],
        trace_count=trace_count,
    )
    if failed:
        cross = directory / "cross"
        verify_hashes(
            cross / "config.sha256",
            {str(root / "ttk.conf.yaml"): root / "ttk.conf.yaml"},
        )
        verify_run(
            cross, phase, snapshot, plugin, library, root, 0, pre["execution"], failed
        )
    if phase in {"determinism", "docs-determinism"}:
        _verify_determinism(directory, snapshot, result)
    return len(read_cases(snapshot)), failed, native


def _postcheck_suites(root, tests, probes):
    if probes:
        folder = root / "docs-consistency/results"
        positive = root / "docs-consistency/cases/positive.csv"
        negative = root / "docs-consistency/cases/negative.csv"
        cases = {
            "positive": positive,
            "negative": negative,
            "docs-determinism": positive,
        }
        settings = load(root / "docs-consistency/settings.json")
        controls = [positive]
    else:
        folder = root / "op/tests/e2e"
        cases = {
            "smoke": folder / "smoke.csv",
            "l0": tests / "cases.csv",
            "l1": tests / "blackbox_l1.csv",
            "l2": tests / "blackbox_l2_neg.csv",
            "determinism": tests / "cases.csv",
        }
        require(
            list(read_cases(cases["smoke"]).items())
            == list(read_cases(cases["l0"]).items())[:1],
            "smoke must contain exactly the first L0 row",
        )
        settings = load(tests / "settings.json")
        controls = [cases["l0"], cases["l1"]]
    passed = load_controls(controls)
    require(
        settings.keys() == passed.keys(),
        "precision settings do not match positive suites",
    )
    return folder, cases, settings, passed


def postcheck(root, operator, vendor, probes=False):
    tests = root / "op/tests/ttk"
    build = root / "op/build"
    installed = build / "install/vendors" / vendor.name
    expected = installed if probes else build / "e2e-install/vendors" / vendor.name
    require(vendor == expected, "wrong vendor root")
    pre = preflight(root, installed, operator, True)
    # ST and its AOT proof are already checked. Only the clean install is independent.
    if not probes:
        require(
            release_identity(Path(pre["package_path"]), vendor) == pre["release"],
            "changed installed kernel",
        )
        library = "op_api/lib/libcust_opapi.so"
        require(
            digest(vendor / library)
            == pre["inputs"][str((installed / library).relative_to(root))],
            "wrong installed library",
        )
    folder, cases, settings, passed = _postcheck_suites(root, tests, probes)
    counts, records, adjudicated, null_probes = {}, {}, {}, {}
    for phase, source in cases.items():
        directory = attempt(folder, root, phase)
        counts[phase], adjudicated[phase], native = verify_attempt(
            directory, phase, source, root, vendor, pre, operator, settings
        )
        records[phase] = digest(directory / "evidence.sha256")
        null_probes.update(native)
        if phase in {"negative", "l2"}:
            # Every selected control was checked above, on the same release.
            verify_pairs(read_cases(source), passed, read_rejections(source))
    origin = verify_origin(
        attempt(folder, root, "positive" if probes else "smoke"),
        vendor,
        operator,
    )
    return {
        "package_sha256": pre["release"]["package"],
        "cases": counts,
        "cross_check": adjudicated,
        "native_null": null_probes,
        "operator": operator,
        "evidence": records,
        "origin": origin,
    }


if __name__ == "__main__":
    gate_cli(postcheck, __doc__, flag="probes")
