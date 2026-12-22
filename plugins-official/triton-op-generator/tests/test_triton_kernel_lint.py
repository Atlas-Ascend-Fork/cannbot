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

"""Triton kernel 静态预检的规则与命令行测试。"""

import io
import json
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import indent
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "utils" / "triton_kernel_lint.py"
lint = runpy.run_path(str(SCRIPT))
lint_source = lint["lint_source"]


def kernel(body):
    return "@triton.jit\ndef k(p, BLOCK: tl.constexpr=128):\n" + indent(body, "    ")


class TestKernelLint(unittest.TestCase):
    def test_rules(self):
        mask = "unmasked_memory_access"
        precision = "low_precision_reduction_or_exp"
        loop = "loop_invariant_load"
        vector = "i = tl.arange(0, BLOCK)\n"
        cases = [
            (mask, "tl.load(p + tl.arange(0, BLOCK))"),
            (mask, vector + "tl.store(p+i, x)"),
            (mask, vector + "tl.load(p+i, mask=None)"),
            (mask, vector + "tl.store(p+i, x, None)"),
            (mask, vector + "while tl.max(tl.load(p+i), 0): p += 128"),
            (mask, vector + "for t in range(tl.load(p+i)): pass"),
            (mask, "i = tl.program_id(0)\ni += tl.arange(0, 128)\ntl.load(p+i)"),
            (mask, "if v: i=tl.arange(0,128)\nelse: i=tl.program_id(0)\ntl.load(p+i)"),
            (loop, "for i in range(n): tl.load(p, mask=m)"),
            (loop, "for i in range(n): tl.store(q, tl.load(p))"),
            ("debug_barrier_in_loop", "while n: tl.debug_barrier()"),
            ("non_power_of_two_block_size", "BLOCK_SIZE: tl.constexpr = 8"),
            (precision, "tl.dot(a, b)"),
            (precision, "y = x.to(tl.bfloat16)\ntl.sum(y)"),
            (precision, "tl.exp(x=x.to(tl.float16))"),
        ]
        for op in ("sum", "max", "min", "exp", "log", "math.exp"):
            cases.append((precision, f"tl.{op}(x.to(tl.float16))"))
        self._assert_rules(cases)

    def test_no_warnings(self):
        vector = "i = tl.arange(0, BLOCK)\n"
        cases = [
            (None, "tl.load(p + 1)\ntl.debug_barrier()"),
            (None, vector + "tl.load(p+i, mask=i<n)\ntl.store(p+i, x, i<n)"),
            (None, vector + "i = 2\ntl.load(p+i)"),
            (None, vector + "tl.load(tl.make_block_ptr(p, offsets=(i,)))"),
            (None, "j = tl.min(tl.arange(0, 65536), 0)\ntl.load(p+j).to(tl.float32)"),
            (None, "for i in range(n): tl.load(p+i)"),
            (None, "for i in range(n): tl.load(p, mask=i<n)"),
            (None, "for t in range(n): tl.store(p, tl.load(p)+1)"),
            (None, "for t in range(n): tl.load(p, volatile=True)"),
            (None, vector + "for t in range(n): tl.load(p+i, i<n, other=t)"),
            (None, "while n:\n    tl.load(p)\n    p += stride"),
            (None, "for i in range(n):\n    m = i < n\n    tl.load(p, mask=m)"),
            (None, "x = y.to(tl.float16)\ntl.exp(x.to(tl.float32))"),
            (None, "tl.sum(x.to(tl.float16), axis=0, dtype=tl.float32)"),
            (None, "tl.dot(a, b, out_dtype=tl.float32)"),
            (None, "tl.dot(a, b, None, None, None, None, tl.float32)"),
            (None, "acc = tl.zeros((16, 16), tl.float32)\nacc += tl.dot(a, b)"),
            (None, "acc = tl.full((16, 16), 0, dtype=tl.float32)\ntl.dot(a, b, acc)"),
            (None, "c=tl.zeros((16,16),tl.float32)\nc=tl.dot(a,b,c)\nc=tl.dot(a,b,c)"),
            (None, "def host(): tl.dot(a, b)"),
        ]
        self._assert_rules(cases)

    def test_kernel_scope_and_aliases(self):
        source = """import triton as tr, triton.language as T
def host(BLOCK=7):
    T.load(p + T.arange(0, BLOCK))
    k[grid](p, 8, X_BLOCK=48)
@tr.jit
def k(p, BLOCK=17, *, X_BLOCK: T.constexpr=16):
    T.load(p + T.arange(0, 128))
host(BLOCK=3)
k(p, 32, X_BLOCK=dynamic)
"""
        actual = [(i["line"], i["rule"], i["function"]) for i in lint_source(source)]
        expected = [(n, "non_power_of_two_block_size", "k") for n in (4, 4, 6)]
        self.assertEqual(actual, expected + [(7, "unmasked_memory_access", "k")])

    def test_tile_budget(self):
        source = "@jit\ndef k(p, BLOCK=128): tl.zeros((BLOCK, 128), tl.float32)"
        (issue,) = lint_source(source + "\nk[grid](p, BLOCK=512)\nk[grid](p, 64)")
        self.assertEqual(issue["rule"], "ub_tile_pressure")
        self.assertIn("262144", issue["message"])
        smaller = source.replace("=128", "=512") + "\nk[grid](p, 128)"
        self.assertEqual(lint_source(smaller), [])

        source = kernel("""a = tl.zeros((BLOCK, 128), tl.float32)
b = tl.full((BLOCK, 512), 0, dtype=tl.bfloat16)
i = tl.arange(0, BLOCK)
c = tl.load(p+i, mask=m).to(tl.float16)
d = tl.zeros((unknown, 1024), tl.float32)""")
        (issue,) = lint_source(source)
        self.assertEqual(issue["rule"], "ub_tile_pressure")
        for part in ("196864", "196608", "tl.zeros", "tl.full", "tl.load"):
            self.assertIn(part, issue["message"])
        self.assertEqual(lint_source(source, ub_bytes=196864), [])

        grid = (
            "i=tl.arange(0,BLOCK)\nx=tl.load(p+i[:,None]+i[None,:], m)\nx.to(tl.fp32)"
        )
        (tile,) = lint_source(kernel(grid), ub_bytes=65535)
        self.assertIn("65536", tile["message"])

    def test_cli(self):
        def run(path, *args):
            cmd = [sys.executable, SCRIPT, path, *args]
            return subprocess.run(cmd, capture_output=True, text=True)

        with tempfile.TemporaryDirectory() as tmp:
            skip = Path(tmp) / "__pycache__" / "skip.py"
            skip.parent.mkdir()
            skip.write_bytes(b"(")
            path = Path(tmp) / "op.py"
            path.write_text(kernel("tl.zeros((16,), tl.float32)"), encoding="utf-8")
            result = run(tmp, "--json", "--ub-bytes", "63")
            self.assertEqual(result.returncode, 0, result.stderr)
            (report,) = json.loads(result.stdout)
            self.assertEqual(report["file"], str(path))
            (issue,) = report["diagnostics"]
            self.assertEqual(issue["rule"], "ub_tile_pressure")
            self.assertEqual(run(path, "--strict").returncode, 0)
            self.assertEqual(run(path, "--strict", "--ub-bytes", "63").returncode, 1)
            for data, rule in [(b"def broken(", "syntax_error"), (b"\xff", "io_error")]:
                (Path(tmp) / "z.py").write_bytes(data)
                mixed = run(tmp, "--json", "--ub-bytes", "63")
                self.assertEqual(mixed.returncode, 1)
                good, error = json.loads(mixed.stdout)
                self.assertEqual(good, report)
                (issue,) = error["diagnostics"]
                self.assertEqual(issue["rule"], rule)
                self.assertEqual((issue["severity"], issue["line"]), ("error", 1))

    @patch("os.scandir", side_effect=PermissionError("denied"))
    @patch.object(sys, "argv", [str(SCRIPT), str(SCRIPT.parent), "--strict", "--json"])
    @patch("sys.stdout", new_callable=io.StringIO)
    def test_scan_error(self, stdout, _scandir):
        self.assertEqual(lint["main"](), 1)
        (report,) = json.loads(stdout.getvalue())
        self.assertIn("denied", report["diagnostics"][0]["message"])

    def _assert_rules(self, cases):
        for expected_rule, body in cases:
            with self.subTest(body=body):
                issues = lint_source(kernel(body))
                expected = [expected_rule] if expected_rule else []
                self.assertEqual([i["rule"] for i in issues], expected)
                for issue in issues:
                    self.assertEqual(issue["severity"], "warning")
                    self.assertEqual(issue["function"], "k")
                    self.assertEqual(issue["line"], 3 + body.count("\n"))
                    self.assertTrue(issue["message"])
