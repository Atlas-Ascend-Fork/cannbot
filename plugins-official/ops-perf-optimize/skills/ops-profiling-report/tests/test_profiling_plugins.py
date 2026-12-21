# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Plugin selection and consolidation never need inactive tool instructions."""

import errno
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

import profile_report
import report_contract
from report_common import check_receipt, receipt, write_report_files


COMPILER_REQUEST = {"user_requested_tools": ["compiler-report"]}


def configure_guided_tools(tmp_path, monkeypatch):
    entries = {}
    for name in ("first", "second"):
        guide = tmp_path / (name + ".md")
        guide.write_text("private guidance should only be read by the Agent")
        entries[name] = {"id": name, "guide": str(guide)}
    monkeypatch.setattr(report_contract, "_TOOLS", entries)
    monkeypatch.setattr(report_contract, "_BACKENDS", {})


def test_one_or_multiple_guided_tools_need_no_measurement_adapter(
    tmp_path, monkeypatch
):
    configure_guided_tools(tmp_path, monkeypatch)
    original = Path.read_text

    def read(path, *args, **kwargs):
        assert path.suffix != ".md", "preparation must not load unused instruction text"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    one = report_contract.prepare({"tools": ["first"]})
    assert one["provider"] == "first" and one["execution_mode"] == "skill"
    several = report_contract.prepare({"tools": ["first", "second"]})
    assert [b["provider"] for b in several["bindings"]] == ["first", "second"]


def test_default_registry_has_only_active_children(monkeypatch):
    assert set(report_contract.registrations()) == {
        "msopprof",
        "msprof",
        "npu-compute",
        "npusim",
    }
    assert set(report_contract._BACKENDS) == {"msopprof", "msprof"}
    monkeypatch.setattr(
        "shutil.which",
        lambda name: pytest.fail("inactive providers must not probe tools"),
    )
    with pytest.raises(ValueError, match="inactive"):
        report_contract.backend({"provider": "npu-compute"})


def test_default_preparation_skips_optional_diagnostics(monkeypatch):
    prepared = []

    def adapter(name):
        prepared.append(name)
        return SimpleNamespace(prepare=lambda context: {})

    monkeypatch.setattr(report_contract, "report_adapter", adapter)
    result = report_contract.prepare()
    assert prepared == ["msopprof", "msprof"]
    assert [binding["provider"] for binding in result["bindings"]] == prepared


@pytest.mark.parametrize(
    "plan", [{"provider": "npu-compute"}, {"protocol": {"profiler": "npu-compute"}}]
)
def test_diagnostic_provider_rejected_by_formal_plan_validation(plan):
    with pytest.raises(ValueError, match="diagnostic reports only"):
        report_contract.validate_measurement(plan)


def check_static_only_binding(monkeypatch, paths):
    monkeypatch.setattr(
        report_contract, "backend", lambda *args: pytest.fail("unexpected meter")
    )
    static = report_contract.prepare(
        {
            **COMPILER_REQUEST,
            "tools": ["compiler-report"],
            "identity": {"build": "candidate"},
            "per_tool": {"compiler-report": paths},
        }
    )
    assert static["execution_mode"] == "skill"
    context = static["report_context"]
    assert (
        context["identity"] == {"build": "candidate"}
        and context["compiler_reports"] == paths["compiler_reports"]
    )
    assert "user_requested_tools" not in context


def test_compiler_binding_requires_a_current_task_request(monkeypatch):
    for name in ("msprof", "msopprof"):
        monkeypatch.setattr(
            report_contract.backend({"provider": name}),
            "prepare",
            lambda context: {"report_context": {}},
        )

    paths = {"compiler_reports": ["/build/vec.jsonl"]}
    default = report_contract.prepare()
    assert [binding["provider"] for binding in default["bindings"]] == [
        "msopprof",
        "msprof",
    ]
    for stale in (
        paths,
        {"per_tool": {"compiler-report": paths}},
        {"per_tool": {"compiler-report": COMPILER_REQUEST}},
    ):
        assert report_contract.prepare(stale) == default
    with pytest.raises(ValueError, match="not configured: compiler-report"):
        report_contract.prepare({"tools": ["compiler-report"], **paths})

    bindings = report_contract.prepare(COMPILER_REQUEST)["bindings"]
    assert [b["provider"] for b in bindings] == [
        "msopprof",
        "msprof",
        "compiler-report",
    ]
    selected = {**COMPILER_REQUEST, "tools": ["msopprof"], "function": "f", **paths}
    meter, diagnostic = report_contract.prepare(selected)["bindings"]
    assert (
        meter["provider"] == "msopprof" and diagnostic["provider"] == "compiler-report"
    )
    assert diagnostic["report_context"]["function"] == "f"
    assert diagnostic["report_context"]["compiler_reports"] == paths["compiler_reports"]
    assert selected["tools"] == ["msopprof"]

    check_static_only_binding(monkeypatch, paths)


