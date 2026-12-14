# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Compiler JSONL queries, evidence validation and specialist handoff."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import profile_report
from report_common import receipt

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import diagnostic
import report_query as query

SCRIPT = SCRIPTS / "report_query.py"
COMPILER_REQUEST = {"user_requested_tools": ["compiler-report"]}


@pytest.fixture
def context_file(tmp_path):
    context = tmp_path / "context.json"
    context.write_text(json.dumps(COMPILER_REQUEST))
    return context


def render(child, context, *args, check=True):
    return subprocess.run(
        [
            sys.executable,
            SCRIPTS / "diagnostic.py",
            "--report",
            child,
            "--context",
            context,
            *args,
        ],
        capture_output=True,
        text=True,
        check=check,
    )


def row(function="target", exposure="spillcount", **values):
    return {
        "exposure": exposure,
        "pass": "hiipu-agent-" + exposure,
        "function": function,
        "loc": None,
        "args": [{"key": key, "value": value} for key, value in values.items()],
    }


def report(path, *rows, version="2.0"):
    header = {"schema": "agent-report", "version": version, "compiler": "HiIPU"}
    path.write_text("".join(json.dumps(item) + "\n" for item in (header, *rows)))
    return path


def check_toolkit_prompts(run, source, toolkit):
    for role in ("frontend", "quick-answer", "expert"):
        prepared = run(
            "interaction-protocol/interaction_protocol.py",
            "begin",
            "--role",
            role,
            "--question",
            "Which function?",
            "--artifact",
            source,
        )
        assert prepared.returncode == 0, prepared.stdout + prepared.stderr
        ready = json.loads(prepared.stdout)
        assert ready["status"] == "ready" and Path(ready["reply_schema"]).is_file()
        prompt_text = Path(ready["prompt"]).read_text()
        assert ready["reply_schema"] in prompt_text
        assert ready["request"] in prompt_text
        assert ready["reply"] in prompt_text
        prefix = "规则与角色说明："
        instructions = [
            Path(line.removeprefix(prefix))
            for line in prompt_text.splitlines()
            if line.startswith(prefix)
        ]
        assert instructions and all(
            p.is_relative_to(toolkit) and p.is_file() for p in instructions
        )


def test_toolkit_commands_work_outside_the_tool_directory(tmp_path):
    toolkit = SCRIPTS.parent
    tools = toolkit / "tools"

    def run(script, *args):
        return subprocess.run(
            [sys.executable, "-B", str(tools / script), *args],
            cwd=tmp_path,
            env={**os.environ, "TMPDIR": str(tmp_path)},
            capture_output=True,
            text=True,
        )

    source = tmp_path / "source.txt"
    source.write_text("kernel\n")
    same = run("compile-feedback/compile_feedback.py", source, source)
    assert (same.returncode, same.stdout) == (0, "")
    asm = run("asm-summary/asm_summary.py", "diff", "--help")
    assert asm.returncode == 0, asm.stderr
    obs = run("run-observability/run_observability.py", tmp_path, "--json")
    assert obs.returncode == 1 and json.loads(obs.stdout)["status"] == "invalid"

    snapshot = run(
        "interaction-protocol/interaction_protocol.py",
        "snapshot",
        source,
        "--id",
        "src",
        "--kind",
        "source",
        "--format",
        "text",
    )
    assert snapshot.returncode == 0, snapshot.stderr
    artifact = json.loads(snapshot.stdout)
    assert set(artifact) == {"id", "kind", "format", "path", "sha256"}
    assert artifact["path"] == str(source)

    check_toolkit_prompts(run, source, toolkit)


