# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

import importlib
from itertools import product
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

path = Path(__file__).resolve().parents[1] / "workflows/evaluate_performance.py"


def _load_module():
    """把 workflows/evaluate_performance.py 当顶层模块导入（workflows/ 不是包）。"""
    workflows_dir = path.parent
    if str(workflows_dir) not in sys.path:
        sys.path.insert(0, str(workflows_dir))
    return importlib.import_module("evaluate_performance")


module = _load_module()


def report(values):
    return {
        "total_cases": len(values),
        "passed_cases": len(values),
        "failed_cases": 0,
        "per_shape_results": [
            {
                "case_idx": i + 1,
                "status": "pass",
                "speedup_vs_torch": v,
                "framework": {"avg_latency_ms": v},
                "implementation": {"avg_latency_ms": 1.0},
            }
            for i, v in enumerate(values)
        ],
    }


class PolicyTests(unittest.TestCase):
    def test_each_case_cannot_hide_regression(self):
        data = report([0.5, 2.0])
        self.assertTrue(module.evaluate(data, 1.0, "geometric_mean")["target_reached"])
        result = module.evaluate(data, 1.0, "each_required_case")
        self.assertFalse(result["target_reached"])
        self.assertEqual(result["decision_metric"], 0.5)

    def test_both_cases_reach(self):
        self.assertTrue(
            module.evaluate(report([1.0, 1.1]), 1.0, "each_required_case")[
                "target_reached"
            ]
        )

    def test_exact_target_is_reached_for_both_policies(self):
        for policy in ("geometric_mean", "each_required_case"):
            with self.subTest(policy=policy):
                result = module.evaluate(report([2.0, 2.0]), 2.0, policy)
                self.assertTrue(result["target_reached"])
                self.assertEqual(result["decision_metric"], 2.0)
                self.assertEqual(result["per_case_target_reached"], [True, True])

    def test_next_float_beyond_target_is_not_reached(self):
        target = math.nextafter(1.0, math.inf)
        for policy in ("geometric_mean", "each_required_case"):
            with self.subTest(policy=policy):
                result = module.evaluate(report([1.0]), target, policy)
                self.assertFalse(result["target_reached"])
                self.assertEqual(result["per_case_target_reached"], [False])

    def test_geometric_mean_is_default_decision_metric(self):
        data = report([0.5, 2.0])
        default = module.evaluate(data, 1.0)
        explicit = module.evaluate(data, 1.0, "geometric_mean")
        self.assertEqual(default, explicit)
        self.assertEqual(default["geometric_mean_speedup"], 1.0)
        self.assertEqual(default["minimum_case_speedup"], 0.5)
        self.assertEqual(default["decision_metric"], 1.0)
        self.assertEqual(default["per_case_target_reached"], [False, True])

    def test_rounded_display_cannot_pass_parity(self):
        data = report([1.0])
        data["per_shape_results"][0]["framework"]["avg_latency_ms"] = 0.999999
        self.assertFalse(
            module.evaluate(data, 1.0, "each_required_case")["target_reached"]
        )

    def test_invalid_required_case_cannot_be_dropped(self):
        for value in [None, float("nan"), float("inf"), 0, -1, True]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                module.evaluate(report([1.0, value]), 1.0, "each_required_case")

    def test_missing_or_failed_case(self):
        data = report([2.0, 2.0])
        data["total_cases"] = 3
        with self.assertRaises(ValueError):
            module.evaluate(data, 1.0)
        data = report([2.0, 2.0])
        data["per_shape_results"][1]["status"] = "fail"
        with self.assertRaises(ValueError):
            module.evaluate(data, 1.0)

    def test_fused_contract_conflict_overrides_passing_timings(self):
        data = report([2.0, 2.0])
        data["contract_conflict"] = False
        self.assertTrue(module.evaluate(data, 1.0)["target_reached"])
        data["contract_conflict"] = True
        with self.assertRaisesRegex(ValueError, "contract conflict"):
            module.evaluate(data, 1.0)

    def test_unique_case_ids(self):
        data = report([2.0, 2.0])
        data["per_shape_results"][1]["case_idx"] = 1
        with self.assertRaises(ValueError):
            module.evaluate(data, 1.0)

    def test_case_ids_must_be_present_but_need_not_be_ordered(self):
        data = report([0.5, 2.0])
        data["per_shape_results"][0]["case_idx"] = 2
        data["per_shape_results"][1]["case_idx"] = 1
        result = module.evaluate(data, 1.0)
        self.assertEqual(result["required_cases"], 2)
        self.assertEqual(result["per_case_target_reached"], [False, True])

        data["per_shape_results"][1].pop("case_idx")
        with self.assertRaisesRegex(ValueError, "expected each required case_idx once"):
            module.evaluate(data, 1.0)

    def test_summary_counts_must_match_performance_rows(self):
        mutations = (
            ("total_cases", 1, "all required cases"),
            ("total_cases", "2", "all required cases"),
            ("passed_cases", 1, "failed required cases"),
            ("failed_cases", 1, "failed required cases"),
        )
        for field, value, message in mutations:
            with self.subTest(field=field, value=value):
                data = report([2.0, 2.0])
                data[field] = value
                with self.assertRaisesRegex(ValueError, message):
                    module.evaluate(data, 1.0)

    def test_target_validation(self):
        for target in [0, -1, math.inf, math.nan]:
            with self.assertRaises(ValueError):
                module.evaluate(report([2.0]), target)

    def test_case_ids_follow_benchmark_numbering(self):
        data = report([2.0, 2.0])
        data["per_shape_results"].reverse()
        self.assertTrue(module.evaluate(data, 1.0)["target_reached"])
        for invalid in (0, 3, True, 1.0, "1"):
            data["per_shape_results"][1]["case_idx"] = invalid
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                module.evaluate(data, 1.0)

    def test_cli_rejects_self_consistent_truncated_report(self):
        with tempfile.TemporaryDirectory() as d:
            perf = Path(d) / "perf.json"
            verified = Path(d) / "verify_result.json"
            verified.write_text(json.dumps(dict(total_cases=2, passed_cases=2, failures=[])))
            cmd = [sys.executable, str(path), "--perf-result", str(perf),
                   "--verify-result", str(verified), "--target-speedup", "1"]
            for values, expected in (([2.0, 2.0], 0), ([2.0], 2)):
                perf.write_text(json.dumps(report(values)))
                result = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stderr)
                if expected:
                    self.assertIn("expected 2 verified cases", result.stderr)

    def test_summary_counts_are_integers(self):
        for field, value in (("passed_cases", True), ("passed_cases", 1.0),
                             ("failed_cases", False), ("failed_cases", 0.0)):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                module.evaluate({**report([2.0]), field: value}, 1.0)

    def test_invalid_measured_latency(self):
        kinds = ("framework", "implementation")
        invalid_values = [None, True, "1", 0, -1, math.inf, math.nan]
        for kind, value in product(kinds, invalid_values):
            with self.subTest(kind=kind, value=value):
                data = report([2.0])
                data["per_shape_results"][0][kind]["avg_latency_ms"] = value
                with self.assertRaisesRegex(ValueError, "invalid measured latency"):
                    module.evaluate(data, 1.0)

    def test_failed_summary_and_empty_report(self):
        data = report([2.0])
        data["failed_cases"] = 1
        with self.assertRaisesRegex(ValueError, "failed required cases"):
            module.evaluate(data, 1.0)
        with self.assertRaisesRegex(ValueError, "all required cases"):
            module.evaluate(report([]), 1.0)

    def test_unknown_policy_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown target_policy"):
            module.evaluate(report([2.0]), 1.0, "unknown")

    def test_cli_requires_verification(self):
        perf = self._task_dir() / "perf_result.json"
        perf.write_text(json.dumps(report([2.0])), encoding="utf-8")
        cmd = [sys.executable, str(path), "--perf-result", str(perf), "--target-speedup", "1"]
        for args in ([], ["--verify-result", ""]):
            with self.subTest(args=args):
                result = subprocess.run(cmd + args, capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                if not args:
                    self.assertIn("--verify-result", result.stderr)

    def test_reports_belong_to_one_task_across_rounds(self):
        root = self._task_dir()
        vf = root / "A/output/iter_0/verify/verify_result.json"
        vf.parent.mkdir(parents=True)
        vf.write_text(json.dumps(dict(total_cases=2, passed_cases=2, failures=[],
                                     launch_contract_sha256="a" * 64, implementation_sha256="1" * 64)))
        for name in ("A", "B"):
            out = root / name / "output"
            out.mkdir(parents=True, exist_ok=True)
            (out / ".baseline_anchor.json").write_text(json.dumps({"launch_contract_sha256": name.lower() * 64}))
        for name, digest, rc in [("A", "a", 0), ("A", "b", 2), ("A", None, 2),
                                 ("B", "a", 2), ("B", "b", 2)]:
            with self.subTest(task=name, digest=digest):
                perf = root / name / "output/opt_iter_2/optimized_perf_result.json"
                perf.parent.mkdir(parents=True, exist_ok=True)
                candidate = perf.parent / "verify/verify_result_optimized.json"
                candidate.parent.mkdir(exist_ok=True)
                candidate.write_text(json.dumps(dict(total_cases=2, passed_cases=2, failures=[],
                                                     launch_contract_sha256="a" * 64, implementation_sha256="2" * 64)))
                data = dict(report([1.1, 2.0]), implementation_sha256="2" * 64)
                if digest:
                    data["launch_contract_sha256"] = digest * 64
                perf.write_text(json.dumps(data))
                cmd = [sys.executable, str(path), "--perf-result", str(perf),
                       "--verify-result", str(vf), "--target-speedup", "1"]
                result = subprocess.run(cmd, capture_output=True, text=True)
                self.assertEqual(result.returncode, rc, result.stderr)
                if rc:
                    self.assertEqual(result.stdout, "")

    def test_current_round_binds_entry_and_helpers_without_changing_full_coverage(self):
        root = self._task_dir()
        vf = root / "iter_0/verify/verify_result.json"
        vf.parent.mkdir(parents=True)
        perf = root / "opt_iter_2/optimized_perf_result.json"
        candidate = perf.parent / "verify/verify_result_optimized.json"
        candidate.parent.mkdir(parents=True)
        base = dict(total_cases=2, passed_cases=2, failures=[], launch_contract_sha256="a" * 64,
                    implementation_sha256="1" * 64)
        vf.write_text(json.dumps(base))
        sources = {"entry.py": "2" * 64, "helper.py": "3" * 64}
        current = dict(base, implementation_sha256="2" * 64, local_source_sha256=sources)
        data = dict(report([1.1, 2.0]), launch_contract_sha256="a" * 64,
                    implementation_sha256="2" * 64, local_source_sha256=sources)
        perf.write_text(json.dumps(data))
        cmd = [sys.executable, str(path), "--verify-result", str(vf), "--target-speedup", "1", "--perf-result"]
        for changes, rc in [
            (None, 2), ({}, 0), ({"launch_contract_sha256": "b" * 64}, 2),
            ({"total_cases": 1, "passed_cases": 1}, 2), ({"passed_cases": 1, "failures": [{}]}, 2),
            ({"implementation_sha256": "4" * 64, "local_source_sha256": dict(sources, **{"entry.py": "4" * 64})}, 2),
            ({"local_source_sha256": dict(sources, **{"helper.py": "5" * 64})}, 2),
            ({"local_source_sha256": {}}, 2),
        ]:
            with self.subTest(changes=changes):
                if changes is not None:
                    candidate.write_text(json.dumps(dict(current, **changes)))
                result = subprocess.run(cmd + [str(perf)], capture_output=True)
                self.assertEqual(result.returncode, rc, result.stderr)
                if rc:
                    self.assertEqual(result.stdout, b"")
        # A copied Phase 3 report must match the baseline, not the optimized implementation.
        copied = perf.parent / "baseline_perf_result.json"
        copied.write_bytes(perf.read_bytes())
        self.assertEqual(subprocess.run(cmd + [str(copied)], capture_output=True).returncode, 2)
        copied.write_text(json.dumps(dict(data, implementation_sha256="1" * 64,
                                          local_source_sha256={"base.py": "1" * 64})))
        self.assertEqual(subprocess.run(cmd + [str(copied)], capture_output=True).returncode, 0)

    def test_inputs_must_match_the_freeze_even_when_both_reports_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "output"
            out.mkdir()
            anchor = out / ".baseline_anchor.json"
            anchor.write_text(json.dumps(dict(op_name="tiny", input_sha256="a" * 64)))
            vf, pf = out / "verify_result.json", out / "perf_result.json"
            cmd = [sys.executable, str(path), "--verify-result", str(vf),
                   "--perf-result", str(pf), "--target-speedup", "1"]
            for verified, measured, rc in [("a", "a", 0), ("a", "b", 2), ("b", "b", 2), (None, None, 2)]:
                verify = dict(total_cases=2, passed_cases=2, failures=[], op_name="tiny")
                perf = report([1.1, 2.0])
                if verified:
                    verify["input_sha256"] = verified * 64
                    perf["input_sha256"] = measured * 64
                vf.write_text(json.dumps(verify))
                pf.write_text(json.dumps(perf))
                result = subprocess.run(cmd, capture_output=True)
                self.assertEqual(result.returncode, rc, result.stderr)
            anchor.write_text(json.dumps(dict(op_name="tiny")))
            (out.parent / "tiny.json").write_text("16\n32\n")
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)

    def test_legacy_reports_use_the_same_frozen_directory(self):
        with tempfile.TemporaryDirectory() as task:
            root = Path(task)
            vf = root / "A/output/iter_0/verify/verify_result.json"
            vf.parent.mkdir(parents=True)
            vf.write_text(json.dumps(dict(op_name="tiny", total_cases=2, passed_cases=2, failures=[])))
            for name, rc in (("A", 0), ("B", 2)):
                out = root / name / "output"
                perf = out / "iter_0/perf_result.json"
                perf.parent.mkdir(parents=True, exist_ok=True)
                (out / ".baseline_anchor.json").write_text(json.dumps({"op_name": "tiny"}))
                perf.write_text(json.dumps(report([1.1, 2.0])))
                result = subprocess.run([sys.executable, str(path), "--perf-result", str(perf),
                                         "--verify-result", str(vf), "--target-speedup", "1"], capture_output=True)
                self.assertEqual(result.returncode, rc, result.stderr)

    def test_cli_json_output_and_validation_error(self):
        with tempfile.TemporaryDirectory() as task_dir:
            perf_path = Path(task_dir) / "perf_result.json"
            perf_path.write_text(json.dumps(report([0.5, 2.0])), encoding="utf-8")
            verified = Path(task_dir) / "verify_result.json"
            verified.write_text(json.dumps(dict(total_cases=2, passed_cases=2, failures=[])), encoding="utf-8")
            command = [
                sys.executable,
                str(path),
                "--perf-result",
                str(perf_path),
                "--verify-result",
                str(verified),
                "--target-speedup",
                "1",
                "--target-policy",
                "each_required_case",
            ]
            result = subprocess.run(
                command, text=True, capture_output=True, check=False
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            self.assertTrue(result.stdout.endswith("\n"))
            self.assertFalse(json.loads(result.stdout)["target_reached"])
            perf_path.write_text("{}", encoding="utf-8")
            result = subprocess.run(
                command, text=True, capture_output=True, check=False
            )
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertIn("all required cases", result.stderr)

    def _task_dir(self):
        task = tempfile.TemporaryDirectory()
        self.addCleanup(task.cleanup)
        return Path(task.name)


if __name__ == "__main__":
    unittest.main()
