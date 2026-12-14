# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Exercise the optional compiler tool through the distributed profiling skill."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from msopprof_fixture import fake_tool

SKILL = Path(__file__).resolve().parents[1]
COMPILER = Path("tools/tool-compiler-report")


@pytest.fixture
def distributed_skill(tmp_path):
    repo = SKILL.parent.parent.parent.parent
    assembler = repo / "script/lib/plugin-bundle.js"
    if (
        SKILL == repo / "plugins-official/ops-perf-optimize/skills/ops-profiling-report"
        and assembler.is_file()
    ):
        build = (
            f"import {{assemblePlugins}} from {json.dumps(assembler.as_uri())}; "
            "assemblePlugins(process.argv[1], process.argv[2], ['ops-perf-optimize']);"
        )
        bundle = tmp_path / "bundle"
        subprocess.run(
            ["node", "--input-type=module", "-e", build, repo, bundle],
            check=True,
            cwd=tmp_path,
        )
        parent = bundle / "plugins/ops-perf-optimize"
        manifest = json.loads((parent / ".claude-plugin/plugin.json").read_text())
        entries = [
            item for item in manifest["skills"] if "ops-profiling-report" in item
        ]
        assert entries == ["./skills/ops-profiling-report"]
        return parent / "skills/ops-profiling-report"
    # Standalone installations already contain the distributed tree. Isolate
    # the copy so the fallback test can remove the optional tool safely.
    return shutil.copytree(SKILL, tmp_path / SKILL.name)


def run_json(tmp_path, script, *args):
    output = subprocess.check_output(
        [sys.executable, "-E", "-s", "-B", script, *args],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": str(tmp_path),
            "CANNBOT_KNOWLEDGE_ROOT": str(tmp_path / "absent"),
        },
    )
    return json.loads(output)


def prepare(skill, tmp_path, context):
    config = tmp_path / "context.json"
    binding = tmp_path / "binding.json"
    config.write_text(json.dumps(context))
    result = run_json(
        tmp_path,
        skill / "scripts/report_contract.py",
        "--prepare",
        "--context",
        config,
        "--out",
        binding,
    )
    assert result["status"] == "ready"
    return config, json.loads(binding.read_text())


def assert_private_tool_layout(distributed_skill):
    compiler = distributed_skill / COMPILER
    assert list(distributed_skill.rglob("SKILL.md")) == [distributed_skill / "SKILL.md"]
    assert not any(path.is_symlink() for path in distributed_skill.rglob("*"))
    assert not (compiler / "references/compiler-agent").exists()
    assert not list(compiler.rglob("knowledge"))
    for path in (SKILL / COMPILER / "tools").rglob("*"):
        if path.suffix in {".py", ".md", ".json"}:
            assert (compiler / path.relative_to(SKILL / COMPILER)).is_file()


def test_compiler_tool_in_distributed_skill(tmp_path, distributed_skill):
    assert_private_tool_layout(distributed_skill)
    compiler = distributed_skill / COMPILER
    context, binding = prepare(
        distributed_skill,
        tmp_path,
        {
            "tools": ["compiler-report"],
            "user_requested_tools": ["compiler-report"],
        },
    )
    assert binding["provider"] == "compiler-report"
    assert Path(binding["report_context"]["tool_skill"]) == compiler / "TOOL.md"
    raw = tmp_path / "kernel-vec.jsonl"
    raw.write_text(
        '{"schema":"agent-report","version":"2.0","compiler":"HiIPU"}\n'
        '{"exposure":"spillcount","function":"f","args":[{"key":"spills","value":"none"}]}\n'
    )
    result = run_json(
        tmp_path,
        compiler / "scripts/report_query.py",
        "query",
        raw,
        "--context",
        context,
        "--field",
        "spills",
    )
    assert result["matched"] == 1
    assert result["records"][0]["record"]["args"] == [
        {"key": "spills", "value": "none"}
    ]
    handoff = run_json(
        tmp_path,
        compiler / "tools/interaction-protocol/interaction_protocol.py",
        "begin",
        "--role",
        "expert",
        "--question",
        "Which function?",
        "--artifact",
        raw,
    )
    assert Path(handoff["reply_schema"]).is_file()
    assert (
        str(compiler / "references/analysis.md") in Path(handoff["prompt"]).read_text()
    )


def test_msopprof_in_distributed_skill_without_compiler(tmp_path, distributed_skill):
    (distributed_skill / COMPILER).rename(tmp_path / "unused-compiler")
    _, binding = prepare(
        distributed_skill,
        tmp_path,
        {
            "tools": ["msopprof"],
            "tool": str(fake_tool(tmp_path)),
            "compiler_reports": [str(tmp_path / "missing.jsonl")],
        },
    )
    assert binding["provider"] == "msopprof"
    assert (
        Path(binding["report_context"]["tool_skill"])
        == distributed_skill / "tools/tool-msopprof/TOOL.md"
    )