@pytest.mark.parametrize("selection", ["compiler-report", {"compiler-report": True}])
def test_malformed_tool_selection_cannot_enable_diagnostics(selection):
    with pytest.raises(ValueError, match="user_requested_tools"):
        report_contract.prepare({"user_requested_tools": selection})


def assert_incomplete_diagnostic_keeps_timing(
    tmp_path, diagnosis, meter, child, combined
):
    diagnosis.update(status="incomplete", limitations=["runtime mapping unknown"])
    child.write_text(json.dumps(diagnosis))
    incomplete = profile_report.consolidate(
        [meter, child], tmp_path / "partial", context=COMPILER_REQUEST
    )
    assert incomplete["measurements"] == combined["measurements"]
    assert "runtime mapping unknown" in incomplete["limitations"]


def test_consolidation_preserves_timing_and_diagnostic_evidence(tmp_path, monkeypatch):
    raw = tmp_path / "build.log"
    raw.write_text("target: 4 static spill loads\n")
    diagnosis = {
        "provider": "compiler-report",
        "status": "diagnostic_valid",
        "evidence": [receipt(raw)],
        "identity": {"build": "candidate"},
        "coverage": {"function": "target"},
        "schema_version": 3,
        "citations": {
            "log": {
                "kind": "text",
                "path": str(raw),
                "line": 1,
                "text": "4 static spill loads",
            }
        },
        "observations": [{"statement": "4 static spill loads", "citations": ["log"]}],
        "recommendations": [
            {
                "case_ids": ["c1"],
                "route": "compiled_only",
                "location": "target",
                "action": "check path",
                "verify": "trace",
                "citations": ["log"],
            }
        ],
    }
    child = tmp_path / "diagnosis.json"
    child.write_text(json.dumps(diagnosis))
    alone = profile_report.consolidate(
        [child], tmp_path / "static", context=COMPILER_REQUEST
    )
    assert alone["status"] == "valid" and alone["measurements"] == []
    assert alone["limitations"] == [] and alone["performance_eligible"] is False
    assert alone["children"][0]["observations"] == diagnosis["observations"]
    meter = tmp_path / "meter.json"
    meter.write_text(
        json.dumps(
            {
                "provider": "fixture-meter",
                "status": "valid",
                "measurements": [{"duration_us": 10}],
                "conditions": {
                    key: {"verified": True}
                    for key in ("warmup", "l2_cache", "npu_ownership")
                },
            }
        )
    )
    registrations = report_contract.registrations
    monkeypatch.setattr(
        report_contract,
        "registrations",
        lambda context: {**registrations(context), "fixture-meter": {}},
    )
    combined = profile_report.consolidate(
        [meter, child], tmp_path / "combined", context=COMPILER_REQUEST
    )
    assert combined["status"] == "valid" and len(combined["measurements"]) == 1
    assert combined["children"][1]["coverage"] == diagnosis["coverage"]
    assert combined["children"][1]["recommendations"] == diagnosis["recommendations"]
    assert combined["limitations"] == []
    assert_incomplete_diagnostic_keeps_timing(
        tmp_path, diagnosis, meter, child, combined
    )


@pytest.mark.parametrize(
    "timing",
    [
        {"measurements": [{"duration_us": 1}]},
        {"invocation": {"duration_us": 1, "records": []}},
    ],
)
def test_static_reports_cannot_masquerade_as_timing(tmp_path, timing):
    child = tmp_path / "diagnosis.json"
    child.write_text(json.dumps({"provider": "compiler-report", **timing}))
    with pytest.raises(ValueError, match="cannot supply timing"):
        profile_report.consolidate([child], tmp_path / "out", context=COMPILER_REQUEST)


