#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Architecture, Host binding and installed AOT checks."""

import subprocess
import sys
from pathlib import Path

import dsl_check_env as dsl
import pytest
from dsl_check_entry import check_entry
from dsl_release import aot_identity, check_aot, check_example_result, verify_aot

ENTRY = """
@aot.export("Trial")
def publish(): pass
class Trial:
    @cbd.host
    def run(self,x,y,out): pass
    @cbd.host
    def half(self,x,y,out): pass
@opkit.aclnn("Trial")
def trial(x,y):
    blocks = get_platform_info().vector_core_num
    if x.dtype == torch.float16:
        Trial().half(x,y,out)
    else:
        Trial().run(x.flatten(),y,out)
    return out
"""


@pytest.mark.parametrize(
    "old,new",
    [
        ("x.flatten(),y", "y,x"),
        ("x.flatten()", "x.clone()"),
        ("x.flatten()", "x.flatten(1)"),
        ("x.flatten()", "x.flatten(start_dim=0)"),
        ("x.flatten()", "x.transpose(0, 1).contiguous()"),
        ("x.flatten()", "x.clone().flatten()"),
        ("half(x,y", "half(y,x"),
        ("Trial().run", "Trial(x).run"),
        ("Trial().half", "Trial().unknown"),
        ("class Trial:", "class Trial:\n    def __init__(self): pass"),
        ("@aot.export", "import torch_npu\n@aot.export"),
        ("@opkit.aclnn", "@opkit.aclnn('Trial')\n@opkit.aclnn"),
        ("Trial().", "providers[x.dtype]()."),
        (
            "Trial().run(x.flatten(),y,out)",
            "obj = Trial()\n        obj.run(x.clone(),y,out)",
        ),
        (
            "Trial().run(x.flatten(),y,out)",
            "fn = Trial().run\n        fn(y,x,out)",
        ),
        ("Trial().run(x.flatten(),y,out)", "providers[x.dtype]().run(y,x,out)"),
    ],
)
def test_entry(put, old, new):
    contract = put("ACLNN-CONTRACT.md", "host-params: x, y, out")
    source = put("trial.py", ENTRY)
    check_entry(source, "Trial", contract)
    source.write_text(ENTRY.replace(old, new))
    with pytest.raises(ValueError):
        check_entry(source, "Trial", contract)


def test_entry_allows_host_method_sharing_tensor_method_name(put):
    contract = put("ACLNN-CONTRACT.md", "host-params: x, y, out")
    source = put(
        "trial.py",
        ENTRY.replace("def run(", "def flatten(").replace(
            "Trial().run(", "Trial().flatten("
        ),
    )
    check_entry(source, "Trial", contract)


def test_launch_uses_runtime_capacity(put):
    source = put("trial.py", ENTRY.replace("vector_core_num", "cube_core_num"))
    contract = put("contract", "host-params: x,y,out")
    plan = put("aclnn/trial/plan.json", dict(op_name="Trial", platform_query=None))
    args = source, "Trial", contract, plan
    with pytest.raises(ValueError, match="DSL-E06"):
        check_entry(*args)
    put(plan, dict(op_name="Trial", platform_query="device"))
    meta = put("kernel/ascend950/Trial/kernel.json", dict(coreType="MIX"))
    check_entry(*args)
    put(meta, dict(coreType="VectorCore"))
    with pytest.raises(ValueError, match="vector_core_num"):
        check_entry(*args)


@pytest.mark.parametrize(
    "soc,arch,target",
    [
        ("Ascend950PR", 3510, "dav-3510"),
        ("Ascend950DT", 3510, "dav-3510"),
        ("FutureDevice", 3511, "next-target"),
    ],
)
def test_platform(put, tmp_path, monkeypatch, soc, arch, target):
    monkeypatch.chdir(tmp_path)
    hw = dict(soc=soc, arch=arch)
    put("env.json", dict(hw, target=target))
    put("spec.yaml", {"op": {"platform_constraints": {"supported_chips": [soc]}}})
    put("hw.json", hw)
    args = "dsl_check_env platform hw.json --env env.json --spec spec.yaml".split()
    monkeypatch.setattr(sys, "argv", args)
    dsl.main()
    with pytest.raises(ValueError, match="environment"):
        dsl.check_platform(hw, dict(hw, target="dav-3510" if arch > 3510 else "other"))
    with pytest.raises(ValueError, match="environment"):
        dsl.check_platform(
            hw,
            dict(
                hw,
                target=target,
                soc_version="ascend950" if arch > 3510 else "ascend910b",
            ),
        )
    dsl.check_platform(
        hw,
        dict(
            hw,
            target=target,
            soc_version="ascend950" if arch == 3510 else "ascend960",
        ),
    )
    with pytest.raises(ValueError, match="supported_chips"):
        dsl.check_platform(
            hw, spec={"op": {"platform_constraints": {"supported_chips": []}}}
        )


