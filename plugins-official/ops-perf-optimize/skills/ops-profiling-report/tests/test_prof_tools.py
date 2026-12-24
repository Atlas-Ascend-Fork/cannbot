# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Static discovery and prepare context resolution require no hardware."""

import argparse
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import device_context
import device_lease
import prof_tools
import pytest
import report_contract as contract
from report_common import receipt


def query(*argv, context=None):
    parser = argparse.ArgumentParser()
    prof_tools.add_parser(parser.add_subparsers())
    args = parser.parse_args(["tools", *argv])
    if context is not None:
        args.context = context
    return args.handler(args)


def test_catalogue_is_offline(monkeypatch, tmp_path):
    def unexpected(*a, **kw):
        pytest.fail("a lookup contacted a tool or device")

    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(shutil, "which", unexpected)
    monkeypatch.setattr(device_context, "probe", unexpected)
    monkeypatch.chdir(tmp_path)
    info = query()
    assert set(info["tools"]) == {"msprof", "msopprof", "npusim", "npu-compute"}
    assert info["prepare_default"] == ["msopprof", "msprof"]
    assert info["on_user_request"] == ["compiler-report"]
    related = info["related_skills"]
    assert related == json.loads(contract.CONFIG.read_text())["related_skills"]
    for name in ("tool-npu-compute", "tool-npu-objdump"):
        guide = f"tools/{name}/TOOL.md"
        assert guide in related[name]
        assert (contract.ROOT / guide).is_file()
    assert "related_skills" not in query("npu-compute")
    assert "related_skills" not in query("--metric", "aic_mte2_ratio")
    assert "related_skills" not in query(context={"tools": ["npu-compute"]})
    for item in info["tools"].values():
        assert (contract.ROOT / item["guide"]).is_file()
        assert (contract.ROOT / item["script"]).is_file()
    args = tmp_path / "ctx.json"
    args.write_text("{}")
    assert list(query("--context", str(args))["tools"]) == info["prepare_default"]
    assert list(query("msprof", "op")["tools"]) == ["msopprof"]
    assert query("msprof op") == query("msopprof")
    assert query(context={"tools": ["compiler-report"]})["status"] == "partial"
    assert (
        query(
            context={
                "tools": ["compiler-report"],
                "user_requested_tools": ["compiler-report"],
            }
        )["status"]
        == "ok"
    )


def test_registry_without_related_skills(monkeypatch, tmp_path):
    config = json.loads(contract.CONFIG.read_text())
    del config["related_skills"]
    path = tmp_path / "profilers.json"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(contract, "CONFIG", path)
    tools, on_request, related = contract.load_registry()
    assert tools == contract.registrations()
    assert list(on_request) == contract.catalogue_metadata(False)["on_user_request"]
    assert list(on_request.values()) == config["on_user_request"]
    assert related == {}
    monkeypatch.setattr(contract, "_RELATED_SKILLS", related)
    assert "related_skills" not in query()


@pytest.mark.parametrize("mode", ["replace", "inherit"])
def test_preview_matches_prepare(mode, monkeypatch, tmp_path):
    shared = {
        "tools": ["msprof", "msopprof", "npu-compute"],
        "application_device": 0,
        "warmup": 1,
        "options": ["--task-time=l0", "--ascendcl=off"],
        "per_tool": {
            "msopprof": {"launch_count": 11, "warmup": 0, "launch_cout": 50},
            "msprof": {"options": []},
            "npu-compute": {"sections": ["Occupancy"]},
        },
    }
    if mode == "inherit":
        shared["per_tool_mode"] = mode
    result = query(context=shared)
    op = result["tools"]["msopprof"]
    assert op["effective"]["launch_count"] == 11 and op["effective"]["warmup"] == 0
    assert op["source"]["warmup"] == "per_tool"
    assert "launch_cout" in op["unconsumed"]
    assert result["tools"]["msprof"]["effective"]["options"] == []
    actual = {}

    def adapter(name):
        def prepare(data):
            actual[name] = data
            return {}

        return SimpleNamespace(prepare=prepare)

    monkeypatch.setattr(contract, "report_adapter", adapter)
    contract.prepare(shared)
    if mode == "replace":
        assert op["would_inherit"] == {"application_device": 0}
        assert "application_device" not in actual["msopprof"]
    else:
        assert (
            actual["msopprof"]["application_device"]
            == op["effective"]["application_device"]
            == 0
        )
        assert op["source"]["application_device"] == "shared"
    assert actual["msprof"]["options"] == []
    assert "options" not in actual["msopprof"]
    assert actual["npu-compute"] == {"sections": ["Occupancy"]}