def write_timing_children(tmp_path, raw):
    reports = []
    for index, name in enumerate(("first", "second")):
        path = tmp_path / (name + ".json")
        path.write_text(
            json.dumps(
                {
                    "provider": name,
                    "case_id": "case",
                    "status": "diagnostic_valid",
                    "collection_root": {"device": str(raw.parent)}
                    if index == 0
                    else str(tmp_path),
                    "identity": {"input": "same"},
                    "protocol": {"boundary": "kernel" if index == 0 else "application"},
                    "measurements": [
                        {
                            "kernel": "A",
                            "device": 0,
                            "duration_us": 10 + index,
                            "evidence": receipt(raw),
                            "line": 1,
                        }
                    ],
                    "evidence": [receipt(raw)],
                }
            )
        )
        reports.append(path)
    return reports


def test_mother_keeps_distinct_protocols_and_carries_optimization_analysis(
    tmp_path, monkeypatch
):
    configure_guided_tools(tmp_path, monkeypatch)
    adapter = report_contract.report_adapter
    monkeypatch.setattr(
        report_contract,
        "report_adapter",
        lambda provider, tools: (
            SimpleNamespace(validate_report=lambda report: None)
            if provider == "second"
            else adapter(provider, tools)
        ),
    )
    raw = tmp_path / "raw.csv"
    raw.write_text("fixture")
    reports = write_timing_children(tmp_path, raw)
    analysis = {
        "findings": ["两套计时边界不同，分别展示"],
        "recommendations": [
            {
                "change": "检查数据搬运是否可重叠",
                "basis": "需补充流水证据",
                "verify": "保持输入与缓存口径复测",
            }
        ],
    }
    result = profile_report.consolidate(reports, tmp_path, analysis)
    assert [child["validation"] for child in result["children"]] == [
        "receipts_only",
        "raw_verified",
    ]
    assert len(result["measurements"]) == 2 and "total_us" not in result
    assert result["findings"] == analysis["findings"]
    assert result["recommendations"] == analysis["recommendations"]
    assert (
        result["measurements"][0]["protocol"] != result["measurements"][1]["protocol"]
    )
    raw.write_text("tampered")
    with pytest.raises(ValueError, match="changed"):
        profile_report.consolidate(reports, tmp_path / "bad")


def test_pure_and_mixed_diagnostics_preserve_timing_and_raw_evidence(
    tmp_path, monkeypatch
):
    configure_guided_tools(tmp_path, monkeypatch)
    monkeypatch.setitem(
        report_contract._TOOLS,
        "counter",
        {"kind": "diagnostic", "report_adapter": "counter.py"},
    )
    monkeypatch.setattr(
        report_contract,
        "report_adapter",
        lambda name, tools=None: (
            SimpleNamespace(validate_report=lambda report: None)
            if name == "counter"
            else None
        ),
    )
    meter = tmp_path / "meter.csv"
    meter.write_text("time")
    timing = write_timing_children(tmp_path, meter)[0]
    raw = tmp_path / "counter.csv"
    raw.write_text("counter data")
    report = tmp_path / "counter.json"
    child = {
        "provider": "counter",
        "case_id": "gather",
        "status": "diagnostic_valid",
        "evidence": [receipt(raw)],
        "performance_eligible": False,
        "measurements": [],
        "observations": ["Active threads per warp: 8"],
    }
    report.write_text(json.dumps(child))
    diagnostics = profile_report.consolidate([report], tmp_path / "diagnostics")
    assert diagnostics["status"] == "valid" and not diagnostics["performance_eligible"]
    assert not diagnostics["measurements"] and not diagnostics["limitations"]
    assert (
        "Active threads per warp: 8"
        in (tmp_path / "diagnostics/性能分析报告.md").read_text()
    )
    before = profile_report.consolidate([timing], tmp_path / "timing")
    mixed = profile_report.consolidate([timing, report], tmp_path / "mixed")
    assert (
        mixed["status"] == "valid" and mixed["measurements"] == before["measurements"]
    )
    assert mixed["invocations"] == before["invocations"]
    report.write_text(json.dumps({**child, "status": "incomplete"}))
    assert (
        profile_report.consolidate([report], tmp_path / "partial")["status"]
        == "incomplete"
    )
    report.write_text(json.dumps({**child, "measurements": [{"duration_us": 10}]}))
    with pytest.raises(ValueError, match="cannot supply timing"):
        profile_report.consolidate([report], tmp_path / "forged")
    report.write_text(json.dumps(child))
    raw.write_text("changed")
    with pytest.raises(ValueError, match="changed"):
        profile_report.consolidate([report], tmp_path / "tampered")


