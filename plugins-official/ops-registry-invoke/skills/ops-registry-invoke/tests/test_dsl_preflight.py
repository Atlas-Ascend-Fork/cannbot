#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Exercise generation, installation and the documented TTK commands offline."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import dsl_check_generated as gen
import dsl_postcheck as post
import dsl_preflight as gate
import dsl_release as release
import pytest

RULE = dict(
    mixed="mix_tolerance", cross_check="cross_check", level="L1", limits={"rtol": 0.001}
)
SETTINGS = {"a": [RULE], "b": [RULE]}
SUITES = {"l0": "cases.csv", "l1": "blackbox_l1.csv", "l2": "blackbox_l2_neg.csv"}
PROOF = """present process exit 0
missing process exit 255 aclnnTrial failed: 100000
restored process exit 0
observed ACLNN status 100000
AOT_IDENTITY {}
aot PASS
"""


@pytest.fixture
def frozen(tmp_path, put, monkeypatch):
    folder = tmp_path / "blackbox"
    put("spec/spec.yaml", "op: Trial\ninputs: [{data_distribution: normal}]")
    put("env/dsl-env.json", dict(device_id=0, python=sys.executable))
    put("golden.py", "oracle")
    put(folder / "golden.py", "oracle")
    fields = (
        "testcase_name,api_name,attributes,tensor_view_shapes,output_tensor_indexes"
    )
    for key, name, axis in [("l0", "a", 0), ("l1", "b", 1), ("l2_neg", "c", 4)]:
        row = f"""{name},aclnnTrial,{{'axis':{axis}}},"((3,2),(3,2))",1"""
        put(folder / f"blackbox_{key}.csv", fields + "\n" + row)
    put(
        folder / "negative-factors.csv",
        "testcase_name,invalid_factor,control_id\nc,attributes.axis,a",
    )
    put(
        folder / "resource-estimates.csv",
        "testcase_name,host_peak_bytes\na,96\nb,192\nc,32\n",
    )

    def reader(options, *, validate_case):
        assert validate_case is gen.validate_generated_case and not hasattr(
            options, "vendor"
        )
        return SETTINGS

    monkeypatch.setattr(gen, "check_precision", reader)
    return folder


def test_before_build(frozen, tmp_path):
    assert gen.validate(tmp_path, "Trial", False)["negative_pairs"] == 1
    gen.validate(tmp_path, "Trial", True)
    assert not (tmp_path / "op").exists()
    (tmp_path / "spec/spec.yaml").write_text("changed")
    with pytest.raises(ValueError, match="stale generation"):
        gen.validate(tmp_path, "Trial", True)


@pytest.mark.parametrize("file", ["memory.max", "memory/memory.limit_in_bytes"])
def test_intermediate_larger_than_container(frozen, tmp_path, put, monkeypatch, file):
    limit = 32 * 1024**3
    put(file, str(limit))
    monkeypatch.setattr(
        gen.os, "sysconf", {"SC_PHYS_PAGES": 2**26, "SC_PAGE_SIZE": 4096}.__getitem__
    )
    assert gen.memory_limit(tmp_path) == limit
    monkeypatch.setattr(gen, "memory_limit", lambda: limit)
    # The inputs each fit easily, but a dense promoted intermediate does not.
    peak = 8 * 4 * 60141 * 120282
    put(
        frozen / "resource-estimates.csv",
        f"testcase_name,host_peak_bytes\na,96\nb,{peak}\nc,32",
    )
    with pytest.raises(ValueError, match="b: estimated host peak"):
        gen.validate(tmp_path, "Trial", False)
    assert not (frozen / "generation.json").exists()


def test_frozen_budget(frozen, tmp_path, put):
    gen.validate(tmp_path, "Trial", False)
    path = frozen / "resource-estimates.csv"
    put(path, path.read_text().replace("192", "193"))
    with pytest.raises(ValueError, match="stale generation"):
        gen.validate(tmp_path, "Trial", True)