def test_query_preserves_job_identity_missing_zero_and_extensions(tmp_path):
    cube = report(tmp_path / "kernel-cube.jsonl", row(spills="none"))
    vec = report(
        tmp_path / "kernel-vec.jsonl",
        row(spills="scalar:loads=4,stores=4"),
        row(exposure="future", extra="new"),
        version="2.1",
    )
    indexed = query.scan([cube, vec, cube], context=COMPILER_REQUEST)
    assert len(indexed["files"]) == 2 and len(indexed["index"]) == 3
    assert indexed["evidence"] == [receipt(cube), receipt(vec)]
    selected = query.scan(
        [cube, vec],
        context=COMPILER_REQUEST,
        query=True,
        functions=["target"],
        exposures=["spillcount"],
        fields=["spills", "spill_bytes"],
    )
    assert selected["matched"] == 2
    assert [item["path"] for item in selected["records"]] == [str(cube), str(vec)]
    assert [item["line"] for item in selected["records"]] == [2, 2]
    assert selected["records"][0]["record"]["args"] == [
        {"key": "spills", "value": "none"}
    ]
    assert selected["records"][1]["record"]["missing_fields"] == ["spill_bytes"]
    assert (
        query.scan([vec], context=COMPILER_REQUEST, query=True, functions=["targ"])[
            "matched"
        ]
        == 0
    )
    future = query.scan(
        [vec], context=COMPILER_REQUEST, query=True, exposures=["future"], fields=["*"]
    )
    assert (
        future["status"] == "parsed"
        and future["records"][0]["record"]["args"][0]["value"] == "new"
    )


def test_discover_helper_then_select_one_complete_symbol(tmp_path):
    names = ["_Z6helperIiE.vector.thread.2", "_Z6helperIfE.vector.thread.2"]
    path = report(tmp_path / "vec.jsonl", *(row(name) for name in [*names, "other"]))
    found = query.scan([path], context=COMPILER_REQUEST, function_contains="helper")
    assert [group["function"] for group in found["index"]] == names
    selected = query.scan(
        [path], context=COMPILER_REQUEST, query=True, functions=[names[1]]
    )
    assert selected["matched"] == 1
    assert selected["records"][0]["line"] == 3


def test_partial_reports_keep_readable_records_and_file_gaps(tmp_path):
    partial = report(tmp_path / "partial.jsonl", row(spills="none"))
    with partial.open("a") as stream:
        stream.write('{"exposure":\n')
    empty = report(tmp_path / "header.jsonl")
    unknown = report(tmp_path / "version.jsonl", row(), version="3.0")
    result = query.scan(
        [partial, empty, unknown, tmp_path / "missing.jsonl"],
        context=COMPILER_REQUEST,
        query=True,
    )
    assert result["status"] == "partial" and result["matched"] == 2
    assert result["files"][0]["issues"][0]["line"] == 3
    assert result["files"][1]["records"] == 0 and result["files"][1]["issue_count"] == 0
    assert result["files"][2]["issue_count"] == 1
    assert result["files"][3]["issue_count"] == 1
    assert result["evidence"] == [receipt(partial), receipt(empty), receipt(unknown)]
    assert "args" not in result["records"][0]["record"]  # values require selection


def test_missing_inputs_can_be_delivered_as_an_incomplete_diagnostic(
    tmp_path, context_file
):
    missing = tmp_path / "unavailable.jsonl"
    query_result = subprocess.run(
        [sys.executable, SCRIPT, "query", missing, "--context", context_file],
        capture_output=True,
    )
    assert query_result.returncode == 2
    result = json.loads(query_result.stdout)
    assert (result["status"], result["evidence"], result["matched"]) == (
        "partial",
        [],
        0,
    )
    assert result["files"][0]["path"] == str(missing) and result["files"][0]["issues"]

    child = tmp_path / "compiler-diagnostic.json"
    child.write_text(
        json.dumps(
            {
                "schema_version": 3,
                "provider": "compiler-report",
                "status": "incomplete",
                "evidence": result["evidence"],
                "citations": {},
                "observations": [],
                "recommendations": [],
                "limitations": [f"Missing compile evidence: {missing.name}"],
            }
        )
    )
    render(child, context_file, "--out", child.with_suffix(".md"))
    cli = [sys.executable, Path(profile_report.__file__), "--report", child]
    merged = tmp_path / "merged"
    subprocess.run([*cli, "--context", context_file, "--out", merged], check=True)
    result = json.loads((merged / "profile-report.json").read_text())
    assert result["status"] == "incomplete" and result["measurements"] == []
    following = tmp_path / "next-task"
    denied = subprocess.run([*cli, "--out", following], capture_output=True)
    assert (
        denied.returncode == 2
        and "not configured: compiler-report" in json.loads(denied.stdout)["reason"]
    )
    assert not following.exists()
    assert missing.name in child.with_suffix(".md").read_text()
    assert missing.name in (tmp_path / "merged/性能分析报告.md").read_text()


