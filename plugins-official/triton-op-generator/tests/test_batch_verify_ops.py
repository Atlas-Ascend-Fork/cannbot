#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Unit tests for utils/batch_verify_ops.py reporting and partial-stage handling.

Run with: python3 -m unittest discover -s tests -p "test_batch_verify_ops.py" -v
"""

import argparse
import csv
import importlib.util
import io
import json
import logging
import queue
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock


def _load_module():
    """Load batch_verify_ops.py as a module (utils/ is not a package)."""
    plugin_root = Path(__file__).resolve().parents[1]
    path = plugin_root / "utils" / "batch_verify_ops.py"
    spec = importlib.util.spec_from_file_location("batch_verify_ops", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["batch_verify_ops"] = module
    spec.loader.exec_module(module)
    return module


bvo = _load_module()


@contextmanager
def _capture_log(target_logger, level=logging.INFO):
    """Attach a temporary StringIO handler to capture logger output in tests."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(message)s"))
    target_logger.addHandler(handler)
    try:
        yield buf
    finally:
        target_logger.removeHandler(handler)


def _make_result(op_num=1, op_name="1_Add", **overrides):
    row = dict.fromkeys(bvo.CSV_FIELDS)
    row.update(
        op_num=op_num,
        op_name=op_name,
        device=0,
        impl_file=f"{op_name}_generated.py",
        task_file=f"{op_name}.py",
        prep_error="",
        ast_reason="",
        verify_status="NOT_RUN",
        verify_total_cases=0,
        verify_passed_cases=0,
        verify_failed_cases=0,
        verify_error_summary="",
        benchmark_status="NOT_RUN",
        benchmark_error="",
        elapsed_seconds=0.0,
    )
    row.update(overrides)
    return row


def _render_report(rows):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        report_path = tmp_path / "report.md"
        bvo.write_report(rows, [], str(tmp_path / "out.csv"), str(report_path), 1.0)
        return report_path.read_text(encoding="utf-8")


def _fake_verify_only_command(cmd, **_kwargs):
    script_name = Path(cmd[1]).name
    if script_name == "freeze_baseline.py":
        return 0, "", ""
    if script_name == "verify.py":
        out_idx = cmd.index("--output") + 1
        payload = {
            "total_cases": 3,
            "passed_cases": 3,
            "failed_cases": 0,
            "failures": [],
        }
        Path(cmd[out_idx]).write_text(json.dumps(payload), encoding="utf-8")
        return 0, "", ""
    raise AssertionError(f"unexpected script call: {script_name}")


def _fake_freeze_fail_command(cmd, **_kwargs):
    if Path(cmd[1]).name == "freeze_baseline.py":
        return 1, "", "bad anchor"
    raise AssertionError(f"unexpected script call: {Path(cmd[1]).name}")


def _fake_bench_cases_command(cmd, **_kwargs):
    name = Path(cmd[1]).name
    if name == "freeze_baseline.py":
        return 0, "", ""
    if name == "verify.py":
        out_path = Path(cmd[cmd.index("--output") + 1])
        payload = {"total_cases": 2, "passed_cases": 2, "failures": []}
        out_path.write_text(json.dumps(payload), encoding="utf-8")
        return 0, "", ""
    if name == "benchmark.py":
        out_path = Path(cmd[cmd.index("--output") + 1])
        if "2_BenchPass" in str(out_path.parent):
            payload = {"total_cases": 2, "passed_cases": 2, "speedup_vs_torch": 1.5}
            out_path.write_text(json.dumps(payload), encoding="utf-8")
            return 0, "", ""
        return 1, "", "perf oom"
    raise AssertionError(f"unexpected script call: {name}")


def _fake_ast_cases_command(cmd, **kwargs):
    name = Path(cmd[1]).name
    if name == "freeze_baseline.py":
        return 0, "", ""
    if name == "validate_triton_impl.py":
        if "1_AstPass" in str(kwargs.get("cwd", "")):
            return 0, json.dumps({"valid": True}), ""
        return 1, json.dumps({"valid": False, "suggestion": "bad ast"}), ""
    raise AssertionError(f"unexpected script call: {name}")


def _run_worker_once(tmp_path, op, args, fake_cmd):
    task_q = queue.Queue()
    task_q.put(op)
    wctx = bvo.WorkerContext(args, [], str(tmp_path / "out.csv"), 1)
    with mock.patch.object(bvo, "run_command", side_effect=fake_cmd):
        with _capture_log(bvo.logger) as buf:
            bvo.worker(0, task_q, wctx)
    return buf.getvalue()


