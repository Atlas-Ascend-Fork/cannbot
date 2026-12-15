# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest


PLUGIN = Path(__file__).resolve().parents[1]
SCRIPT = PLUGIN / "skills/ops-perf-install-check/scripts/check_installation.py"


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def make_installation(target, tool):
    config = target / f".{tool}"
    skill_root = (
        target / ".agents/skills"
        if tool in ("opencode", "codex")
        else config / "skills"
    )
    skills = [entry.parent.name for entry in (PLUGIN / "skills").glob("*/SKILL.md")]
    for name in [*skills, "ascendc-perf-optimize"]:
        write(skill_root / name / "SKILL.md", f"---\nname: {name}\n---\n")
    for path in (
        "ops-perf-install-check/scripts/check_installation.py",
        "ops-perf-optimize-workflow/references/workflow-contract.md",
        "ops-perf-optimize-workflow/scripts/workflow_state.py",
        "ops-perf-optimize-workflow/workflows/task-prompts.md",
    ):
        write(skill_root / path, "fixture\n")
    write(
        config / "cannbot-plugin.json",
        json.dumps(
            {
                "plugins": [
                    {
                        "plugin": "ops-perf-optimize",
                        "tool": tool,
                        "skills": [
                            str((skill_root / name).relative_to(target))
                            for name in [*skills, "ascendc-perf-optimize"]
                        ],
                    }
                ],
            }
        ),
    )
    instructions = target / ("CLAUDE.md" if tool == "claude" else "AGENTS.md")
    write(instructions, "请读取 ops-perf-optimize-workflow。\n")
    if tool == "codex":
        write(
            config / "agents/perf-optimize.toml",
            'name = "perf-optimize"\ndeveloper_instructions = "ops-perf-optimize-workflow"\n',
        )
    else:
        write(
            config / "agents/perf-optimize.md",
            "---\nname: perf-optimize\n---\nops-perf-optimize-workflow\n",
        )

    install_knowledge_fixture(target, tool, skill_root)
    return skill_root


def install_knowledge_fixture(target, tool, skill_root):
    root = target / "knowledge owner's checkout"
    write(
        target / ".cannbot/knowledge.env",
        f"export CANNBOT_KNOWLEDGE_ROOT={shlex.quote(str(root))}\n",
    )
    for name in (
        "knowledge-query",
        "ascendc-api-knowledge-query",
        "runtime-api-knowledge-query",
    ):
        source = root / ".agents/skills" / name
        write(source / "SKILL.md", f"---\nname: {name}\n---\n")
        portable = target / ".agents/skills" / name
        portable.parent.mkdir(parents=True, exist_ok=True)
        portable.symlink_to(source, target_is_directory=True)
        if tool in ("claude", "dsh"):
            (skill_root / name).symlink_to(portable, target_is_directory=True)
    write(
        root / ".agents/skills/knowledge-query/scripts/knowledge_query.py",
        f"""
import json
import sys
assert sys.argv[1:] == ["discover", "--json"]
print(json.dumps({{"schema_version": "knowledge-discovery.v1", "root": {str(root)!r}, "cards": 12}}))
""",
    )


def check(target, *args):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--target", str(target), *args],
        cwd=target.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode, json.loads(result.stdout)["clients"]


@pytest.mark.parametrize("tool", ["opencode", "codex", "claude", "dsh", "pi", "hermes"])
def test_checks_native_paths_and_treats_opmodel_as_optional(tmp_path, tool):
    skills = make_installation(tmp_path, tool)
    code, reports = check(tmp_path)
    assert code == 0 and set(reports) == {tool}
    report = reports[tool]
    assert report["skills"]["path"] == str(skills)
    assert report["agent"]["status"] == "ok"
    assert report["knowledge"]["cards"] == 12
    assert report["opmodel"]["status"] == "optional_missing"


def test_reports_missing_assets_for_the_selected_client(tmp_path):
    skills = make_installation(tmp_path, "dsh")
    (skills / "ascendc-perf-optimize/SKILL.md").unlink()
    (skills / "runtime-api-knowledge-query").unlink()
    write(
        tmp_path / "AGENTS.md",
        "<!-- cannbot:ops-perf-optimize:start -->\nops-perf-optimize-workflow\n",
    )
    code, reports = check(tmp_path, "--tool", "dsh")
    report = reports["dsh"]
    assert code == 1 and not report["complete"]
    assert report["skills"]["missing_or_invalid"] == [
        str(skills / "ascendc-perf-optimize/SKILL.md")
    ]
    assert not report["agent"]["instructions"]["ok"]
    assert report["knowledge"]["missing_or_invalid"] == [
        str(skills / "runtime-api-knowledge-query/SKILL.md")
    ]


def test_reports_an_unreadable_index_even_when_knowledge_links_exist(tmp_path):
    make_installation(tmp_path, "hermes")
    query = tmp_path / ".agents/skills/knowledge-query/scripts/knowledge_query.py"
    write(query, "raise SystemExit('index is stale')\n")
    code, reports = check(tmp_path, "--tool", "hermes")
    assert code == 1
    knowledge = reports["hermes"]["knowledge"]
    assert knowledge["status"] == "invalid"
    assert "index is stale" in knowledge["detail"]


def test_opmodel_checks_the_configured_venv_without_loading_shell(tmp_path):
    skills = make_installation(tmp_path, "pi")
    venv = tmp_path / "custom venv"
    python = venv / "bin/python"
    assets = venv / "bin/opmodel-assets"
    write(python, "#!/bin/sh\nprintf '1.2.3\\n'\n")
    write(assets, '#!/bin/sh\ntest "$1" = list\n')
    for path in (python, assets):
        path.chmod(0o755)
    write(
        tmp_path / ".cannbot/opmodel.env",
        "\n".join(
            [
                f"export OPMODEL_PYTHON={shlex.quote(str(python))}",
                f"export OPMODEL_VENV={shlex.quote(str(venv))}",
                f"export OPMODEL_SKILL_DIR={shlex.quote(str(skills / 'ops-opmodel-toolkit'))}",
                "touch should-not-exist",
            ]
        ),
    )
    code, reports = check(tmp_path, "--tool", "pi")
    assert code == 0 and reports["pi"]["opmodel"]["version"] == "1.2.3"
    assert not (tmp_path / "should-not-exist").exists()
    assets.unlink()
    code, reports = check(tmp_path, "--tool", "pi")
    assert code == 0 and reports["pi"]["opmodel"]["status"] == "optional_unavailable"