def test_pagination_and_long_values_can_be_revisited_without_loss(
    tmp_path, context_file
):
    value = "0123456789" * 300
    record = row(exposure="pressuremap", by_block=value)
    record["args"].append({"key": "by_block", "value": "duplicate retained"})
    path = report(
        tmp_path / "many.jsonl", *[dict(record, function=f"f{i}") for i in range(35)]
    )
    before = path.read_bytes()
    first = query.scan([path], context=COMPILER_REQUEST, query=True, limit=2)
    second = query.scan(
        [path],
        context=COMPILER_REQUEST,
        query=True,
        offset=first["next_offset"],
        limit=2,
    )
    assert [r["line"] for r in first["records"] + second["records"]] == [2, 3, 4, 5]
    selection = dict(
        context=COMPILER_REQUEST,
        query=True,
        lines=[2],
        fields=["by_block"],
        max_chars=100,
    )
    selected = query.scan([path], **selection)
    continued = query.scan([path], **selection, value_offset=100)
    assert selected["records"][0]["record"]["value_slices"][0]["length"] == len(value)
    assert continued["records"][0]["record"]["args"][0]["value"] == value[100:200]
    assert len(selected["records"][0]["record"]["args"]) == 2
    out = tmp_path / "index.json"
    command = [sys.executable, SCRIPT, "index", path, "--limit", "2", "--out", out]
    denied = subprocess.run(command, capture_output=True, text=True)
    assert (
        denied.returncode == 2
        and "explicit user request" in denied.stderr
        and not out.exists()
    )
    visible = json.loads(subprocess.check_output([*command, "--context", context_file]))
    assert len(visible["index"]) == 2 and visible["next_offset"] == 2
    assert len(json.loads(out.read_text())["index"]) == 35
    assert path.read_bytes() == before


def sample_citations(raw, log, sample):
    return {
        "spill": {
            "kind": "report_row",
            "path": str(raw),
            "line": 2,
            "function": "target",
            "exposure": "spillcount",
            "loc": None,
            "args": row(spills="scalar:loads=4,stores=2")["args"],
        },
        "build": {
            "kind": "device_command",
            "path": str(log),
            "line": 2,
            "driver": "bisheng",
            "report_path": "vec.jsonl",
        },
        "pc": {
            "kind": "device_sample",
            "path": str(sample),
            "pointer": "/events/0/pc",
            "value": "0x120",
        },
    }


@pytest.fixture
def cited_diagnostic(tmp_path):
    raw = report(tmp_path / "vec.jsonl", row(spills="scalar:loads=4,stores=2"))
    log = tmp_path / "build.log"
    log.write_text(
        "c++ -c host.cpp\n/opt/sdk/bisheng -c kernel.asc -agent-report=vec.jsonl\n"
    )
    sample = tmp_path / "c1-trace.json"
    sample.write_text('{"events":[{"pc":"0x120"}]}')
    return {
        "schema_version": 2,
        "status": "diagnostic_valid",
        "provider": "compiler-report",
        "evidence": [receipt(p) for p in (raw, log, sample)],
        "citations": sample_citations(raw, log, sample),
        "observations": [
            {"statement": "静态 spill 在 target 中。", "citations": ["build", "spill"]}
        ],
        "recommendations": [
            {
                "case_ids": ["c1"],
                "route": "sampled",
                "route_citation": "pc",
                "location": "target（函数级）",
                "citations": ["spill", "pc"],
                "action": "核对热点指令。",
                "verify": "对照相同用例的 PC 和静态 spill。",
                "gap": "缺少生存区间。",
            }
        ],
    }


