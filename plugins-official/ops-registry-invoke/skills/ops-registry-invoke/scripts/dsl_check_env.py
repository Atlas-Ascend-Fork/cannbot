#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Check the DSL toolchain template and architecture."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from dsl_common import GATE_ERRORS, emit, require


def check_template(root):
    """Verify the OpKit template before the first JIT smoke."""
    init = root / "scripts/init_dsl_op.py"
    common = root / "references/common"
    files = [init, root / "references/add_dsl_example/op_dsl/add_dsl.py"]
    common_names = (
        "publish_opkit.py",
        "stage_vendor.py",
        "CMakeLists.txt",
        "build.sh",
        "package/pack_run.sh",
        "tests/st/run.sh",
        "tests/ttk/run.sh",
        "examples/run.sh",
    )
    for name in common_names:
        files.append(common / name)
    emit("\n".join(str(p) for p in files), flush=True)
    missing = [str(p) for p in files if not p.is_file() or not p.stat().st_size]
    require(not missing, f"missing template files: {missing}")
    help_text = subprocess.check_output(
        [sys.executable, "-B", str(init), "--help"], text=True
    )
    emit(help_text)
    for flag in ("--template", "--name", "--output"):
        require(flag in help_text.split(), f"missing init option {flag}")


def chip_family(name):
    """PR, DT and their asys SKU labels share the Ascend 950 compile target."""
    if isinstance(name, str) and re.fullmatch(
        r"(?:Ascend[ _-]?)?950(?:[ _-]?(?:PR|DT))?(?:[_-][0-9][a-z0-9]*)?(?:\s+V[0-9]+)?",
        name.strip(),
        re.IGNORECASE,
    ):
        return "Ascend950"
    return name


def check_platform(hardware, environment=None, spec=None):
    """Route by architecture floor. Verify the actual compiler target separately."""
    soc = hardware.get("soc")
    arch = str(hardware.get("arch"))
    require(
        re.fullmatch(r"[0-9]{4,}", arch) and int(arch) >= 3510,
        "CANNBot-DSL requires NPU architecture >= 3510",
    )
    require(isinstance(soc, str) and soc.strip(), "missing device model")
    family = chip_family(soc)
    require(
        (family == "Ascend950") == (arch == "3510"),
        "unexpected model for NPU architecture",
    )
    if environment is not None:
        target = environment.get("target")
        soc_version = environment.get("soc_version")
        require(
            chip_family(environment.get("soc")) == family
            and str(environment.get("arch")) == arch
            and isinstance(target, str)
            and target.strip()
            and ((target == "dav-3510") == (arch == "3510"))
            and (
                soc_version is None
                or (
                    isinstance(soc_version, str)
                    and soc_version.strip()
                    and ((soc_version == "ascend950") == (arch == "3510"))
                )
            ),
            "DSL environment differs from hardware or uses a mismatched 950 target",
        )
    if spec is not None:
        chips = spec["op"]["platform_constraints"]["supported_chips"]
        require(
            isinstance(chips, list) and any(chip_family(c) == family for c in chips),
            f"supported_chips must cover the detected device family {family}",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("template").add_argument("root", type=Path)
    platform = commands.add_parser("platform")
    platform.add_argument("hardware", type=Path)
    platform.add_argument("--env", type=Path)
    platform.add_argument("--spec", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "template":
            check_template(args.root.resolve())
        elif args.action == "platform":
            hardware = json.loads(args.hardware.read_text(encoding="utf-8"))
            environment = (
                json.loads(args.env.read_text(encoding="utf-8")) if args.env else None
            )
            spec = None
            if args.spec:
                import yaml

                spec = yaml.safe_load(args.spec.read_text(encoding="utf-8"))
            require(
                isinstance(hardware, dict)
                and (not args.env or isinstance(environment, dict))
                and (not args.spec or isinstance(spec, dict)),
                "invalid platform evidence",
            )
            check_platform(hardware, environment, spec)
    except GATE_ERRORS as exc:
        parser.error(str(exc))
    emit(f"{args.action} PASS")


if __name__ == "__main__":
    main()