@pytest.mark.parametrize(
    "file,old,new",
    [
        ("blackbox_l1.csv", "aclnnTrial", "wrong"),
        ("resource-estimates.csv", "b,192", "b,0"),
        ("resource-estimates.csv", "c,32", "d,32"),
        ("negative-factors.csv", "axis,a", "axis,z"),
        ("blackbox_l2_neg.csv", "'axis':4", "'axis':0"),
        ("golden.py", "oracle", "changed"),
    ],
)
def test_invalid_generation(tmp_path, frozen, file, old, new):
    path = frozen / file
    path.write_text(path.read_text().replace(old, new))
    with pytest.raises(ValueError):
        gen.validate(tmp_path, "Trial", False)
    assert not (frozen / "generation.json").exists()


def test_publish_before_integration(tmp_path, package, vendor, put, monkeypatch):
    put("env/dsl-env.json", dict(soc_version="ascend950"))
    put(
        vendor / "op_api/include/aclnnop/aclnn_trial.h",
        "aclnnTrialGetWorkspaceSize() aclnnTrial()",
    )
    put(vendor / "version.info", "device_abi_version=1")
    symbols = "01 T aclnnTrialGetWorkspaceSize\n02 T aclnnTrial"
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: symbols)
    assert release.published_vendor(tmp_path, vendor, "Trial")["kernel"]
    (vendor / "op_impl/ai_core/tbe/kernel/trial.o").unlink()
    with pytest.raises(ValueError, match="binPath"):
        release.published_vendor(tmp_path, vendor, "Trial")


def _write_null_probe(folder, wrap, vendor, package, put):
    lib = vendor / "op_api/lib/libcust_opapi.so"
    log = put(
        folder / "probe.log",
        "NULL bad q status=161001 workspace=0 executor=null\nCONTROL ok status=0 executor=nonnull\n",
    )
    probe = put(folder / "probe", "test-binary")
    files = [
        wrap,
        lib,
        package,
        log,
        probe,
        put("input.csv", "case"),
        put("input.rejections.csv", "guard"),
        put(folder / "loaded.log", f"calling init: {lib}"),
        put(folder / "exit.code", "0"),
        put(folder / "probe.cpp", "aclnnTrialGetWorkspaceSize()"),
    ]

    def seal():
        proof = "".join(f"{gate.digest(path)}  {path}\n" for path in files)
        put(folder / "proof.sha256", proof)

    return log, probe, seal


def _check_null_expectations(expected, verify):
    for field, value in [
        ("invalid_factor", "tensor_view_shapes[1]"),
        ("control_id", "other"),
        ("expected_reason", "!y"),
    ]:
        old = expected[field]
        expected[field] = value
        with pytest.raises(ValueError):
            verify()
        expected[field] = old


def test_reject_silent_null_without_matching_installed_probe(
    tmp_path, vendor, package, put
):
    wrap = put(
        "trial.cpp",
        """aclnnStatus aclnnTrialGetWorkspaceSize(
    const aclTensor* q, double scale, const aclTensor* y, uint64_t *size, aclOpExecutor** executor) {
    if(!q || !y) { return ACLNN_ERR_PARAM_NULLPTR; }
    return 0;
}
""",
    )
    folder = tmp_path / "native-null/bad"
    case = {"tensor_view_shapes": "(None, (2, 3))"}
    expected = dict(
        control_id="ok",
        invalid_factor="tensor_view_shapes[0]",
        expected_reason="!q || !y",
    )
    log, probe, seal = _write_null_probe(folder, wrap, vendor, package, put)

    def verify():
        return post.verify_null_probe(
            tmp_path, vendor, package, wrap, "Trial", "bad", case, case, expected
        )

    with pytest.raises(FileNotFoundError):
        verify()
    seal()
    assert verify()[0] == "!q || !y"
    _check_null_expectations(expected, verify)
    put(probe, "different")
    with pytest.raises(ValueError, match="changed"):
        verify()
    put(log, log.read_text().replace("161001", "161002"))
    seal()
    with pytest.raises(ValueError, match="native null"):
        verify()