def _make_temp_op_and_args(tmp_path, stage_set, stop_on_ast_fail=False):
    task_py = tmp_path / "1_Add.py"
    task_json = tmp_path / "1_Add.json"
    impl_py = tmp_path / "1_Add_generated.py"
    task_py.write_text("# baseline\n", encoding="utf-8")
    task_json.write_text("{}", encoding="utf-8")
    impl_py.write_text("# impl\n", encoding="utf-8")
    op = {
        "op_num": 1,
        "op_name": "1_Add",
        "impl_file": str(impl_py),
        "task_py": str(task_py),
        "task_json": str(task_json),
    }
    args = argparse.Namespace(
        scripts_dir=str(tmp_path),
        stage_set=set(stage_set),
        stop_on_ast_fail=stop_on_ast_fail,
        non_compute_ops=set(),
        verify_timeout=60,
        warmup=1,
        repeats=1,
        benchmark_timeout=60,
        keep_work_dirs=False,
    )
    return op, args


class TestPartialStageReporting(unittest.TestCase):
    def test_report_buckets_distinguish_skipped_and_failed_stages(self):
        cases = [
            (1, "1_Full", {"ast_valid": True, "verify_status": "PASS"}),
            (2, "2_AstFail", {"ast_valid": False, "verify_status": "PASS"}),
            (3, "3_SkipAst", {"ast_valid": None, "verify_status": "PASS"}),
            (4, "4_StopAst", {"ast_valid": False, "verify_status": "SKIPPED_AST_FAIL"}),
            (5, "5_VerifyFail", {"ast_valid": None, "verify_status": "FAIL"}),
            (6, "6_AstOnlyPass", {"ast_valid": True, "verify_status": "NOT_RUN"}),
            (7, "7_AstOnlyFail", {"ast_valid": False, "verify_status": "NOT_RUN"}),
            (
                8,
                "8_BenchFail",
                {"verify_status": "NOT_RUN", "benchmark_status": "FAIL"},
            ),
            (
                9,
                "9_BenchPass",
                {"verify_status": "NOT_RUN", "benchmark_status": "PASS"},
            ),
            (
                10,
                "10_AstBenchPass",
                {
                    "ast_valid": True,
                    "verify_status": "NOT_RUN",
                    "benchmark_status": "PASS",
                },
            ),
            (11, "11_AllNotRun", {}),
        ]
        rows = [_make_result(num, name, **kw) for num, name, kw in cases]
        report_text = _render_report(rows)
        self.assertIn("| 全通过 | 1 | 1 |", report_text)
        self.assertIn("| 精度通过（未跑 AST） | 1 | 3 |", report_text)
        self.assertIn("| AST 与性能通过（未跑精度） | 1 | 10 |", report_text)
        self.assertIn("| AST 通过（未跑精度） | 1 | 6 |", report_text)
        self.assertIn("| 性能通过（未跑精度） | 1 | 9 |", report_text)
        self.assertIn("| 精度过但 AST 不过 | 1 | 2 |", report_text)
        self.assertIn("| 精度不过 | 1 | 5 |", report_text)
        self.assertIn("| AST 不过 | 2 | 4, 7 |", report_text)
        self.assertIn("| 性能不过 | 1 | 8 |", report_text)
        self.assertIn("| 其他 | 1 | 11 |", report_text)

    def test_verify_pass_with_benchmark_fail_classified_as_perf_failure(self):
        rows = [
            _make_result(
                1,
                "1_FullBenchFail",
                ast_valid=True,
                verify_status="PASS",
                benchmark_status="FAIL",
                benchmark_error="0/4 用例通过; timeout",
            ),
            _make_result(
                2,
                "2_SkipAstBenchFail",
                ast_valid=None,
                verify_status="PASS",
                benchmark_status="FAIL",
                benchmark_error="perf_result.json 未生成或读取失败 (rc=1): oom",
            ),
            _make_result(
                3,
                "3_AstAndBenchFail",
                ast_valid=False,
                ast_reason="fallback detected",
                verify_status="PASS",
                benchmark_status="FAIL",
                benchmark_error="0/4 用例通过",
            ),
        ]
        report_text = _render_report(rows)
        self.assertIn("| 性能不过 | 2 | 1, 2 |", report_text)
        self.assertIn("| 精度过但 AST 不过 | 1 | 3(AST+perf) |", report_text)
        self.assertIn("AST: fallback detected; perf: 0/4 用例通过", report_text)
        self.assertNotIn("| 全通过 |", report_text)

        with _capture_log(bvo.logger) as buf:
            bvo.print_summary(rows, [])
        out = buf.getvalue()
        self.assertIn("性能通过:   0 | 加速比 >=1.0: 0", out)
        self.assertIn("PASS/PERF_FAIL", out)
        self.assertIn("1_FullBenchFail", out)
        self.assertIn("2_SkipAstBenchFail", out)
        self.assertIn("AST: fallback detected; perf: 0/4 用例通过", out)

    def test_summary_annotates_multi_stage_failures_without_changing_single(self):
        cases = [
            (1, "1_AstAndVerify", {"ast_valid": False, "verify_status": "FAIL"}),
            (
                2,
                "2_AstAndPerfOnly",
                {
                    "ast_valid": False,
                    "verify_status": "NOT_RUN",
                    "benchmark_status": "FAIL",
                },
            ),
            (3, "3_SingleAst", {"ast_valid": False, "verify_status": "NOT_RUN"}),
        ]
        rows = [_make_result(num, name, **kw) for num, name, kw in cases]
        report_text = _render_report(rows)
        self.assertIn("| 精度不过 | 1 | 1(AST+verify) |", report_text)
        self.assertIn("| AST 不过 | 2 | 2(AST+perf), 3 |", report_text)

    def test_report_detail_marks_skipped_ast_and_typeless_failure(self):
        rows = [
            _make_result(1, "1_Ok", ast_valid=True, verify_status="PASS"),
            _make_result(
                2,
                "2_AstFail",
                ast_valid=False,
                ast_regression_type="fallback",
                verify_status="PASS",
            ),
            _make_result(
                3,
                "3_SkipAst",
                ast_valid=None,
                verify_status="PASS",
                verify_passed_cases=5,
                verify_total_cases=5,
            ),
            _make_result(
                4,
                "4_AstFailNoType",
                ast_valid=False,
                ast_regression_type=None,
                verify_status="SKIPPED_AST_FAIL",
            ),
        ]
        report_text = _render_report(rows)
        self.assertIn("| 1 | 1_Ok | OK | PASS |", report_text)
        self.assertIn("| 2 | 2_AstFail | FAIL(type=fallback) | PASS |", report_text)
        self.assertIn("| 3 | 3_SkipAst | - | PASS | 5/5 |", report_text)
        self.assertIn("| 4 | 4_AstFailNoType | FAIL | SKIPPED_AST_FAIL |", report_text)
        self.assertNotIn("FAIL(type=None)", report_text)

    def test_verify_error_freeze_and_skipped_bench_buckets(self):
        cases = [
            (
                1,
                "1_VerifyError",
                {
                    "ast_valid": True,
                    "verify_status": "ERROR",
                    "benchmark_status": "SKIPPED_VERIFY_FAIL",
                },
            ),
            (
                2,
                "2_FreezeFail",
                {
                    "prep_status": "FREEZE_FAIL",
                    "prep_error": "freeze_baseline.py 失败 (rc=1)",
                },
            ),
            (
                3,
                "3_VerifyFailSkipBench",
                {
                    "ast_valid": True,
                    "verify_status": "FAIL",
                    "benchmark_status": "SKIPPED_VERIFY_FAIL",
                },
            ),
        ]
        rows = [_make_result(num, name, **kw) for num, name, kw in cases]
        report_text = _render_report(rows)
        self.assertIn("| 精度不过 | 2 | 1, 3 |", report_text)
        self.assertIn("| 前置失败 | 1 | 2 |", report_text)
        self.assertNotIn("| 性能不过 |", report_text)
        self.assertNotIn("verify+perf", report_text)

    def test_report_summary_does_not_misclassify_skip_ast_batch(self):
        rows = [
            _make_result(
                7,
                "7_Matmul",
                ast_valid=None,
                verify_status="PASS",
                verify_passed_cases=4,
                verify_total_cases=4,
            ),
            _make_result(
                8,
                "8_StopAst",
                ast_valid=False,
                verify_status="SKIPPED_AST_FAIL",
            ),
            _make_result(
                9,
                "9_BenchFail",
                ast_valid=None,
                verify_status="NOT_RUN",
                benchmark_status="FAIL",
            ),
        ]
        report_text = _render_report(rows)
        self.assertIn("| 精度通过（未跑 AST） | 1 | 7 |", report_text)
        self.assertIn("| AST 不过 | 1 | 8 |", report_text)
        self.assertIn("| 性能不过 | 1 | 9 |", report_text)
        self.assertNotIn("精度过但 AST 不过", report_text)
        self.assertNotIn("| 精度不过 |", report_text)

    def test_print_summary_ignores_not_run_stages(self):
        rows = [
            _make_result(
                1,
                "1_SkipAstPass",
                ast_valid=None,
                verify_status="PASS",
                verify_passed_cases=5,
                verify_total_cases=5,
            ),
            _make_result(2, "2_AstOnlyPass", ast_valid=True, verify_status="NOT_RUN"),
            _make_result(
                3,
                "3_BenchOnlyPass",
                ast_valid=None,
                verify_status="NOT_RUN",
                benchmark_status="PASS",
                speedup_vs_torch=1.8,
            ),
        ]
        with _capture_log(bvo.logger) as buf:
            bvo.print_summary(rows, [])
        out = buf.getvalue()
        self.assertIn("AST 未执行: 2", out)
        self.assertIn("精度未执行: 2", out)
        self.assertNotIn("有问题的算子:", out)

        full_row = _make_result(1, "1_FullPass", ast_valid=True, verify_status="PASS")
        with _capture_log(bvo.logger) as full_buf:
            bvo.print_summary([full_row], [])
        full_out = full_buf.getvalue()
        self.assertNotIn("AST 未执行:", full_out)
        self.assertNotIn("精度未执行:", full_out)

    def test_print_summary_flags_real_failures_with_notes(self):
        rows = [
            _make_result(1, "1_SkipAstPass", ast_valid=None, verify_status="PASS"),
            _make_result(
                4,
                "4_BenchOnlyFail",
                ast_valid=None,
                verify_status="NOT_RUN",
                benchmark_status="FAIL",
                benchmark_error="0/3 用例通过; timeout",
            ),
            _make_result(
                5,
                "5_AstOnlyFail",
                ast_valid=False,
                ast_reason="fallback detected",
                verify_status="NOT_RUN",
            ),
        ]
        with _capture_log(bvo.logger) as buf:
            bvo.print_summary(rows, [])
        out = buf.getvalue()
        self.assertIn("有问题的算子:", out)
        self.assertNotIn("1_SkipAstPass", out)
        self.assertIn("4_BenchOnlyFail", out)
        self.assertIn("PERF_FAIL", out)
        self.assertIn("AST=-", out)
        self.assertIn("0/3 用例通过; timeout", out)
        self.assertIn("5_AstOnlyFail", out)
        self.assertIn("AST_FAIL", out)
        self.assertIn("fallback detected", out)

    def test_end_to_end_skip_ast_flow_report_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            op, args = _make_temp_op_and_args(Path(tmp), {"verify"})
            with mock.patch.object(
                bvo, "run_command", side_effect=_fake_verify_only_command
            ):
                result = bvo.test_operator(op, device=0, args=args)

            self.assertIsNone(result["ast_valid"])
            self.assertEqual(result["verify_status"], "PASS")
            report_text = _render_report([result])
            self.assertIn("| 精度通过（未跑 AST） | 1 | 1 |", report_text)
            self.assertIn("| 1 | 1_Add | - | PASS | 3/3 |", report_text)
            self.assertNotIn("精度过但 AST 不过", report_text)
            self.assertNotIn("FAIL(type=None)", report_text)
            with _capture_log(bvo.logger) as buf:
                bvo.print_summary([result], [])
            out = buf.getvalue()
            self.assertIn("AST 未执行: 1", out)
            self.assertNotIn("有问题的算子:", out)

    def test_freeze_fail_in_non_verify_stages_reported_as_prep_failure(self):
        results = []
        with tempfile.TemporaryDirectory() as tmp:
            for idx, stage in enumerate(("ast", "benchmark"), start=1):
                op, args = _make_temp_op_and_args(Path(tmp), {stage})
                op["op_num"] = idx
                op["op_name"] = f"{idx}_Add"
                with mock.patch.object(
                    bvo, "run_command", side_effect=_fake_freeze_fail_command
                ):
                    res = bvo.test_operator(op, device=0, args=args)
                self.assertEqual(res["prep_status"], "FREEZE_FAIL")
                self.assertEqual(res["verify_status"], "NOT_RUN")
                self.assertIsNone(res["ast_valid"])
                self.assertEqual(res["benchmark_status"], "NOT_RUN")
                results.append(res)

        report_text = _render_report(results)
        self.assertIn("| 前置失败 | 2 | 1, 2 |", report_text)
        self.assertNotIn("精度不过", report_text)
        with _capture_log(bvo.logger) as buf:
            bvo.print_summary(results, [])
        out = buf.getvalue()
        self.assertIn("前置失败:   2", out)
        self.assertIn("AST 未执行: 2", out)
        self.assertIn("精度未执行: 2", out)
        self.assertIn("bad anchor", out)

    def test_long_ast_error_preserves_verify_and_benchmark_root_causes(self):
        row = _make_result(
            1,
            "1_MultiLongFail",
            ast_valid=False,
            ast_reason="A" * 300,
            verify_status="FAIL",
            verify_error_summary="VERIFY_ROOT_CAUSE: max diff 0.5",
            benchmark_status="FAIL",
            benchmark_error="BENCH_ROOT_CAUSE: timeout",
        )
        report_text = _render_report([row])
        detail_row = next(
            ln for ln in report_text.splitlines() if ln.startswith("| 1 | 1_MultiLong")
        )
        note_cell = detail_row.split("|")[-2].strip()
        self.assertLessEqual(len(note_cell), 200)
        self.assertIn("AST:", note_cell)
        self.assertIn("VERIFY_ROOT_CAUSE", note_cell)
        self.assertIn("BENCH_ROOT_CAUSE", note_cell)

        with _capture_log(bvo.logger) as buf:
            bvo.print_summary([row], [])
        out = buf.getvalue()
        op_line = next(ln for ln in out.splitlines() if "1_MultiLongFail" in ln)
        note_part = op_line.split("0/0  ", 1)[1]
        self.assertLessEqual(len(note_part), 100)
        self.assertIn("AST:", note_part)
        self.assertIn("VERIFY_ROOT_CAUSE", note_part)
        self.assertIn("BENCH_ROOT_CAUSE", note_part)

    def test_stop_on_ast_fail_counts_verify_not_run_in_summary(self):
        def fake_ast_fail(cmd, **_kwargs):
            name = Path(cmd[1]).name
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "validate_triton_impl.py":
                payload = {
                    "valid": False,
                    "regression_type": "fallback",
                    "suggestion": "bad ast",
                }
                return 1, json.dumps(payload), ""
            raise AssertionError(f"unexpected script call: {name}")

        with tempfile.TemporaryDirectory() as tmp:
            op, args = _make_temp_op_and_args(
                Path(tmp), {"ast", "verify", "benchmark"}, stop_on_ast_fail=True
            )
            with mock.patch.object(bvo, "run_command", side_effect=fake_ast_fail):
                res = bvo.test_operator(op, device=0, args=args)
            self.assertEqual(res["verify_status"], "SKIPPED_AST_FAIL")
            with _capture_log(bvo.logger) as buf:
                bvo.print_summary([res], [])
            self.assertIn("精度未执行: 1", buf.getvalue())

            op2, args2 = _make_temp_op_and_args(
                Path(tmp), {"ast", "benchmark"}, stop_on_ast_fail=True
            )
            with mock.patch.object(bvo, "run_command", side_effect=fake_ast_fail):
                res2 = bvo.test_operator(op2, device=0, args=args2)
            self.assertEqual(res2["verify_status"], "NOT_RUN")

    def test_worker_logs_freeze_fail_status_instead_of_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            op, args = _make_temp_op_and_args(tmp_path, {"ast"})
            task_q = queue.Queue()
            task_q.put(op)
            wctx = bvo.WorkerContext(
                args=args,
                results=[],
                output_path=str(tmp_path / "out.csv"),
                total=1,
            )
            with mock.patch.object(
                bvo, "run_command", side_effect=_fake_freeze_fail_command
            ):
                with _capture_log(bvo.logger) as buf:
                    bvo.worker(0, task_q, wctx)
            out = buf.getvalue()
            self.assertIn("完成 1_Add -> FREEZE_FAIL", out)
            self.assertNotIn("完成 1_Add -> NOT_RUN", out)

    def test_stage_exceptions_attributed_to_active_stage_not_prep(self):
        def fake_stage_crash(cmd, **_kwargs):
            name = Path(cmd[1]).name
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "verify.py":
                raise RuntimeError("verify crash")
            if name == "benchmark.py":
                raise RuntimeError("bench crash")
            raise AssertionError(f"unexpected script call: {name}")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            op_v, args_v = _make_temp_op_and_args(tmp_path, {"verify"})
            op_b, args_b = _make_temp_op_and_args(tmp_path, {"benchmark"})
            op_b["op_num"] = 2
            op_b["op_name"] = "2_Bench"
            with mock.patch.object(bvo, "run_command", side_effect=fake_stage_crash):
                res_v = bvo.test_operator(op_v, device=0, args=args_v)
                res_b = bvo.test_operator(op_b, device=0, args=args_b)

            self.assertEqual(res_v["prep_status"], "PASS")
            self.assertEqual(res_v["verify_status"], "ERROR")
            self.assertIn("RuntimeError: verify crash", res_v["verify_error_summary"])
            self.assertEqual(res_b["prep_status"], "PASS")
            self.assertEqual(res_b["benchmark_status"], "FAIL")
            self.assertIn("RuntimeError: bench crash", res_b["benchmark_error"])
            report_text = _render_report([res_v, res_b])
            self.assertIn("| 精度不过 | 1 | 1 |", report_text)
            self.assertIn("| 性能不过 | 1 | 2 |", report_text)
            self.assertNotIn("前置失败", report_text)

    def test_worker_and_summary_display_benchmark_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            specs = [
                (1, "1_BenchFail", {"benchmark"}),
                (2, "2_BenchPass", {"benchmark"}),
                (3, "3_PassThenPerfFail", {"verify", "benchmark"}),
            ]
            logs = []
            for num, name, stages in specs:
                op, args = _make_temp_op_and_args(tmp_path, stages)
                op["op_num"] = num
                op["op_name"] = name
                logs.append(
                    _run_worker_once(tmp_path, op, args, _fake_bench_cases_command)
                )
            joined = "\n".join(logs)
            self.assertIn("完成 1_BenchFail -> PERF_FAIL", joined)
            self.assertIn("完成 2_BenchPass -> PERF_PASS", joined)
            self.assertIn("完成 3_PassThenPerfFail -> PASS/PERF_FAIL", joined)
            self.assertNotIn("完成 1_BenchFail -> NOT_RUN", joined)
            self.assertNotIn("完成 2_BenchPass -> NOT_RUN", joined)
            self.assertNotIn("完成 3_PassThenPerfFail -> PASS |", joined)

    def test_worker_displays_ast_only_and_stop_on_ast_fail_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            specs = [
                (1, "1_AstPass", {"ast"}, False),
                (2, "2_AstFail", {"ast"}, False),
                (3, "3_AstStop", {"ast", "benchmark"}, True),
            ]
            logs = []
            for num, name, stages, stop_flag in specs:
                op, args = _make_temp_op_and_args(tmp_path, stages, stop_flag)
                op["op_num"] = num
                op["op_name"] = name
                logs.append(
                    _run_worker_once(tmp_path, op, args, _fake_ast_cases_command)
                )
            joined = "\n".join(logs)
            self.assertIn("完成 1_AstPass -> AST_PASS", joined)
            self.assertIn("完成 2_AstFail -> AST_FAIL", joined)
            self.assertIn("完成 3_AstStop -> AST_FAIL", joined)
            self.assertNotIn("-> NOT_RUN", joined)

    def test_ast_and_prep_exceptions_attributed_to_respective_stages(self):
        def fake_ast_crash(cmd, **_kwargs):
            if Path(cmd[1]).name == "freeze_baseline.py":
                return 0, "", ""
            raise RuntimeError("ast crash")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            op_a, args_a = _make_temp_op_and_args(tmp_path, {"ast"})
            with mock.patch.object(bvo, "run_command", side_effect=fake_ast_crash):
                res_a = bvo.test_operator(op_a, device=0, args=args_a)
            self.assertEqual(res_a["prep_status"], "PASS")
            self.assertIs(res_a["ast_valid"], False)
            self.assertIn("RuntimeError: ast crash", res_a["ast_reason"])

            op_p, args_p = _make_temp_op_and_args(tmp_path, {"ast"})
            op_p["op_num"] = 2
            op_p["task_py"] = str(tmp_path / "missing_task.py")
            res_p = bvo.test_operator(op_p, device=0, args=args_p)
            self.assertEqual(res_p["prep_status"], "ERROR")
            self.assertIn("FileNotFoundError", res_p["prep_error"])

            report_text = _render_report([res_a, res_p])
            self.assertIn("| AST 不过 | 1 | 1 |", report_text)
            self.assertIn("| 前置失败 | 1 | 2 |", report_text)

    def test_append_csv_row_rejects_legacy_header_and_handles_bom(self):
        legacy_fields = [
            f for f in bvo.CSV_FIELDS if f not in ("prep_status", "prep_error")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            legacy_csv = Path(tmp) / "legacy.csv"
            with open(legacy_csv, "w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=legacy_fields).writeheader()
            new_row = _make_result(
                2,
                "2_New",
                prep_status="PASS",
                ast_valid=True,
                verify_status="PASS",
                verify_total_cases=5,
            )
            with self.assertRaises(ValueError):
                bvo.append_csv_row(new_row, str(legacy_csv))

            blank_csv = Path(tmp) / "blank.csv"
            blank_csv.write_text("\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                bvo.append_csv_row(new_row, str(blank_csv))

            bad_enc_csv = Path(tmp) / "bad_enc.csv"
            bad_enc_csv.write_bytes(b"\xff\xfe\x80\x81")
            with self.assertRaises(ValueError):
                bvo.append_csv_row(new_row, str(bad_enc_csv))

            bom_csv = Path(tmp) / "bom.csv"
            with open(bom_csv, "w", newline="", encoding="utf-8-sig") as f:
                csv.DictWriter(f, fieldnames=bvo.CSV_FIELDS).writeheader()
            bvo.append_csv_row(new_row, str(bom_csv))
            with open(bom_csv, "r", newline="", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["op_num"], "2")
            self.assertEqual(rows[0]["prep_status"], "PASS")
            self.assertEqual(rows[0]["verify_total_cases"], "5")

    def test_worker_continues_queue_when_csv_append_fails(self):
        legacy_fields = [
            f for f in bvo.CSV_FIELDS if f not in ("prep_status", "prep_error")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            legacy_csv = tmp_path / "legacy.csv"
            with open(legacy_csv, "w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=legacy_fields).writeheader()
            op1, args = _make_temp_op_and_args(tmp_path, {"verify"})
            op2 = dict(op1, op_num=2, op_name="2_Sub")
            task_q = queue.Queue()
            task_q.put(op1)
            task_q.put(op2)
            wctx = bvo.WorkerContext(args, [], str(legacy_csv), 2)
            with mock.patch.object(
                bvo, "run_command", side_effect=_fake_verify_only_command
            ):
                with _capture_log(bvo.logger) as buf:
                    bvo.worker(0, task_q, wctx)
            self.assertEqual(len(wctx.results), 2)
            self.assertIn("写入 CSV 失败", buf.getvalue())


class TestExecutionContracts(unittest.TestCase):
    def test_verify_failure_never_invokes_benchmark(self):
        calls = []

        def fake_command(cmd, **_kwargs):
            name = Path(cmd[1]).name
            calls.append(name)
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "verify.py":
                out_path = Path(cmd[cmd.index("--output") + 1])
                out_path.write_text(
                    json.dumps(
                        {"total_cases": 3, "passed_cases": 1, "failed_cases": 2}
                    ),
                    encoding="utf-8",
                )
                return 1, "", "precision mismatch"
            raise AssertionError(f"unexpected script call: {name}")

        with tempfile.TemporaryDirectory() as tmp:
            op, args = _make_temp_op_and_args(Path(tmp), {"verify", "benchmark"})
            with mock.patch.object(bvo, "run_command", side_effect=fake_command):
                result = bvo.test_operator(op, device=0, args=args)

        self.assertEqual(result["verify_status"], "FAIL")
        self.assertEqual(result["benchmark_status"], "SKIPPED_VERIFY_FAIL")
        self.assertEqual(calls, ["freeze_baseline.py", "verify.py"])

    def test_benchmark_only_relaxes_verify_gate_explicitly(self):
        benchmark_commands = {}

        def fake_command(cmd, **_kwargs):
            name = Path(cmd[1]).name
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "verify.py":
                out_path = Path(cmd[cmd.index("--output") + 1])
                out_path.write_text(
                    json.dumps({"total_cases": 2, "passed_cases": 2}),
                    encoding="utf-8",
                )
                return 0, "", ""
            if name == "benchmark.py":
                benchmark_commands.setdefault(Path(cmd[1]).parent.name, []).append(cmd)
                out_path = Path(cmd[cmd.index("--output") + 1])
                out_path.write_text(
                    json.dumps(
                        {"total_cases": 2, "passed_cases": 2, "speedup_vs_torch": 1.5}
                    ),
                    encoding="utf-8",
                )
                return 0, "", ""
            raise AssertionError(f"unexpected script call: {name}")

        with tempfile.TemporaryDirectory() as tmp:
            for label, stages in (
                ("bench_only", {"benchmark"}),
                ("full_flow", {"verify", "benchmark"}),
            ):
                scripts_dir = Path(tmp) / label
                scripts_dir.mkdir()
                benchmark_commands[label] = []
                op, args = _make_temp_op_and_args(scripts_dir, stages)
                with mock.patch.object(bvo, "run_command", side_effect=fake_command):
                    bvo.test_operator(op, device=0, args=args)

        self.assertIn("--verify_not_required", benchmark_commands["bench_only"][0])
        self.assertNotIn("--verify_not_required", benchmark_commands["full_flow"][0])

    def test_selected_device_isolated_in_all_subprocesses(self):
        environments = []

        def fake_command(cmd, **kwargs):
            name = Path(cmd[1]).name
            environments.append((name, kwargs["env"].copy()))
            if name == "freeze_baseline.py":
                return 0, "", ""
            if name == "verify.py":
                out_path = Path(cmd[cmd.index("--output") + 1])
                out_path.write_text(
                    json.dumps({"total_cases": 1, "passed_cases": 1}),
                    encoding="utf-8",
                )
                return 0, "", ""
            raise AssertionError(f"unexpected script call: {name}")

        with tempfile.TemporaryDirectory() as tmp:
            op, args = _make_temp_op_and_args(Path(tmp), {"verify"})
            with mock.patch.object(bvo, "run_command", side_effect=fake_command):
                bvo.test_operator(op, device=3, args=args)

        self.assertEqual(
            [name for name, _ in environments], ["freeze_baseline.py", "verify.py"]
        )
        for _name, env in environments:
            self.assertEqual(env["ASCEND_RT_VISIBLE_DEVICES"], "3")
            self.assertEqual(env["ASCEND_DEVICE_ID"], "3")

    def test_discovery_uses_suffix_priority_and_reports_pairing_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kernel = root / "kernel"
            bench = root / "bench"
            kernel.mkdir()
            bench.mkdir()
            (bench / "1_Add.py").write_text("# baseline", encoding="utf-8")
            (bench / "1_Add.json").write_text("{}", encoding="utf-8")
            (kernel / "1_Add_generated.py").write_text("# generated", encoding="utf-8")
            (kernel / "1_Add_triton_optimized.py").write_text(
                "# optimized", encoding="utf-8"
            )
            (kernel / "2_Missing_generated.py").write_text(
                "# missing benchmark", encoding="utf-8"
            )
            (kernel / "notes.py").write_text(
                "# not an implementation", encoding="utf-8"
            )

            ops, problems, unparsed = bvo.discover_ops(
                str(kernel), str(bench), {1, 2, 3}
            )

        self.assertEqual(len(ops), 1)
        self.assertTrue(ops[0]["impl_file"].endswith("1_Add_triton_optimized.py"))
        self.assertEqual(unparsed, ["notes.py"])
        reasons = {problem["op_num"]: problem["reason"] for problem in problems}
        self.assertIn("benchmark 缺少", reasons[2])
        self.assertIn("kernel 路径下无该编号", reasons[3])

    def test_stage_validation_and_skip_ast_compatibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "1_Add_generated.py").write_text("# kernel", encoding="utf-8")
            (root / "1_Add.py").write_text("# bench", encoding="utf-8")
            (root / "1_Add.json").write_text("{}", encoding="utf-8")
            (root / "freeze_baseline.py").write_text("# freeze", encoding="utf-8")
            (root / "verify.py").write_text("# verify", encoding="utf-8")

            def run_cli(*extra_args):
                command = [
                    sys.executable,
                    str(Path(bvo.__file__)),
                    "--kernel-path",
                    str(root / "1_Add_generated.py"),
                    "--benchmark-path",
                    str(root / "1_Add.py"),
                    "--scripts-dir",
                    str(root),
                    "--ops",
                    "1",
                    "--devices",
                    "0",
                    "--dry-run",
                    "--output",
                    str(root / "out.csv"),
                    *extra_args,
                ]
                return subprocess.run(
                    command, capture_output=True, text=True, check=False
                )

            valid = run_cli(
                "--stages",
                "ast,verify",
                "--skip-ast",
                "--non-compute-ops",
                "1_Add, 2_Mul",
            )
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertIn("执行阶段: verify", valid.stdout)
            self.assertIn("--dry-run 配对结果", valid.stdout)

            missing_benchmark = run_cli("--stages", "benchmark")
            self.assertEqual(missing_benchmark.returncode, 1)
            self.assertIn("缺少 benchmark.py", missing_benchmark.stderr)

            unknown_stage = run_cli("--stages", "unknown")
            self.assertEqual(unknown_stage.returncode, 1)
            self.assertIn("未知阶段", unknown_stage.stderr)


if __name__ == "__main__":
    unittest.main()