def test_checked_handoff_and_parent_render_the_same_actions(
    tmp_path, cited_diagnostic, context_file
):
    child = tmp_path / "compiler-diagnostic.json"
    child.write_text(json.dumps(cited_diagnostic))
    standalone = child.with_suffix(".md")
    render(child, context_file, "--out", standalone)
    merged = profile_report.consolidate(
        [child], tmp_path / "merged", context=context_file
    )
    specialist = merged["children"][0]
    assert specialist["validation"] == "citations_verified"
    assert specialist["readable_report"] == receipt(standalone)
    assert specialist["citations"] == cited_diagnostic["citations"]
    action = specialist["recommendations"][0]
    for md in (standalone, tmp_path / "merged/性能分析报告.md"):
        rendered = md.read_text()
        for value in (
            action["action"],
            action["verify"],
            action["gap"],
            action["location"],
            "位置粒度未注明",
            "c1",
            "/events/0/pc",
            "vec.jsonl#L2",
        ):
            assert value in rendered
    before = standalone.read_bytes()
    context_file.write_text("{}")
    assert render(child, context_file, "--out", standalone, check=False).returncode == 2
    assert standalone.read_bytes() == before
    # The parent must verify the original evidence even when the Markdown exists.
    cited_diagnostic["citations"]["spill"]["function"] = "wrong_kernel"
    child.write_text(json.dumps(cited_diagnostic))
    with pytest.raises(ValueError, match="wrong function"):
        profile_report.consolidate(
            [child], tmp_path / "wrong-source", context=COMPILER_REQUEST
        )
    cited_diagnostic["citations"]["spill"]["function"] = "target"
    child.write_text(json.dumps(cited_diagnostic))
    standalone.write_text("过期 Markdown：编译命令在宿主清单")
    with pytest.raises(ValueError, match="Markdown differs"):
        profile_report.consolidate(
            [child], tmp_path / "stale", context=COMPILER_REQUEST
        )


@pytest.mark.parametrize(
    ("citation", "changes"),
    [
        ("spill", {"line": 3}),
        ("spill", {"exposure": "costmap"}),
        ("spill", {"args": [{"key": "spills", "value": "none"}]}),
        ("spill", {"loc": {"file": "kernel.asc", "line": 33}}),
        ("build", {"line": 1}),
        ("build", {"report_path": "another.jsonl"}),
        ("pc", {"pointer": "/events/1/pc"}),
        ("pc", {"value": "0x121"}),
    ],
)
def test_wrong_citation_fails_even_with_correct_file_hashes(
    cited_diagnostic, citation, changes
):
    cited_diagnostic["citations"][citation].update(changes)
    with pytest.raises(ValueError):
        diagnostic.validate_citations(cited_diagnostic)


def test_sampled_claim_needs_device_evidence(cited_diagnostic):
    action = cited_diagnostic["recommendations"][0]
    action["route_citation"] = "spill"
    with pytest.raises(ValueError, match="device_sample"):
        diagnostic.validate_citations(cited_diagnostic)
    action.update(case_ids=["c1", "c2"], route_citation="pc")
    with pytest.raises(ValueError, match="each case"):
        diagnostic.validate_citations(cited_diagnostic)


@pytest.fixture
def scoped_diagnostic(tmp_path, cited_diagnostic):
    diagnosis = cited_diagnostic
    diagnosis["schema_version"] = 3
    asm = tmp_path / "device.asm"
    asm.write_text("  20: abcd  VF X1, #20\n  24: ef01  RET\n")
    base = tmp_path / "load-base.txt"
    base.write_text("0x100\n")
    launch = tmp_path / "launch.log"
    launch.write_text("Start profiling on device 4, kernel: target\n")
    image = tmp_path / "device.elf"
    image.write_bytes(b"sample image")
    diagnosis["evidence"].extend(receipt(p) for p in (asm, base, launch, image))
    citations = diagnosis["citations"]
    citations["pc"].update(
        kind="device_pc",
        case_id="c1",
        image=str(image),
        instruction="insn",
        load_base="base",
    )
    citations.update(
        insn={
            "kind": "instruction",
            "image": str(image),
            "path": str(asm),
            "line": 1,
            "text": "20: abcd  VF X1, #20",
        },
        base={"kind": "load_base", "path": str(base), "line": 1, "text": "0x100"},
        launch={
            "kind": "device_entry",
            "case_id": "c1",
            "kernel": "target",
            "path": str(launch),
            "line": 1,
            "text": "Start profiling on device 4, kernel: target",
        },
    )
    diagnosis["recommendations"][0].update(
        route="pc_sampled", citations=["spill", "pc", "insn", "base"]
    )
    return diagnosis