@pytest.fixture
def staged(tmp_path, frozen, package, vendor, put, monkeypatch):
    gen.validate(tmp_path, "Trial", False)
    put("ttk.conf.yaml", "remote: {}")
    tests = tmp_path / "op/tests/ttk"
    shutil.copytree(frozen, tests)
    (tests / "blackbox_l0.csv").rename(tests / SUITES["l0"])
    put(
        tests / "blackbox_l2_neg.rejections.csv",
        "testcase_name,invalid_factor,control_id,expected_reason\nc,attributes.axis,a,invalid axis",
    )

    def resolve(cmd, stdout, **kw):
        assert Path(cmd[1]).name == "dsl_check_precision.py"
        put(cmd[cmd.index("--settings") + 1], SETTINGS)
        stdout.write("precision PASS\n")
        return subprocess.CompletedProcess(cmd, 0)

    put("op/build/examples/test_aclnn_trial", "example")
    identity = release.aot_identity(tmp_path / "op", vendor, "Trial")
    put(tests / "aot-proof.RECORD.md", PROOF.format(json.dumps(identity)))
    args = (tmp_path, vendor, "Trial")
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", resolve)
        gate.preflight(*args, False)
    gate.preflight(*args, True)
    return args


@pytest.mark.parametrize(
    "file",
    [
        "spec/spec.yaml",
        "op/build/output/test.run",
        "op/tests/ttk/cases.csv",
        "op/tests/ttk/precision.log",
        "op/build/examples/test_aclnn_trial",
        "op/tests/ttk/aot-proof.RECORD.md",
    ],
)
def test_stale_inputs(staged, put, file):
    put(file, "changed")
    with pytest.raises(ValueError):
        gate.preflight(*staged, True)


def test_retry_invalidates_pass(staged, monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1)
    )
    with pytest.raises(ValueError, match="precision resolution failed"):
        gate.preflight(*staged, False)
    assert not (staged[0] / "op/tests/ttk/preflight.json").exists()


TTK = r"""
import csv, os, sys
from pathlib import Path
source = Path(sys.argv[sys.argv.index("-i") + 1])
target = Path(sys.argv[sys.argv.index("-o") + 1])
vendor = Path(os.environ["ASCEND_CUSTOM_OPP_PATH"])
Path(os.environ["LD_DEBUG_OUTPUT"] + ".fixture").write_text(
    f"calling init: {vendor}/op_api/lib/libcust_opapi.so\n")
assert int(sys.argv[sys.argv.index("--seed")+1])>0
assert sys.argv[sys.argv.index("--input-dist")+1]=="normal"
mode=sys.argv[sys.argv.index("--compare")+1]
selected=sys.argv[sys.argv.index("-t")+1].split(",") if "-t" in sys.argv else None
assert (mode=="cross_check")==bool(selected and "--config" in sys.argv)
failed=False
with source.open() as f, target.open("w") as stream:
    w = csv.writer(stream)
    w.writerow(["testcase_name","api_name","precision_status","precision","precision_metrics","deterministic_status"])
    for row in csv.DictReader(f):
        name=row["testcase_name"]
        if selected and name not in selected: continue
        negative=name=="c"
        if os.getenv("CANNBOT_NEGATIVE_TRACE_DIR"):
            from types import SimpleNamespace
            from ttk.core_modules.aclnn import worker
            worker.execute_on_device(SimpleNamespace(testcase_name=name, api_name="aclnnTrial"),0)
        mismatch=name=="b" and (mode=="mixed" or os.getenv("FAIL_SECOND_PASS")=="1")
        failed |= negative or mismatch
        standard="mix_tolerance" if mode=="mixed" else "cross_check"
        detail="ACLNN_EXECUTE_FAILED: errno[161002] Trial host validation failed: invalid axis" if negative else "100%"
        w.writerow([name,"aclnnTrial","FAIL" if negative or mismatch else "PASS",detail,
                    {0:{"standard":standard,"pass":not mismatch,"matched_ratio":0.999 if mismatch else 1,"rtol":0.001,"level":"L1",
                        "max_abs_error":None if mismatch else 0,"max_abs_error_limit":0.01,
                        "reason":"NaN/Inf mismatch" if mismatch else ""}}, "PASS"])
        print(f"executed {name}")
        if "--dl=1" in sys.argv and "--run=10" in sys.argv:
            print(f"[{name}] MD5 consistent across 10 runs: 4f2763c16bc342b0d2af129184582ede")
sys.exit(int(failed))
"""


