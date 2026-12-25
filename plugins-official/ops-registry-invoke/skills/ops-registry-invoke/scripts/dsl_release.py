#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Verify the installed OpKit release and its dependency on AOT device binaries."""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from dsl_common import GATE_ERRORS, digest, emit, hashes, load, require, unique


def _resolve_tool(name):
    return shutil.which(name) or name


def kernel_files(kernel):
    """Use one index contract for publication and the isolated AOT removal test."""
    indexes = list(kernel.glob("config/*/binary_info_config.json"))
    require(len(indexes) == 1, f"expected one installed target index under {kernel}")
    index = indexes[0]
    config = load(index)
    binaries, metadata = set(), {index.resolve()}
    for group in config.values():
        for entry in group["binaryList"]:
            for field, paths in (("binPath", binaries), ("jsonPath", metadata)):
                name = entry[field]
                path = (kernel / name).resolve()
                require(
                    str(Path(name)) == name
                    and not Path(name).is_absolute()
                    and ".." not in Path(name).parts
                    and path.is_relative_to(kernel.resolve())
                    and path.is_file()
                    and path.stat().st_size,
                    f"missing, empty or external installed {field}: {name}",
                )
                paths.add(path)
    require(binaries and binaries.isdisjoint(metadata), "invalid AOT index")
    return binaries, metadata


def release_identity(package, vendor):
    kernel = vendor / "op_impl/ai_core/tbe/kernel"
    kernel_files(kernel)
    files = hashes(kernel, (p for p in sorted(kernel.rglob("*")) if p.is_file()))
    require(package.is_file() and package.stat().st_size, f"missing package {package}")
    return {
        "package": digest(package),
        "kernel": files,
    }


def published_package(root):
    build = root / "op/build"
    info = load(build / "opkit-build.json")
    package = Path(info["package_path"])
    require(
        package.is_absolute()
        and package.resolve().is_relative_to(build / "output")
        and package.suffix == ".run",
        "expected the tested output package",
    )
    require(
        package.stat().st_size and digest(package) == info["package_sha256"],
        "stale AOT package digest mismatch",
    )
    return package


def aot_identity(project, vendor, operator, release=None):
    """Bind the isolated run to the tested package and actual executable inputs."""
    if release is None:
        release = release_identity(published_package(project.parent), vendor)
    binary = project / "build/examples" / ("test_aclnn_" + vendor.name)
    return dict(
        operator=operator,
        package_sha256=release["package"],
        kernel_sha256=release["kernel"],
        host_sha256=digest(vendor / "op_api/lib/libcust_opapi.so"),
        example_sha256=digest(binary),
    )


def verify_aot(proof, expected):
    text = proof.read_text(encoding="utf-8")
    records = re.findall(r"^AOT_IDENTITY (.+)$", text, re.M)
    require(
        len(records) == 1
        and json.loads(records[0], object_pairs_hook=unique) == expected,
        "missing or stale AOT identity",
    )
    require(
        "present process exit 0" in text
        and "restored process exit 0" in text
        and re.search(r"missing process exit [1-9]\d* ", text)
        and re.search(r"observed ACLNN status (100000|561000)\b", text)
        and text.strip().endswith("aot PASS"),
        "missing isolated AOT proof",
    )


def published_vendor(root, vendor, operator):
    """Validate publication without depending on the generated blackbox suite."""
    build = root / "op/build"
    require(vendor.parent == build / "install/vendors", "expected the ST installation")
    package = published_package(root)
    release = release_identity(package, vendor)
    env = load(root / "env/dsl-env.json")
    require(
        f"config/{env['soc_version']}/binary_info_config.json" in release["kernel"],
        "installed kernel index differs from selected target",
    )
    library = vendor / "op_api/lib/libcust_opapi.so"
    require(
        library.stat().st_size
        and digest(library) == digest(build / "lib/libcust_opapi.so"),
        "wrong installed Host library",
    )
    header = vendor / f"op_api/include/aclnnop/aclnn_{vendor.name}.h"
    text = header.read_text(encoding="utf-8")
    symbols = subprocess.check_output(
        [_resolve_tool("nm"), "-D", "--defined-only", str(library)], text=True
    )
    lines = [line for line in symbols.splitlines() if line.strip()]
    exports = {line.split()[-1].split("@")[0] for line in lines}
    for suffix in ("GetWorkspaceSize", ""):
        symbol = "aclnn" + operator + suffix
        require(
            symbol in exports and re.search(rf"\b{re.escape(symbol)}\s*\(", text),
            f"missing public entry {symbol}",
        )
    require(
        "device_abi_version=1" in (vendor / "version.info").read_text().splitlines(),
        "wrong installed device ABI",
    )
    return release