def test_preview_redacts_private_input_and_avoids_command_injection(
    tmp_path, monkeypatch
):
    secret = tmp_path / "secret"
    secret.write_text("#!/bin/sh\nexit 0\n")
    secret.chmod(0o755)
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("context supplied command")
    )
    monkeypatch.setattr(
        shutil,
        "which",
        lambda n: str(tmp_path / "msopprof") if n == "msopprof" else str(n),
    )
    preview = query(
        "--probe",
        context={
            "tools": ["msopprof"],
            "tool": str(secret),
            "extra_options": ["--environment=secret"],
            "runner": [str(secret)],
            "password": "secret",
            "identity": {"token": "secret"},
            "launch_count": 5001,
        },
    )
    assert "secret" not in json.dumps(preview)
    assert preview["status"] == "partial"
    assert preview["tools"]["msopprof"]["notes"]
    assert "runner" in preview["unused_shared"]


@pytest.mark.parametrize(
    "bad",
    [{"per_tool": []}, {"per_tool": {"msprof": False}}, {"per_tool_mode": "merge"}],
)
def test_bad_config_explains_which_field(bad):
    with pytest.raises(ValueError, match="per_tool"):
        query(context=bad)
    with pytest.raises(ValueError, match="per_tool"):
        contract.prepare(bad)


def test_preview_standard_and_preset():
    info = query(
        context={
            "performance_standard": {"measurement": "kernel_timing", "warmup": 0},
            "set": "detailed",
        }
    )
    assert info["prepare_selected"] == ["msopprof"]
    op = info["tools"]["msopprof"]
    assert (
        op["effective"]["warmup"] == 0
        and op["source"]["warmup"] == "performance_standard"
    )
    assert "aic_metrics" not in op["effective"]
    assert op["prepare_defaults"]["aic_metrics"] == "BasicInfo"


def test_probe_is_per_tool_and_per_subcommand(monkeypatch, tmp_path):
    monkeypatch.setattr(
        shutil,
        "which",
        lambda n: str(tmp_path / n) if Path(n).name != "msprof" else None,
    )
    monkeypatch.setattr(device_context, "probe", lambda *a, **kw: pytest.fail("device"))
    monkeypatch.delenv("CANNSIM_COLLECT", raising=False)
    monkeypatch.delenv("BIPROF_OPTS", raising=False)

    def execute(cmd, **kwargs):
        args = (Path(cmd[0]).name, *cmd[1:])
        if args == ("npusim", "report", "--help"):
            raise subprocess.TimeoutExpired(cmd, 1)
        answers = {
            ("msopprof", "--help"): "--warm-up [default: 5]. --version --list-sets",
            ("msopprof", "--version"): "msopprof 27.0\n",
            (
                "msopprof",
                "--list-sets",
            ): "Set: detailed\n  Expanded metrics: Default, PipeTimeline\n",
            ("npu-compute", "--help"): "--list-sets --list-sections",
            ("npu-compute", "--list-sections"): "PmSampling\nSourceCounter\n",
            ("npu-compute", "--list-sets"): "full:\n  PmSampling\n  SourceCounter\n",
            (
                "npusim",
                "record",
                "--help",
            ): "--feature-list\n features (default: scalar-\n ipc,bubble).",
        }
        answer = answers.get(args)
        assert answer is not None, f"unexpected probe: {args}"
        return subprocess.CompletedProcess(cmd, 0, answer, "")

    monkeypatch.setattr(subprocess, "run", execute)
    info = query("--probe")
    assert info["status"] == "partial" and info["device"] == "not_probed"
    tools = info["tools"]
    assert tools["msprof"]["native"]["status"] == "unavailable"
    assert tools["msopprof"]["native"]["sets"]["detailed"] == [
        "Default",
        "PipeTimeline",
    ]
    assert tools["msopprof"]["native"]["version"] == "27.0"
    assert tools["msopprof"]["native"]["default_warmup"] == 5
    assert tools["msopprof"]["prepare_defaults"]["warmup"] == 3
    assert "PmSampling" in tools["npu-compute"]["native"]["sets"]["full"]
    assert "PmSampling" not in tools["npu-compute"]["diagnostic_sections"]
    assert tools["npusim"]["native"]["record"]["default_features"] == [
        "scalar-ipc",
        "bubble",
    ]
    assert tools["npusim"]["native"]["status"] == "partial"


