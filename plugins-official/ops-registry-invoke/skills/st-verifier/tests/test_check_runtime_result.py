#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Unit tests for st-verifier/scripts/check_runtime_result.py."""

import csv
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_runtime_result.py"
SPEC = importlib.util.spec_from_file_location("check_runtime_result", SCRIPT_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


OOM_FIELDS = [
    "testcase_name",
    "cst_oob_result",
    "dyn_oob_result",
    "cst_precision",
    "dyn_precision",
    "precision_status",
    "memory_oob_status",
]


def _write_csv(path: Path, fieldnames: list, rows: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


class TestCheckRuntimeResult(unittest.TestCase):
    def test_oom_accepts_percentage_scientific_optional_and_multi_output_precision(self):
        passing_cases = [
            ("PASS", "PASS", "PASS"),
            ("FAIL", "PASS", "FAIL"),
            ("100%", "100%", "PASS"),
            ("100.0%", "99.95%", "PASS"),
            ("0%", "-12.5%", "FAIL"),
            ("9.5367431640625e-05%", "1E-6%", "FAIL"),
            ("PASS,9.5367431640625e-05%", "100%,FAIL", "FAIL"),
            ("100%,SUPPRESSED", "PASS,SUPPRESSED", "PASS"),
            ("SUPPRESSED,100%", "100%,100%", "PASS"),
        ]
        for cst_prec, dyn_prec, overall in passing_cases:
            row = self._oom_row(cst_prec=cst_prec, dyn_prec=dyn_prec, prec_status=overall)
            checks = MOD.oom_checks(row)
            self.assertEqual(MOD.verdict(checks), "PASS", f"{cst_prec} / {dyn_prec}")

    def test_oom_rejects_unexecuted_precision_and_malformed_tokens(self):
        gap_precisions = [
            ("", "PASS"),
            ("UNKNOWN", "PASS"),
            ("SKIP", "SKIP"),
            ("CST_OFF", "PASS"),
            ("DYN_OFF", "PASS"),
            ("BIN_OFF", "PASS"),
            ("INVALID_TILING", "FAIL"),
            ("CST_COMPILE_FAILURE", "FAIL"),
            ("EXEC_FAILURE", "FAIL"),
            ("GOLDEN_FAILURE", "FAIL"),
            ("SUPPRESSED", "SKIP"),
            ("SUPPRESSED,SUPPRESSED", "PASS"),
            ("100%,SUPPRESSED", "SKIP"),
            ("100%,SKIP", "FAIL"),
            ("100%,NO_OUTPUT", "FAIL"),
            ("100%,", "PASS"),
            (",PASS", "PASS"),
            ("NaN%", "FAIL"),
            ("Inf%", "FAIL"),
            ("1e%", "FAIL"),
            ("100%abc", "FAIL"),
        ]
        for bad_prec, overall in gap_precisions:
            row = self._oom_row(cst_prec=bad_prec, dyn_prec="100%", prec_status=overall)
            checks = MOD.oom_checks(row)
            self.assertEqual(MOD.verdict(checks), "GAP", f"{bad_prec} / {overall}")
            self.assertEqual(checks["cst"]["status"], "GAP", f"{bad_prec} / {overall}")

    def test_oom_preserves_oob_failures_and_aggregate_fail(self):
        oob_fail = self._oom_row(cst_oob="OK,FAIL", cst_prec="100%", dyn_prec="100%")
        self.assertEqual(MOD.verdict(MOD.oom_checks(oob_fail)), "FAIL")

        agg_fail = self._oom_row(cst_prec="100%", dyn_prec="100%", agg="FAIL")
        checks = MOD.oom_checks(agg_fail)
        self.assertEqual(MOD.verdict(checks), "FAIL")
        self.assertEqual(checks["aggregate"]["status"], "FAIL")

        unknown_oob = self._oom_row(cst_oob="UNKNOWN", cst_prec="100%", dyn_prec="100%")
        self.assertEqual(MOD.verdict(MOD.oom_checks(unknown_oob)), "GAP")

    def test_cli_oom_binary_equal_percent_and_attempt_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases_csv = _write_csv(
                root / "cases.csv",
                ["testcase_name"],
                [{"testcase_name": "case00001"}],
            )
            res_ok = _write_csv(
                root / "result_ok.csv",
                OOM_FIELDS,
                [self._oom_row(name="case00001", cst_prec="100%", dyn_prec="100%")],
            )
            log_ok = root / "ttk.log"
            log_ok.write_text("case00001 ran\n", encoding="utf-8")

            proc = self._run_cli(cases_csv, "case00001", [(res_ok, log_ok)])
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["status"], "PASS")
            self.assertEqual(payload["counts"], {"PASS": 1, "FAIL": 0, "GAP": 0})

            res_later_fail = _write_csv(
                root / "result_fail.csv",
                OOM_FIELDS,
                [self._oom_row(name="case00001", dyn_oob="FAIL", cst_prec="100%", dyn_prec="100%")],
            )
            proc_override = self._run_cli(cases_csv, "case00001", [(res_ok, log_ok), (res_later_fail, log_ok)])
            self.assertEqual(proc_override.returncode, 1)
            self.assertEqual(json.loads(proc_override.stdout)["status"], "FAIL")

    def test_determinism_checks_unchanged(self):
        row = {"deterministic_status": "PASS"}
        log_ok = "[case00001] MD5 consistent across 10 runs: abcdef\n"
        self.assertEqual(MOD.verdict(MOD.determinism_checks(row, "case00001", log_ok)), "PASS")
        log_short = "[case00001] MD5 consistent across 5 runs: abcdef\n"
        self.assertEqual(MOD.verdict(MOD.determinism_checks(row, "case00001", log_short)), "GAP")
        log_bad = "[case00001] MD5 mismatch across 10 runs: abcdef\n"
        self.assertEqual(MOD.verdict(MOD.determinism_checks(row, "case00001", log_bad)), "FAIL")

    def _oom_row(self, **overrides):
        row = {
            "testcase_name": overrides.get("name", "case00001"),
            "cst_oob_result": overrides.get("cst_oob", "OK,OK"),
            "dyn_oob_result": overrides.get("dyn_oob", "OK,OK"),
            "cst_precision": overrides.get("cst_prec", "PASS"),
            "dyn_precision": overrides.get("dyn_prec", "PASS"),
            "precision_status": overrides.get("prec_status", "PASS"),
            "memory_oob_status": overrides.get("agg", "PASS"),
        }
        return row

    def _run_cli(self, cases_csv: Path, case_name: str, attempts: list):
        cmd = [
            sys.executable,
            str(SCRIPT_PATH),
            "oom",
            "--cases",
            str(cases_csv),
            "--case-names",
            case_name,
        ]
        for res, log in attempts:
            cmd.extend(["--attempt", str(res), str(log)])
        return subprocess.run(cmd, capture_output=True, text=True, check=False)


if __name__ == "__main__":
    unittest.main()