def check_example_result(operator, phase, run):
    """Check the application status and the process exit separately."""
    failures = re.findall(
        rf"\b(aclnn{re.escape(operator)}(?:GetWorkspaceSize)?|GetWorkspaceSize) failed: ([1-9]\d*)\b",
        run.stdout,
    )
    verdicts = {
        line.strip().split(":", 1)[1].strip()
        for line in run.stdout.splitlines()
        if line.strip().startswith("RESULT:")
    }
    if phase == "missing":
        require(failures, "missing kernel did not produce an explicit ACLNN failure")
        require(
            0 < run.returncode < 256
            and "RESULT: PASS" not in run.stdout
            and verdicts <= {"FAIL"},
            "missing kernel: require a nonzero process exit and no contradictory result",
        )
        # OpKit on 950 reports 100000 on execution with the kernel tree
        # removed. Issue #334 also allows 561000. A prepare failure proves
        # nothing about the device files, even if the process exited nonzero.
        require(
            len(failures) == 1
            and failures[0][0] == f"aclnn{operator}"
            and failures[0][1] in {"100000", "561000"},
            "missing kernel: expected an isolated ACLNN execution failure",
        )
        return failures[0][1]
    require(
        run.returncode == 0 and verdicts == {"PASS"} and not failures,
        f"{phase}: expected a clean example run without contradictory ACLNN errors",
    )
    return None


def _aot_environment(copy, binary):
    lib = copy / "op_api/lib/libcust_opapi.so"
    needed = subprocess.check_output([_resolve_tool("readelf"), "-d", lib], text=True)
    for line in needed.splitlines():
        if "(NEEDED)" in line:
            require(
                not re.search(r"python|cannbotdsl", line, re.I),
                f"unexpected dependency: {line}",
            )
    env = dict(
        os.environ,
        ASCEND_CUSTOM_OPP_PATH=str(copy),
        LD_LIBRARY_PATH=str(lib.parent)
        + os.pathsep
        + os.environ.get("LD_LIBRARY_PATH", ""),
    )
    linked = subprocess.check_output([_resolve_tool("ldd"), binary], env=env, text=True)
    require(
        str(lib) in linked, "example does not resolve the isolated libcust_opapi.so"
    )
    return env


def _run_aot_phases(copy, tmp, binary, env, operator):
    kernel = copy / "op_impl/ai_core/tbe/kernel"
    binaries, metadata = kernel_files(kernel)
    backups = {}
    for index, path in enumerate(sorted(binaries)):
        backups[path] = Path(tmp) / f"device-{index}"
    emit(f"isolated device binaries {[str(path) for path in backups]}")
    for phase in ("present", "missing", "restored"):
        if phase == "missing":
            for path, backup in backups.items():
                path.rename(backup)
        elif phase == "restored":
            for path, backup in backups.items():
                backup.rename(path)
        require(
            all(path.is_file() for path in metadata)
            and all(path.is_file() == (phase != "missing") for path in backups),
            f"{phase}: inconsistent AOT file state",
        )
        run = subprocess.run(
            [binary],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=120,
            check=False,
        )
        emit(f"{phase} process exit {run.returncode} {run.stdout.strip()}", flush=True)
        if phase == "missing":
            missing = run
        else:
            check_example_result(operator, phase, run)
    status = check_example_result(operator, "missing", missing)
    emit(f"observed ACLNN status {status}")


def check_aot(project, vendor, operator):
    """Run the same binary three times in new processes against an isolated copy."""
    binary = project / "build" / "examples" / ("test_aclnn_" + vendor.name)
    require(binary.is_file(), f"compile the ACLNN example first: {binary}")
    with tempfile.TemporaryDirectory(dir=project / "build") as tmp:
        copy = Path(tmp) / "vendors" / vendor.name
        shutil.copytree(vendor, copy)
        identity = aot_identity(project, copy, operator)
        env = _aot_environment(copy, binary)
        _run_aot_phases(copy, tmp, binary, env, operator)
        require(
            identity == aot_identity(project, vendor, operator),
            "AOT inputs changed during verification",
        )
        emit(f"AOT_IDENTITY {json.dumps(identity, sort_keys=True)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--vendor", type=Path, required=True)
    parser.add_argument("--operator", required=True)
    parser.add_argument(
        "--aot",
        action="store_true",
        help="run isolated present/missing/restored probes",
    )
    args = parser.parse_args()
    root, vendor = args.work_dir.resolve(), args.vendor.resolve()
    try:
        if args.aot:
            check_aot(root / "op", vendor, args.operator)
            emit("aot PASS")
        else:
            emit(
                json.dumps(
                    published_vendor(root, vendor, args.operator), sort_keys=True
                )
            )
    except GATE_ERRORS as exc:
        parser.error(str(exc))