def test_observed_rejection_matches_raw_and_guard(tmp_path, put):
    row = dict(testcase_name="bad", api_name="aclnnTrial", precision_status="FAIL")
    put(
        "result.ttk.csv",
        "testcase_name,api_name,precision_status\nbad,aclnnTrial,FAIL\n",
    )
    call = dict(api="aclnnTrialGetWorkspaceSize", return_code=161002)

    def verify(calls, native=(), **changes):
        result = dict(row, observed_api_calls=json.dumps(calls), **changes)
        post.verify_observed_calls(tmp_path, {"bad": result}, native)

    verify([call])
    verify([dict(call, return_code=161001)], {"bad"})
    for calls in (
        [],
        [dict(call, return_code=161001)],
        [dict(call, return_code=0)],
        [call, dict(call, api="aclnnTrial")],
    ):
        with pytest.raises(ValueError, match="GetWorkspaceSize"):
            verify(calls)
    with pytest.raises(ValueError, match="raw TTK"):
        verify([call], precision_status="PASS")


def _install_test_ttk(put):
    put("ops-test-kit/ttk/__init__.py")
    put("ops-test-kit/ttk/__main__.py", TTK)
    # Exercise the shared negative runner when present on the target branch.
    put("ops-test-kit/ttk/_env.py", "def setup_env(): pass")
    put("ops-test-kit/ttk/cli.py", "def main():\n    import ttk.__main__\n")
    put(
        "ops-test-kit/ttk/core_modules/aclnn/runtime.py",
        "class AclInterface:\n    @staticmethod\n    def parse_error(code, *args): return code\n",
    )
    put(
        "ops-test-kit/ttk/core_modules/aclnn/worker.py",
        "from .runtime import AclInterface\n"
        "def execute_on_device(context, dev_id):\n"
        "    AclInterface.parse_error(161002, context.api_name + 'GetWorkspaceSize', '')\n",
    )


def _check_failed_runs(root, e2e, vendor, env, run, put):
    put(e2e / "smoke.path", "stale")
    with pytest.raises(subprocess.CalledProcessError):
        run("smoke", root / "missing")
    assert not (e2e / "smoke.path").exists()
    env["FAIL_SECOND_PASS"] = "1"
    with pytest.raises(subprocess.CalledProcessError):
        run("l1", vendor)
    assert not (e2e / "l1.path").exists()
    failed = next(e2e.glob("l1-*/cross/gate.log"))
    assert "fail=1" in failed.read_text()
    assert (
        "b output 0: cross_check failed (NaN/Inf mismatch)"
        in (failed.parents[1] / "gate.log").read_text()
    )
    del env["FAIL_SECOND_PASS"]