@pytest.mark.parametrize("filename", ["profile-report.json", "性能分析报告.md"])
def test_existing_report_file_preserves_directory(tmp_path, filename):
    existing = tmp_path / filename
    existing.write_text("previous report")
    os.utime(tmp_path, (1600000000, 1600000000))
    before = tmp_path.stat().st_mtime_ns
    with pytest.raises(FileExistsError) as error:
        write_report_files(tmp_path, {}, ["new report"])
    assert Path(error.value.filename) == existing
    assert existing.read_text() == "previous report"
    assert list(tmp_path.iterdir()) == [existing]
    assert tmp_path.stat().st_mtime_ns == before


def test_consolidation_hashes_the_bytes_it_parses(tmp_path, monkeypatch):
    configure_guided_tools(tmp_path, monkeypatch)
    source, replacement = tmp_path / "child.json", tmp_path / "replacement"
    for path, duration in ((source, 1), (replacement, 2)):
        path.write_text(
            json.dumps(
                {
                    "provider": "first",
                    "status": "valid",
                    "measurements": [{"duration_us": duration}],
                }
            )
        )
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    original_open = Path.open

    @contextmanager
    def replace_after_close(path, *args, **kwargs):
        with original_open(path, *args, **kwargs) as stream:
            yield stream
        if path == source and replacement.exists():
            replacement.replace(path)

    monkeypatch.setattr(Path, "open", replace_after_close)
    result = profile_report.consolidate([source], tmp_path / "combined")
    assert not replacement.exists()
    assert result["children"][0]["report"] == {"path": str(source), "sha256": before}
    assert result["measurements"][0]["duration_us"] == 1


@pytest.mark.skipif(
    not hasattr(signal, "SIGXFSZ"), reason="requires POSIX file size limits"
)
def test_killed_report_writer_never_publishes_truncated_data(tmp_path):
    program = """
import resource, signal, sys
from pathlib import Path
from report_common import write_report_files
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
write_report_files(Path(sys.argv[1]), {"payload": "x" * 65536}, ["complete Markdown"])
"""
    process = subprocess.run(
        [sys.executable, "-B", "-c", program, str(tmp_path)],
        cwd=Path(profile_report.__file__).parent,
    )
    assert process.returncode == -signal.SIGXFSZ
    assert not (tmp_path / "profile-report.json").exists()
    assert not (tmp_path / "性能分析报告.md").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX filesystem encoding")
def test_json_receipt_round_trips_filename_across_locales(tmp_path):
    source = tmp_path / "子报告.json"
    source.write_text('{"note": "原件"}', encoding="utf-8")
    program = """
import json, sys
from report_common import check_receipt, read_json_with_receipt
data, item = read_json_with_receipt(sys.argv[1])
check_receipt(item)
check_receipt(json.loads(sys.argv[2]))
print(json.dumps([data, item]))
"""
    result = subprocess.check_output(
        [sys.executable, "-B", "-c", program, str(source), json.dumps(receipt(source))],
        cwd=Path(profile_report.__file__).parent,
        env={
            **os.environ,
            "LC_ALL": "C",
            "PYTHONUTF8": "0",
            "PYTHONCOERCECLOCALE": "0",
        },
    )
    data, item = json.loads(result)
    assert data == {"note": "原件"}
    assert check_receipt(item) == receipt(source)


@pytest.mark.skipif(
    sys.platform not in ("linux", "darwin"), reason="POSIX exclusive publish paths"
)
@pytest.mark.parametrize("allow_links", [True, False])
def test_concurrent_replacement_is_preserved(tmp_path, monkeypatch, allow_links):
    link = os.link
    markdown = tmp_path / "性能分析报告.md"

    def competing_writer(source, target):
        if target.name == "profile-report.json":
            assert markdown.read_text() == "ours\n"
            replacement = tmp_path / "replacement"
            replacement.write_text("other writer")
            replacement.replace(markdown)
            target.write_text("other JSON")
        if not allow_links:
            raise OSError(errno.EOPNOTSUPP, "hard links unavailable")
        link(source, target)

    monkeypatch.setattr(os, "link", competing_writer)
    with pytest.raises(FileExistsError):
        write_report_files(tmp_path, {}, ["ours"])
    assert markdown.read_text() == "other writer"
    assert (tmp_path / "profile-report.json").read_text() == "other JSON"