def test_lease_rechecks_executable_path(tmp_path):
    for version in ("one", "two"):
        (tmp_path / version).write_text(version)
    link = tmp_path / "tool"
    mod = SimpleNamespace(
        __name__="fake",
        find_tool=lambda _: link.resolve(),
        capabilities=lambda p: {"tool": receipt(p)},
    )
    with device_lease.probe_session():
        for version in ("one", "two"):
            link.symlink_to(tmp_path / version)
            assert contract.capabilities(mod, None)["tool"]["path"] == str(
                tmp_path / version
            )
            link.unlink()


def test_unsupported_specialist_is_distinct_from_native_capture():
    info = query(context={"tools": ["npu-compute"], "sections": ["PipeUtilization"]})
    assert info["status"] == "partial"
    diagnostic = info["tools"]["npu-compute"]
    assert "available diagnostic sections" in diagnostic["prepare_error"]
    assert "native --section" in diagnostic["capture"]


def test_invalid_option_is_not_echoed():
    for value in ("--environment=secret", ["secret", {"token": "secret"}]):
        info = query(context={"tools": ["msprof"], "options": value})
        assert "secret" not in json.dumps(info)


@pytest.mark.parametrize("mode", ["replace", "inherit"])
@pytest.mark.parametrize(
    "request_body, expected",
    [
        (
            {
                "purpose": "simulation",
                "target_soc": "Ascend950PR_9579",
                "tools": ["msprof"],
            },
            "npusim",
        ),
        (
            {
                "purpose": "simulation",
                "target_soc": "Ascend950PR_9579",
                "tools": ["npu-compute"],
            },
            "npusim",
        ),
        (
            {"purpose": "simulation", "target_soc": "Ascend910B2", "tools": ["npusim"]},
            "msopprof",
        ),
        (
            {
                "tools": ["msprof", "msopprof"],
                "per_tool": {
                    "msopprof": {
                        "purpose": "simulation",
                        "target_soc": "Ascend950PR_9579",
                    }
                },
            },
            "npusim",
        ),
    ],
)
def test_wrong_simulation_route_never_probes(mode, request_body, expected, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid simulation reached an adapter or probe")

    for target, key in [
        (contract, "report_adapter"),
        (device_context, "probe"),
        (subprocess, "run"),
        (shutil, "which"),
    ]:
        monkeypatch.setattr(target, key, unexpected)
    ctx = dict(request_body, per_tool_mode=mode, application_device=0)
    with pytest.raises(ValueError, match=expected) as prepared:
        contract.prepare(ctx)
    for args in [(), ("--probe",)]:
        with pytest.raises(ValueError) as preview:
            query(*args, context=ctx)
        assert str(preview.value) == str(prepared.value)


def test_preview_alias_cannot_override_simulation_provider(monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: pytest.fail("unexpected probe")
    )
    ctx = {
        "purpose": "simulation",
        "target_soc": "Ascend950PR_9579",
        "per_tool_mode": "inherit",
    }
    assert list(query(context=ctx)["tools"]) == ["npusim"]
    assert contract.prepare(ctx)["provider"] == "npusim"
    with pytest.raises(ValueError, match="npusim"):
        query("msprof", "op", "--probe", context=ctx)