def _check_cross_evidence(root, operator, vendor, path, put):
    args = path.parent / "cross/argv"
    original_args = args.read_bytes()
    manifest = path.parent / "evidence.sha256"
    saved = manifest.read_text()
    for flag in ("--seed", "--device-whitelist", "--input-dist"):
        words = original_args.split(b"\0")
        words[words.index(flag.encode()) + 1] = b"wrong"
        args.write_bytes(b"\0".join(words))
        put(
            manifest,
            saved.replace(hashlib.sha256(original_args).hexdigest(), gate.digest(args)),
        )
        with pytest.raises(ValueError, match="execution settings"):
            post.postcheck(root, operator, vendor)
    args.write_bytes(original_args)
    put(manifest, saved)
    cross = path.parent / "cross/result.csv"
    accepted = cross.read_text()
    for old, new, reason in [
        ("b,aclnnTrial", "a,aclnnTrial", "failed IDs"),
        ("PASS", "FAIL", "contradicts"),
        ("L1", "L2", "level"),
    ]:
        put(cross, accepted.replace(old, new))
        with pytest.raises(ValueError, match=reason):
            post.postcheck(root, operator, vendor)
    put(cross, accepted)


def _check_docs_probes(root, operator, original, tests, put, run):
    docs = root / "docs-consistency"
    put(docs / "settings.json", {"a": [RULE]})
    (docs / "results").mkdir()
    (docs / "cases").mkdir()
    shutil.copy(
        tests / "blackbox_l2_neg.rejections.csv", docs / "cases/negative.rejections.csv"
    )
    for phase, key in (("positive", "l0"), ("negative", "l2")):
        source = docs / "cases" / (phase + ".csv")
        shutil.copy(tests / SUITES[key], source)
        run(phase, original)
    with pytest.raises(FileNotFoundError, match="docs-determinism.path"):
        post.postcheck(root, operator, original, True)
    run("docs-determinism", original)
    assert post.postcheck(root, operator, original, True)["cases"] == {
        "positive": 1,
        "negative": 1,
        "docs-determinism": 1,
    }
    put(
        post.attempt(docs / "results", root, "docs-determinism") / "determinism.json",
        {},
    )
    with pytest.raises(ValueError, match="stale repeat report"):
        post.postcheck(root, operator, original, True)


def test_public_ttk_and_postcheck(staged, put, package):
    root, original, operator = staged
    vendor = root / "op/build/e2e-install/vendors/trial"
    shutil.copytree(original, vendor)
    tests = root / "op/tests/ttk"
    e2e = root / "op/tests/e2e"
    e2e.mkdir()
    shutil.copy(tests / SUITES["l0"], e2e / "smoke.csv")
    _install_test_ttk(put)
    shell = Path(post.__file__).with_name("dsl_run_phase.sh")
    env = dict(
        os.environ,
        WORK_DIR=root,
        PY=sys.executable,
        COMMON=post.SHARED,
        DSL_SCRIPTS=Path(post.__file__).parent,
        ST_CHECK=post.ST_CHECK,
        DEVICE="0",
        OPTYPE=operator,
        RUN_FILE=package,
    )

    def run(phase, target):
        subprocess.run([str(shell), phase], check=True, env=dict(env, VENDOR=target))

    _check_failed_runs(root, e2e, vendor, env, run, put)
    for suite in ("smoke", *SUITES, "determinism"):
        run(suite, vendor)
    result = post.postcheck(root, operator, vendor)
    assert result["cross_check"]["l1"] == ["b"] and not result["cross_check"]["l0"]
    assert result["origin"] == "loader-and-isolated-aot"
    assert result["cases"] == dict(smoke=1, l0=1, l1=1, l2=1, determinism=1)

    path = post.attempt(e2e, root, "l1") / "result.csv"
    _check_cross_evidence(root, operator, vendor, path, put)
    _check_docs_probes(root, operator, original, tests, put, run)

    # A recomputed checksum must not hide a changed comparator.
    hashes = path.parent / "evidence.sha256"
    before = gate.digest(path)
    put(path, path.read_text().replace("mix_tolerance", "mixed"))
    with pytest.raises(ValueError):
        post.postcheck(root, operator, vendor)
    put(hashes, hashes.read_text().replace(before, gate.digest(path)))
    with pytest.raises(ValueError, match="expected mix_tolerance"):
        post.postcheck(root, operator, vendor)