def test_receipt_uses_canonical_file_with_or_without_procfs(tmp_path, monkeypatch):
    target = tmp_path / "raw.csv"
    target.write_bytes(b"raw")
    link = tmp_path / "alias"
    link.symlink_to(target)
    expected = receipt(target)
    assert receipt(link) == expected and expected["path"] == str(target)
    readlink = os.readlink

    def without_procfs(path, *args, **kwargs):
        if str(path).startswith("/proc/self/fd/"):
            raise FileNotFoundError(path)
        return readlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", without_procfs)
    assert receipt(link) == expected


@pytest.mark.parametrize(
    ("measurement", "provider"),
    [
        ("kernel_timing", "msopprof"),
        ("invocation_timing", "msprof"),
    ],
)
def test_prepare_routes_measurement_without_tool_context(
    monkeypatch, measurement, provider
):
    captured = []

    def prepare(data):
        captured.append(data)
        return {"report_context": {}}

    monkeypatch.setattr(
        report_contract, "backend", lambda _: SimpleNamespace(prepare=prepare)
    )
    result = report_contract.prepare(
        {"measurement": measurement, "application_device": 0}
    )
    assert result["provider"] == provider
    assert captured == [{"application_device": 0}]
    with pytest.raises(ValueError, match="either"):
        report_contract.prepare({"measurement": measurement, "tools": [provider]})
    with pytest.raises(ValueError, match="configured tool"):
        report_contract.prepare({"measurement": "unsupported"})


@pytest.mark.parametrize(
    "target,expected",
    [
        ("Ascend950PR_9579", "Ascend950"),
        ("Ascend950DT_9571", "Ascend950DT"),
        ("Ascend960DT", "Ascend960DT"),
    ],
)
def test_simulation_routes_to_diagnostic_without_probing_a_card(target, expected):
    request = {"purpose": "simulation", "target_soc": target}
    result = report_contract.prepare(request)
    assert result["provider"] == "npusim"
    assert result["report_context"]["sim_soc"] == expected
    assert Path(result["report_context"]["pipeline_script"]).is_file()
    with pytest.raises(ValueError, match="diagnostic"):
        report_contract.backend(result)
    with pytest.raises(ValueError, match="npusim"):
        report_contract.prepare({**request, "tools": ["msopprof"]})


@pytest.mark.parametrize(
    "target", ["Ascend910B2", "Ascend910_9391", "Ascend910C", "Ascend310P1"]
)
def test_legacy_simulator_uses_its_own_command(monkeypatch, target):
    msop = report_contract.report_adapter("msopprof")
    monkeypatch.setattr(msop.tools, "find_tool", lambda _: ["msprof", "op"])
    out = report_contract.prepare({"purpose": "simulation", "target_soc": target})
    assert out["provider"] == "msopprof"
    assert out["report_context"]["command_prefix"] == ["msprof", "op", "simulator"]
    assert "device_binding" not in out


def test_simulation_needs_soc_and_cannot_select_measurement():
    with pytest.raises(ValueError, match="target_soc"):
        report_contract.prepare({"purpose": "simulation"})
    with pytest.raises(ValueError, match="separately"):
        report_contract.prepare(
            {"purpose": "simulation", "measurement": "kernel_timing"}
        )


@pytest.mark.parametrize(
    "settings", [{"purpose": "simulation"}, {"aic_metrics": "Default,TimelineDetail"}]
)
def test_board_specialist_cannot_start_implicit_950_simulation(settings):
    with pytest.raises(ValueError, match="npusim"):
        report_contract.prepare(
            {
                "tools": ["msopprof"],
                "per_tool": {
                    "msopprof": {"target_soc": "Ascend950PR_9579", **settings}
                },
            }
        )


def test_static_prepare_needs_no_meter_protocol(tmp_path):
    context = tmp_path / "context.json"
    context.write_text(
        json.dumps(
            {
                **COMPILER_REQUEST,
                "tools": ["compiler-report"],
                "performance_standard": {"cache": "clear_l2", "warmup": 1},
            }
        )
    )
    result = subprocess.run(
        [
            sys.executable,
            report_contract.__file__,
            "--prepare",
            "--context",
            context,
            "--out",
            tmp_path / "binding.json",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(result.stdout)["status"] == "ready"
    binding = json.loads((tmp_path / "binding.json").read_text())
    assert binding["provider"] == "compiler-report" and "protocol" not in binding
