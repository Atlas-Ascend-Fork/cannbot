#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Shared offline DSL project files. All writes stay under pytest's tmp_path."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.append(str(SCRIPTS))


@pytest.fixture
def put(tmp_path):
    def write(name, value=""):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            value if isinstance(value, str) else json.dumps(value), encoding="utf-8"
        )
        return path

    return write


@pytest.fixture
def package(put):
    path = put("op/build/output/test.run", "installer")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    put("op/build/opkit-build.json", dict(package_path=str(path), package_sha256=sha))
    return path


@pytest.fixture
def vendor(tmp_path, put):
    build = tmp_path / "op/build"
    root = build / "install/vendors/trial"
    for lib in (build / "lib", root / "op_api/lib"):
        put(lib / "libcust_opapi.so", "trial")
    kernel = root / "op_impl/ai_core/tbe/kernel"
    entry = dict(binPath="trial.o", jsonPath="trial.json")
    put(
        kernel / "config/ascend950/binary_info_config.json",
        {"Trial": {"binaryList": [entry]}},
    )
    put(kernel / "trial.o", "device")
    put(kernel / "trial.json", {})
    return root


@pytest.fixture
def run_cli():
    def invoke(script, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / script), *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

    return invoke