def test_scoped_routes_bind_the_actual_sample(
    tmp_path, scoped_diagnostic, context_file
):
    diagnosis = scoped_diagnostic
    child = tmp_path / "compiler.json"
    action = diagnosis["recommendations"][0]
    diagnosis["observations"][0].update(
        case_ids=["c1"],
        route="entry_sampled",
        route_citation="launch",
        citations=["launch"],
        statement="target 内核在 c1 上启动。",
    )
    child.write_text(json.dumps(diagnosis))
    out = render(child, context_file).stdout
    assert "内部路径未采样定位" in out
    assert "c1 PC 0x120 → ELF 0x20" in out

    def rejected(reason):
        with pytest.raises(ValueError, match=reason):
            diagnostic.validate_citations(diagnosis)

    action["citations"].append("launch")
    action["route_citation"] = "launch"
    rejected("device_pc")
    diagnosis["citations"]["launch"]["kind"] = "device_pc"
    rejected("labelled sampled PC")
    diagnosis["citations"]["launch"]["kind"] = "device_entry"
    action["route_citation"] = "pc"
    diagnosis["citations"]["insn"].update(line=2, text="24: ef01  RET")
    rejected("mapped instruction address")
    diagnosis["citations"]["insn"].update(line=1, text="20: abcd  VF X1, #20")
    diagnosis["citations"]["insn"]["image"] = str(tmp_path / "build.log")
    rejected("matching evidence receipts")
    diagnosis["citations"]["insn"]["image"] = str(tmp_path / "device.elf")
    action["case_ids"] = ["c2"]
    rejected("another case")
    action.update(case_ids=["c1"], route="sampled")
    rejected("distinguish")


@pytest.mark.parametrize(
    ("line", "quote", "ok"),
    [
        ("pc start: 0x100, current: 0x120", "pc start: 0x100, current: 0x120", True),
        ("PC=0x1200", "PC=0x120", False),
        ("pc start: 0x120", "pc start: 0x120", False),
    ],
)
def test_fault_log_uses_the_complete_current_pc(
    tmp_path, scoped_diagnostic, line, quote, ok
):
    log = tmp_path / "device-error.log"
    log.write_text(line + "\n")
    scoped_diagnostic["evidence"].append(receipt(log))
    pc = scoped_diagnostic["citations"]["pc"]
    del pc["pointer"], pc["value"]
    pc.update(path=str(log), line=1, text=quote)
    if ok:
        assert diagnostic.validate_citations(scoped_diagnostic) == "citations_verified"
    else:
        with pytest.raises(ValueError, match="sampled PC"):
            diagnostic.validate_citations(scoped_diagnostic)


def test_archived_v2_markdown_still_verifies_with_a_conservative_new_summary(
    tmp_path, cited_diagnostic, context_file
):
    child = tmp_path / "compiler.json"
    child.write_text(json.dumps(cited_diagnostic))
    md = render(child, context_file).stdout
    child.with_suffix(".md").write_text(
        md.replace("旧报告的设备采样，位置粒度未注明", "板上采样命中")
    )
    result = profile_report.consolidate(
        [child], tmp_path / "merged", context=context_file
    )
    assert result["children"][0]["readable_report"] == receipt(child.with_suffix(".md"))
    assert "位置粒度未注明" in (tmp_path / "merged/性能分析报告.md").read_text()


