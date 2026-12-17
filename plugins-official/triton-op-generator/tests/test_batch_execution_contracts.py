#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Execution contract tests for batch_test_triton_ops.py."""

import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _load_module():
    """Load batch_test_triton_ops.py as a module (utils/ is not a package)."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(repo_root, "utils", "batch_test_triton_ops.py")
    spec = importlib.util.spec_from_file_location(
        "batch_test_triton_ops_execution", path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["batch_test_triton_ops_execution"] = module
    spec.loader.exec_module(module)
    return module


def make_successful_verifier(verify_dirs):
    """Create a verifier fake that records its temporary working directory."""

    def run(cmd, timeout, cwd=None, env=None):
        name = os.path.basename(cmd[1])
        if name == "freeze_baseline.py":
            return 0, "", ""
        if name == "verify.py":
            verify_dirs["current"] = cwd
            output = cmd[cmd.index("--output") + 1]
            with open(output, "w", encoding="utf-8") as f:
                json.dump({"total_cases": 1, "passed_cases": 1}, f)
            return 0, "", ""
        if name == "benchmark.py":
            with open(
                os.path.join(cwd, "perf_result.json"), "w", encoding="utf-8"
            ) as f:
                json.dump(
                    {"total_cases": 1, "passed_cases": 1, "speedup_vs_torch": 1.2},
                    f,
                )
            return 0, "", ""
        raise AssertionError(f"unexpected script call: {name}")

    return run


@pytest.fixture(scope="module")
def bt():
    return _load_module()


class TestExecutionContracts:
    @staticmethod
    def test_verify_failure_never_invokes_benchmark(bt, tmp_path, monkeypatch):
        calls = []

        def fake_run(cmd, timeout, cwd=None, env=None):
            name = os.path.basename(cmd[1])
            calls.append(name)
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "verify.py":
                output = cmd[cmd.index("--output") + 1]
                with open(output, "w", encoding="utf-8") as f:
                    json.dump({"total_cases": 2, "passed_cases": 1}, f)
                return 1, "", "precision mismatch"
            raise AssertionError(f"unexpected script call: {name}")

        monkeypatch.setattr(bt, "run_command", fake_run)
        op, args = TestExecutionContracts._fixture(tmp_path)
        TestExecutionContracts._patch_scripts(bt, monkeypatch, tmp_path)
        result = bt.test_operator(op, args, 1.0)

        assert result["verify_status"] == "FAIL"
        assert result["benchmark_status"] == "NOT_RUN"
        assert calls == ["freeze_baseline.py", "verify.py"]

    @staticmethod
    def test_stop_on_ast_fail_skips_later_stages_and_cleans_workdir(
        bt, tmp_path, monkeypatch
    ):
        calls = []
        work_dirs = []

        def fake_run(cmd, timeout, cwd=None, env=None):
            name = os.path.basename(cmd[1])
            calls.append(name)
            work_dirs.append(cwd)
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "validate_triton_impl.py":
                return 1, json.dumps({"valid": False, "suggestion": "bad ast"}), ""
            raise AssertionError(f"unexpected script call: {name}")

        monkeypatch.setattr(bt, "run_command", fake_run)
        op, args = TestExecutionContracts._fixture(
            tmp_path, skip_ast=False, stop_on_ast_fail=True, keep_work_dirs=False
        )
        TestExecutionContracts._patch_scripts(bt, monkeypatch, tmp_path)
        result = bt.test_operator(op, args, 1.0)

        assert result["verify_status"] == "AST_FAIL"
        assert result["benchmark_status"] == "NOT_RUN"
        assert calls == ["freeze_baseline.py", "validate_triton_impl.py"]
        assert all(not os.path.isdir(path) for path in work_dirs)

    @staticmethod
    def test_keep_work_dirs_controls_cleanup(bt, tmp_path, monkeypatch):
        verify_dirs = {}
        monkeypatch.setattr(bt, "run_command", make_successful_verifier(verify_dirs))
        retained = None
        try:
            for keep in (False, True):
                op, args = TestExecutionContracts._fixture(
                    tmp_path, keep_work_dirs=keep
                )
                TestExecutionContracts._patch_scripts(bt, monkeypatch, tmp_path)
                result = bt.test_operator(op, args, 1.0)
                assert result["verify_status"] == "PASS"
                current_dir = verify_dirs.get("current")
                assert current_dir is not None
                if keep:
                    retained = current_dir
                    assert os.path.isdir(retained)
                else:
                    assert not os.path.isdir(current_dir)
        finally:
            if retained:
                shutil.rmtree(retained, ignore_errors=True)

    @staticmethod
    def test_prepare_verify_dir_copies_task_and_json_aliases(bt, tmp_path, monkeypatch):
        source = tmp_path / "source"
        source.mkdir()
        (source / "task_alias.py").write_text("# baseline", encoding="utf-8")
        (source / "task_alias.json").write_text('{"case": 1}', encoding="utf-8")
        (source / "other.json").write_text('{"case": 2}', encoding="utf-8")
        (source / "op_generated.py").write_text("# implementation", encoding="utf-8")
        op = {
            "level": "level1",
            "dir": str(source),
            "dir_name": "source",
            "op_name": "1_Add",
            "task_file": str(source / "task_alias.py"),
            "task_dir": str(source),
            "gen_file": str(source / "op_generated.py"),
            "source_desc": str(source / "op_generated.py"),
        }
        _template_op, args = TestExecutionContracts._fixture(
            tmp_path, keep_work_dirs=True
        )
        TestExecutionContracts._patch_scripts(bt, monkeypatch, tmp_path)
        verify_dirs = {}
        monkeypatch.setattr(bt, "run_command", make_successful_verifier(verify_dirs))
        try:
            result = bt.test_operator(op, args, 1.0)
            assert result["verify_status"] == "PASS"
            current_dir = verify_dirs.get("current")
            assert current_dir is not None
            verify = Path(current_dir)
            expected = {
                "1_Add.py",
                "1_Add_torch.py",
                "1_Add_triton_ascend_impl.py",
                "1_Add.json",
                "1_Add_torch.json",
                "task_alias.json",
                "other.json",
            }
            assert expected.issubset({path.name for path in verify.iterdir()})
            assert (verify / "1_Add.py").read_text() == "# baseline"
            assert (verify / "1_Add_torch.json").read_text() == '{"case": 1}'
        finally:
            current_dir = verify_dirs.get("current")
            if current_dir:
                shutil.rmtree(current_dir, ignore_errors=True)

    @staticmethod
    def _fixture(tmp_path, skip_ast=True, stop_on_ast_fail=False, keep_work_dirs=False):
        task_file = tmp_path / "op.py"
        task_file.write_text("class Model:\n    pass\n", encoding="utf-8")
        (tmp_path / "op.json").write_text("{}", encoding="utf-8")
        gen_file = tmp_path / "op_generated.py"
        gen_file.write_text("# implementation", encoding="utf-8")
        op = {
            "level": "level1",
            "dir": str(tmp_path),
            "dir_name": tmp_path.name,
            "op_name": "op",
            "gen_file": str(gen_file),
            "task_file": str(task_file),
            "task_dir": str(tmp_path),
            "source_desc": str(gen_file),
        }
        args = SimpleNamespace(
            skip_ast=skip_ast,
            stop_on_ast_fail=stop_on_ast_fail,
            keep_work_dirs=keep_work_dirs,
            verify_timeout=60,
            warmup=1,
            repeats=1,
            benchmark_timeout=60,
            ascend_device=None,
            non_compute_ops=set(),
        )
        return op, args

    @staticmethod
    def _patch_scripts(bt, monkeypatch, tmp_path):
        monkeypatch.setattr(bt, "SKILL_DIR", str(tmp_path))
        for name, filename in (
            ("VALIDATE_SCRIPT", "validate_triton_impl.py"),
            ("VERIFY_SCRIPT", "verify.py"),
            ("BENCHMARK_SCRIPT", "benchmark.py"),
        ):
            monkeypatch.setattr(bt, name, str(tmp_path / filename))
