#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Join observed calls to their own TTK results."""

import csv
import json
import os
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

import run_negative
from run_negative import write_observed_results


def test_join_by_case_and_api(tmp_path):
    raw = tmp_path / "raw.csv"
    raw.write_text(
        "testcase_name,api_name,precision_status\nb,aclnnB,FAIL\na,aclnnA,FAIL\nc,aclnnC,SKIP\n"
    )
    observed = [{"api": "aclnnAGetWorkspaceSize", "return_code": 161002}]
    records = [
        {"testcase_name": "a", "api_name": "aclnnA", "calls": observed},
        {"testcase_name": "b", "api_name": "aclnnB", "calls": []},
    ]
    (tmp_path / "api-10.jsonl").write_text("\n".join(json.dumps(x) for x in records))
    result = tmp_path / "result.csv"
    write_observed_results(raw, result, tmp_path)
    with result.open() as f:
        rows = list(csv.DictReader(f))
    assert [json.loads(row["observed_api_calls"]) for row in rows] == [[], observed, []]
    assert "observed_api_calls" not in raw.read_text()


@pytest.mark.parametrize(
    "row_names,trace_names",
    [
        (["a"], ["a", "a"]),
        (["a", "a"], ["a"]),
        (["a"], ["other"]),
    ],
)
def test_inconsistent_identity_does_not_publish(tmp_path, row_names, trace_names):
    raw = tmp_path / "raw.csv"
    raw.write_text(
        "testcase_name,api_name\n" + "".join(f"{name},aclnnA\n" for name in row_names)
    )
    records = [
        {"testcase_name": name, "api_name": "aclnnA", "calls": []}
        for name in trace_names
    ]
    (tmp_path / "api-20.jsonl").write_text("\n".join(json.dumps(x) for x in records))
    result = tmp_path / "result.csv"
    with pytest.raises(ValueError):
        write_observed_results(raw, result, tmp_path)
    assert not result.exists()


def test_main_rejects_existing_ttk_backup(tmp_path):
    result = tmp_path / "result_l2.csv"
    backup = result.with_suffix(".ttk.csv")
    backup.write_text("old,backup\n", encoding="utf-8")
    assert run_negative.main(["--expect-total", "1", str(result), "-i", "neg.csv"]) != 0
    assert not result.exists()
    assert backup.read_text(encoding="utf-8") == "old,backup\n"


def test_main_cli_rejects_empty_accept_codes(tmp_path):
    result = tmp_path / "result_l2.csv"
    assert (
        run_negative.main(
            ["--expect-total", "1", "--accept-codes=", str(result), "-i", "neg.csv"]
        )
        != 0
    )
    proc = subprocess.run(
        [
            sys.executable,
            run_negative.__file__,
            "--expect-total",
            "1",
            "--accept-codes=",
            str(result),
            "-i",
            "neg.csv",
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0


def test_ensure_ttk_importable_adds_cwd_checkout_and_pythonpath(tmp_path, monkeypatch):
    (tmp_path / "ttk").mkdir()
    (tmp_path / "ttk" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in ("", str(tmp_path))])

    def missing_spec(_name):
        return None

    monkeypatch.setattr(run_negative.importlib.util, "find_spec", missing_spec)

    run_negative.ensure_ttk_importable()

    assert sys.path[0] == str(tmp_path)
    assert str(tmp_path) in os.environ.get("PYTHONPATH", "").split(os.pathsep)


def test_main_rejects_output_flag_in_ttk_args(tmp_path):
    result = tmp_path / "result_l2.csv"
    for bad_args in (
        ["-i", "neg.csv", "-o", "other.csv"],
        ["-i", "neg.csv", "--output=other.csv"],
    ):
        assert run_negative.main(["--expect-total", "1", str(result), *bad_args]) == 2
        assert not result.exists()


def _install_fake_ttk(monkeypatch, *, return_code=161001):
    ttk_pkg = ModuleType("ttk")
    env_mod = ModuleType("ttk._env")

    def setup_env():
        return None

    env_mod.setup_env = setup_env
    core_pkg = ModuleType("ttk.core_modules")
    aclnn_pkg = ModuleType("ttk.core_modules.aclnn")
    worker_mod = ModuleType("ttk.core_modules.aclnn.worker")
    runtime_mod = ModuleType("ttk.core_modules.aclnn.runtime")
    cli_mod = ModuleType("ttk.cli")

    class AclInterface:
        @staticmethod
        def parse_error(acl_ret, api_name, extra_info, accepted_errors=()):
            return acl_ret

    def execute_on_device(context, dev_id):
        AclInterface.parse_error(return_code, context.api_name + "GetWorkspaceSize", "")

    def cli_main():
        out_path = sys.argv[sys.argv.index("-o") + 1]
        worker_mod.execute_on_device(
            SimpleNamespace(testcase_name="neg_case", api_name="aclnnDemo"), 0
        )
        with open(out_path, "w", encoding="utf-8", newline="") as handle:
            handle.write("testcase_name,api_name,precision_status,precision\n")
            handle.write("neg_case,aclnnDemo,FAIL,NO_OUTPUT\n")

    worker_mod.execute_on_device = execute_on_device
    runtime_mod.AclInterface = AclInterface
    cli_mod.main = cli_main
    aclnn_pkg.worker = worker_mod
    aclnn_pkg.runtime = runtime_mod
    core_pkg.aclnn = aclnn_pkg
    setattr(ttk_pkg, "_env", env_mod)
    ttk_pkg.core_modules = core_pkg
    ttk_pkg.cli = cli_mod

    for name, mod in (
        ("ttk", ttk_pkg),
        ("ttk._env", env_mod),
        ("ttk.core_modules", core_pkg),
        ("ttk.core_modules.aclnn", aclnn_pkg),
        ("ttk.core_modules.aclnn.worker", worker_mod),
        ("ttk.core_modules.aclnn.runtime", runtime_mod),
        ("ttk.cli", cli_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)
    return worker_mod


def test_install_trace_is_idempotent(tmp_path, monkeypatch):
    worker_mod = _install_fake_ttk(monkeypatch)
    run_negative.install_trace(tmp_path)
    first_hook = worker_mod.execute_on_device
    run_negative.install_trace(tmp_path)
    assert worker_mod.execute_on_device is first_hook


def test_main_creates_missing_parent_dir_and_runs_gate(tmp_path, monkeypatch):
    _install_fake_ttk(monkeypatch, return_code=161001)
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    result = tmp_path / "phase2_rerun" / "result_l2-crosscheck.csv"
    rc = run_negative.main(["--expect-total", "1", str(result), "-i", "neg.csv"])
    assert rc == 0
    assert result.is_file()
    assert result.with_suffix(".ttk.csv").is_file()
    with result.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert json.loads(rows[0]["observed_api_calls"]) == [
        {"api": "aclnnDemoGetWorkspaceSize", "return_code": 161001}
    ]