def register_fault_citations(diagnosis, audit, bound):
    diagnosis["evidence"].append(bound)
    diagnosis["citations"].update(
        cause={
            "kind": "text",
            "path": str(audit),
            "pointer": "/cause",
            "value": "event IDs reused",
        },
        control={
            "kind": "text",
            "path": str(audit),
            "pointer": "/event_only_pass",
            "value": True,
        },
    )
    diagnosis["recommendations"] = []


def assert_fault_markdown(child, tmp_path, audit, fault):
    for md in (child.with_suffix(".md"), tmp_path / "ok/性能分析报告.md"):
        text = md.read_text()
        for value in (
            str(audit),
            fault["symptom"],
            fault["cause"],
            fault["fix"],
            fault["verification"],
            "/event_only_pass",
        ):
            assert value in text


def assert_stale_fault_audit(tmp_path, child, bound):
    bad = {
        **COMPILER_REQUEST,
        "per_tool": {
            "compiler-report": {
                "verified_fault_audits": [{**bound, "sha256": "0" * 64}]
            }
        },
    }
    with pytest.raises(ValueError, match="missing or stale"):
        profile_report.consolidate([child], tmp_path / "stale", context=bad)


def test_registered_verified_fault_must_reach_both_reports(tmp_path, scoped_diagnostic):
    diagnosis = scoped_diagnostic
    audit = tmp_path / "sync-audit.json"
    audit.write_text(json.dumps({"cause": "event IDs reused", "event_only_pass": True}))
    bound = receipt(audit)
    ctx = {
        **COMPILER_REQUEST,
        "per_tool": {"compiler-report": {"verified_fault_audits": [bound]}},
    }
    context = tmp_path / "ctx.json"
    context.write_text(json.dumps(ctx))
    register_fault_citations(diagnosis, audit, bound)
    child = tmp_path / "compiler.json"
    child.write_text(json.dumps(diagnosis))
    missing = render(child, context, check=False)
    assert missing.returncode == 2 and str(audit) in missing.stderr
    with pytest.raises(ValueError, match="missing or stale verified fault audit"):
        profile_report.consolidate([child], tmp_path / "missing", context=context)
    fault = {
        "symptom": "同步超时",
        "cause": "两个阶段共用事件号",
        "fix": "分开分配事件号",
        "verification": "仅改事件号的对照通过",
        "audit_citation": "cause",
        "control_citation": "control",
        "citations": ["cause", "control"],
    }
    diagnosis["verified_root_causes"] = [fault]
    child.write_text(json.dumps(diagnosis))
    render(child, context, "--out", child.with_suffix(".md"))
    result = profile_report.consolidate([child], tmp_path / "ok", context=context)
    specialist = result["children"][0]
    assert specialist["verified_root_causes"] == [fault] and specialist[
        "verified_fault_audits"
    ] == [bound]
    assert_fault_markdown(child, tmp_path, audit, fault)
    fault["control_citation"] = "cause"
    child.write_text(json.dumps(diagnosis))
    assert render(child, context, check=False).returncode == 2
    fault["control_citation"] = "control"
    child.write_text(json.dumps(diagnosis))
    assert_stale_fault_audit(tmp_path, child, bound)


def test_compile_database_citation_selects_the_device_entry(tmp_path, cited_diagnostic):
    database = tmp_path / "compile_commands.json"
    database.write_text(
        json.dumps(
            [
                {"command": "c++ -c host.cpp"},
                {
                    "arguments": [
                        "/opt/sdk/bisheng",
                        "-c",
                        "op.asc",
                        "-agent-report=reports/target 1.jsonl",
                    ]
                },
            ]
        )
    )
    cited_diagnostic["evidence"].append(receipt(database))
    cite = cited_diagnostic["citations"]["build"]
    del cite["line"]
    cite.update(path=str(database), pointer="/1", report_path="reports/target 1.jsonl")
    assert diagnostic.validate_citations(cited_diagnostic) == "citations_verified"
    cite["pointer"] = "/0"
    with pytest.raises(ValueError, match="device driver"):
        diagnostic.validate_citations(cited_diagnostic)