@pytest.mark.parametrize(
    "reported,env_soc,declared",
    [
        ("Ascend950PR_9579", "Ascend950PR_9579", "Ascend950PR"),
        ("Ascend 950PR_9579 V100", "Ascend950PR", "Ascend950DT"),
        ("Ascend950DT", "ascend950", "Ascend950PR"),
        ("Ascend950PR_957b", "950DT", "Ascend950DT"),
        ("ASCEND950", "Ascend 950 DT", "Ascend950PR"),
    ],
)
def test_platform_950_family(reported, env_soc, declared):
    hw = dict(soc=reported, arch=3510)
    env = dict(soc=env_soc, arch=3510, target="dav-3510")
    spec = {"op": {"platform_constraints": {"supported_chips": [declared]}}}
    dsl.check_platform(hw, env, spec)
    assert hw["soc"] == reported and env["soc"] == env_soc


@pytest.mark.parametrize(
    "other", ["Ascend910B", "Ascend9500", "Ascend950PR_unknown", "NotAscend950DT", None]
)
def test_platform_rejects_unrelated_models(other):
    hw = dict(soc="Ascend950PR_9579", arch=3510)
    with pytest.raises(ValueError, match="environment"):
        dsl.check_platform(hw, dict(soc=other, arch=3510, target="dav-3510"))
    with pytest.raises(ValueError, match="supported_chips"):
        dsl.check_platform(
            hw, spec={"op": {"platform_constraints": {"supported_chips": [other]}}}
        )


def test_platform_family_cannot_override_architecture():
    with pytest.raises(ValueError, match="architecture"):
        dsl.check_platform(dict(soc="Ascend950DT", arch=3511))
    with pytest.raises(ValueError, match="architecture"):
        dsl.check_platform(dict(soc="Ascend910B", arch=3510))
    with pytest.raises(ValueError, match="environment"):
        dsl.check_platform(
            dict(soc="FutureDevice", arch=3511),
            dict(soc="FutureDevice_1", arch=3511, target="next-target"),
        )


@pytest.mark.parametrize("arch", [2201, 3509, None])
def test_unsupported_platform(arch):
    with pytest.raises(ValueError):
        dsl.check_platform(dict(soc="Ascend950PR", arch=arch))


@pytest.mark.parametrize(
    "missing",
    ["aclnnTrial failed: 100000", "aclnnTrial failed: 561000", "loader failed"],
)
def test_isolated_aot(tmp_path, put, package, vendor, monkeypatch, missing, capsys):
    put("op/build/examples/test_aclnn_trial")
    kernel = Path("op_impl/ai_core/tbe/kernel")
    calls = []

    def listing(cmd, **kw):
        if Path(cmd[0]).name == "readelf":
            return "NEEDED libnnopbase.so"
        return kw["env"]["LD_LIBRARY_PATH"].split(":")[0] + "/libcust_opapi.so"

    def example(cmd, env, **kw):
        copy = Path(env["ASCEND_CUSTOM_OPP_PATH"])
        assert copy != vendor and (vendor / kernel / "trial.o").exists()
        assert (copy / kernel / "trial.json").exists()
        present = (copy / kernel / "trial.o").exists()
        calls.append(present)
        return subprocess.CompletedProcess(
            cmd, 0 if present else 255, "RESULT: PASS" if present else missing
        )

    monkeypatch.setattr(subprocess, "check_output", listing)
    monkeypatch.setattr(subprocess, "run", example)
    if missing == "loader failed":
        with pytest.raises(ValueError, match="explicit ACLNN"):
            check_aot(tmp_path / "op", vendor, "Trial")
    else:
        check_aot(tmp_path / "op", vendor, "Trial")
        proof = put("proof", capsys.readouterr().out + "aot PASS\n")
        identity = aot_identity(tmp_path / "op", vendor, "Trial")
        verify_aot(proof, identity)
        assert set(identity) == {
            "operator",
            "package_sha256",
            "host_sha256",
            "kernel_sha256",
            "example_sha256",
        }
        for field in identity:
            with pytest.raises(ValueError, match="AOT identity"):
                verify_aot(proof, {**identity, field: "different"})
    assert calls == [True, False, True]


@pytest.mark.parametrize(
    "phase,code,log",
    [
        ("present", 0, "RESULT: FAIL\nRESULT: PASS"),
        ("restored", 0, "aclnnTrial failed: 100000\nRESULT: PASS"),
        ("missing", 0, "aclnnTrial failed: 100000"),
        ("missing", 1, "aclnnTrial failed: 100000\nRESULT: PASS"),
        ("missing", 1, "aclnnTrialGetWorkspaceSize failed: 100000"),
        ("missing", 1, "aclnnTrial failed: 161002"),
    ],
)
def test_reject_contradictory_aot_results(phase, code, log):
    with pytest.raises(ValueError):
        check_example_result("Trial", phase, subprocess.CompletedProcess([], code, log))


def test_template_preflight(tmp_path, put, monkeypatch, run_cli):
    monkeypatch.setattr(sys, "argv", ["dsl_check_env", "template", str(tmp_path)])
    assert run_cli("dsl_check_env.py", "template", str(tmp_path)).returncode == 2
    put("references/add_dsl_example/op_dsl/add_dsl.py", "example")
    for name in (
        "publish_opkit.py",
        "stage_vendor.py",
        "CMakeLists.txt",
        "build.sh",
        "package/pack_run.sh",
        "tests/st/run.sh",
        "tests/ttk/run.sh",
        "examples/run.sh",
    ):
        put("references/common/" + name, "sample")
    put("scripts/init_dsl_op.py", 'print("--template --name --output")')
    dsl.main()
