#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Check an existing project installation without provisioning any dependencies."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path


PLUGIN = "ops-perf-optimize"
WORKFLOW = "ops-perf-optimize-workflow"
CHECKER = "ops-perf-install-check"
TOOLKIT = "ops-opmodel-toolkit"
CONFIG_DIRS = {
    "opencode": (".opencode",),
    "claude": (".claude",),
    "codex": (".codex",),
    "dsh": (".dsh",),
    "pi": (".pi",),
    "hermes": (".hermes",),
    "trae": (".traecli", ".marscode", ".trae", ".trae-cn"),
    "codearts": (".codeartsdoer",),
}
PORTABLE_SKILLS = Path(".agents/skills")
CORE_SKILLS = {
    WORKFLOW,
    TOOLKIT,
    "ops-perf-baseline-evaluate",
    "ops-perf-analysis",
    "ops-perf-implementation",
    "ops-perf-postprocess",
    "ops-perf-acceptance-criteria",
    "ops-profiling-report",
}
SKILL_FILES = (
    f"{WORKFLOW}/references/workflow-contract.md",
    f"{WORKFLOW}/scripts/workflow_state.py",
    f"{WORKFLOW}/workflows/task-prompts.md",
)
RESULT_LOGGER = logging.getLogger(__name__ + ".result")
RESULT_LOGGER.propagate = False
RESULT_LOGGER.setLevel(logging.INFO)
RESULT_HANDLER = logging.StreamHandler(sys.stdout)
RESULT_HANDLER.setFormatter(logging.Formatter("%(message)s"))
RESULT_LOGGER.addHandler(RESULT_HANDLER)


def read_text(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def read_object(path):
    try:
        data = json.loads(read_text(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def find_record(target, tool):
    candidates = [target / directory for directory in CONFIG_DIRS[tool]]
    for config in candidates:
        registry = config / "cannbot-plugin.json"
        plugins = read_object(registry).get("plugins")
        if not isinstance(plugins, list):
            continue
        for entry in plugins:
            if (
                isinstance(entry, dict)
                and entry.get("plugin") == PLUGIN
                and entry.get("tool") in (None, tool)
            ):
                return config, entry
    default = target / ".trae" if tool == "trae" else candidates[0]
    return next((config for config in candidates if config.is_dir()), default), {}


def skill_roots(target, tool, config):
    portable = target / PORTABLE_SKILLS
    native = config / "skills"
    if tool in ("opencode", "codex"):
        return portable, native
    if tool in ("pi", "hermes"):
        return native, portable
    return (native,)


def frontmatter_name_matches(text, name):
    frontmatter = re.match(r"\A---\n(.*?)^---[ \t]*$", text, re.S | re.M)
    field = (
        re.search(r"^name:[ \t]*(.+)$", frontmatter[1], re.M) if frontmatter else None
    )
    return bool(field and field[1].strip().strip("'\"") == name)


def skill_name_matches(path, name):
    return frontmatter_name_matches(read_text(path), name)


def source_inventory():
    # Source installs link back to the checkout. A native bundle may carry
    # its assembled manifest beside the Skill even without a project registry.
    plugin = Path(__file__).resolve().parents[3]
    manifest = read_object(plugin / ".claude-plugin/plugin.json")
    if manifest.get("name") != PLUGIN:
        return set()
    if isinstance(manifest.get("skills"), list):
        return {
            Path(entry).name for entry in manifest["skills"] if isinstance(entry, str)
        }
    sources = read_object(plugin / "plugin-sources.json").get("skills")
    if isinstance(sources, list):
        return {Path(entry).name for entry in sources if isinstance(entry, str)} | {
            path.parent.name for path in (plugin / "skills").glob("*/SKILL.md")
        }
    return set()


def registered_inventory(target, roots, entries):
    paths = [
        target / entry
        for entry in entries
        if isinstance(entry, str) and not Path(entry).is_absolute()
    ]
    parents = {path.parent for path in paths}
    root = next((candidate for candidate in roots if parents == {candidate}), None)
    if (
        root is None
        or len(paths) != len(entries)
        or any(path.name == ".." for path in paths)
    ):
        raise ValueError("安装记录中的 Skills 路径与客户端目录不符")
    return root, {path.name for path in paths}


def check_skills(target, tool, config, record):
    roots = skill_roots(target, tool, config)
    registered = record.get("skills")
    if isinstance(registered, list) and registered:
        try:
            root, inventory = registered_inventory(target, roots, registered)
        except ValueError as error:
            return {"status": "invalid", "path": str(roots[0]), "detail": str(error)}
        source = "安装记录"
    else:
        root = next(
            (
                candidate
                for candidate in roots
                if (candidate / WORKFLOW / "SKILL.md").is_file()
            ),
            roots[0],
        )
        inventory = source_inventory()
        source = "插件清单"
    required_files = SKILL_FILES
    if CHECKER in inventory:
        required_files += (f"{CHECKER}/scripts/check_installation.py",)
    expected = CORE_SKILLS | inventory
    skill_files = {root / name / "SKILL.md": name for name in sorted(expected)}
    invalid = [
        str(path)
        for path, name in skill_files.items()
        if not skill_name_matches(path, name)
    ]
    invalid.extend(
        str(root / path) for path in required_files if not (root / path).is_file()
    )
    status = "incomplete" if invalid else "ok" if inventory else "unverified"
    return {
        "status": status,
        "path": str(root),
        "inventory": source if inventory else "核心 Skills，缺少完整清单",
        "expected_skills": len(expected),
        "missing_or_invalid": invalid,
    }


def agent_file(config, tool):
    extension = "toml" if tool == "codex" else "md"
    return config / "agents" / f"perf-optimize.{extension}"


def check_agent(target, config, tool):
    instructions = target / ("CLAUDE.md" if tool == "claude" else "AGENTS.md")
    start, end = f"<!-- cannbot:{PLUGIN}:start -->", f"<!-- cannbot:{PLUGIN}:end -->"
    body = read_text(instructions)
    if start in body or end in body:
        _, _, managed = body.partition(start)
        block, closed, _ = managed.partition(end)
        body = block if closed else ""
    agent = agent_file(config, tool)
    agent_body = read_text(agent)
    instructions_ok = WORKFLOW in body
    if tool == "codex":
        name_ok = bool(
            re.search(
                r'^name[ \t]*=[ \t]*["\']perf-optimize["\'][ \t]*$', agent_body, re.M
            )
        )
    else:
        name_ok = frontmatter_name_matches(agent_body, "perf-optimize")
    agent_ok = name_ok and WORKFLOW in agent_body
    return {
        "status": "ok" if instructions_ok and agent_ok else "incomplete",
        "instructions": {"path": str(instructions), "ok": instructions_ok},
        "agent": {"path": str(agent), "ok": agent_ok},
    }


def read_env(path, *keys):
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        tokens = shlex.split(line, comments=True)
        if tokens and tokens[0] == "export":
            tokens = tokens[1:]
        for token in tokens:
            key, separator, value = token.partition("=")
            if not separator:
                break
            if key in keys:
                values[key] = value
    return values


def probe(command, target, **env):
    result = subprocess.run(
        command,
        cwd=target,
        env={**os.environ, **env, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or "未返回诊断信息"
        raise ValueError(
            f"{Path(command[0]).name} 退出码 {result.returncode}，{message[-500:]}"
        )
    return result.stdout.strip()


def same_file(installed, checkout):
    try:
        return installed.samefile(checkout)
    except OSError:
        return False


def missing_knowledge_links(target, tool, root):
    checkout = root / PORTABLE_SKILLS
    portable = target / PORTABLE_SKILLS
    visible = target / {
        "claude": ".claude/skills",
        "dsh": ".dsh/skills",
        "trae": ".trae/skills",
    }.get(tool, PORTABLE_SKILLS)
    names = ["knowledge-query", "ascendc-api-knowledge-query"]
    if (checkout / "runtime-api-knowledge-query/SKILL.md").is_file():
        names.append("runtime-api-knowledge-query")
    missing = []
    for directory in dict.fromkeys((portable, visible)):
        for name in names:
            installed = directory / name / "SKILL.md"
            if not same_file(installed, checkout / name / "SKILL.md"):
                missing.append(str(installed))
    return missing


def discover_knowledge_cards(target, root, profile):
    query = target / PORTABLE_SKILLS / "knowledge-query/scripts/knowledge_query.py"
    data = json.loads(
        probe(
            [sys.executable, "-B", str(query), "discover", "--json"],
            target,
            CANNBOT_KNOWLEDGE_ROOT=str(root),
            CANNBOT_KNOWLEDGE_PROFILE=profile,
        )
    )
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != "knowledge-discovery.v1"
    ):
        raise ValueError("discover 返回的知识库状态格式无效")
    reported_root = data.get("root")
    if not isinstance(reported_root, str) or not Path(reported_root).is_absolute():
        raise ValueError("discover 返回的知识库根目录无效")
    if not same_file(Path(reported_root), root):
        raise ValueError("discover 返回的知识库根目录与项目配置不符")
    cards = data.get("cards")
    if type(cards) is not int or cards < 0:
        raise ValueError("discover 返回的卡片数量无效")
    return cards


def check_knowledge(target, tool):
    env_path = target / ".cannbot/knowledge.env"
    if not env_path.exists():
        return {
            "status": "missing",
            "path": str(env_path),
            "detail": "缺少项目知识库配置",
        }
    try:
        config = read_env(
            env_path, "CANNBOT_KNOWLEDGE_ROOT", "CANNBOT_KNOWLEDGE_PROFILE"
        )
        root = Path(config.get("CANNBOT_KNOWLEDGE_ROOT", ""))
        profile = config.get("CANNBOT_KNOWLEDGE_PROFILE") or "consumer"
        if not root.is_absolute() or profile not in {"consumer", "contributor"}:
            raise ValueError("知识库根目录或 profile 无效")
        missing = missing_knowledge_links(target, tool, root)
        if missing:
            return {
                "status": "incomplete",
                "path": str(root),
                "missing_or_invalid": missing,
            }
        cards = discover_knowledge_cards(target, root, profile)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {"status": "invalid", "path": str(env_path), "detail": str(error)}
    return {
        "status": "ok",
        "path": str(root),
        "profile": profile,
        "cards": cards,
    }


def check_opmodel(target):
    env_path = target / ".cannbot/opmodel.env"
    if not env_path.exists():
        return {
            "status": "optional_missing",
            "path": str(env_path),
            "detail": "未配置可选 OpModel 运行时",
        }
    try:
        config = read_env(
            env_path, "OPMODEL_PYTHON", "OPMODEL_VENV", "OPMODEL_SKILL_DIR"
        )
        if not all(
            config.get(key)
            for key in ("OPMODEL_PYTHON", "OPMODEL_VENV", "OPMODEL_SKILL_DIR")
        ):
            raise ValueError("OpModel 的解释器、虚拟环境或 Skill 路径未配置")
        python = target / config["OPMODEL_PYTHON"]
        venv = target / config["OPMODEL_VENV"]
        toolkit = target / config["OPMODEL_SKILL_DIR"]
        if python.parent != venv / "bin" or not skill_name_matches(
            toolkit / "SKILL.md", TOOLKIT
        ):
            raise ValueError("OpModel 的解释器或 Skill 路径无效")
        version = probe(
            [
                str(python),
                "-I",
                "-B",
                "-c",
                'import accel_model; from importlib.metadata import version; print(version("opmodel"))',
            ],
            target,
        )
        if not version:
            raise ValueError("OpModel 运行时未返回版本")
        probe([str(venv / "bin/opmodel-assets"), "list"], target)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return {
            "status": "optional_unavailable",
            "path": str(env_path),
            "detail": str(error),
        }
    return {
        "status": "ok",
        "path": str(env_path),
        "python": str(python),
        "version": version,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--target",
        type=Path,
        default=Path.cwd(),
        help="installation target project root",
    )
    parser.add_argument(
        "--tool", choices=[*CONFIG_DIRS, "claudecode"], help="client to verify"
    )
    args = parser.parse_args()
    target = args.target.resolve()
    if not target.is_dir():
        parser.error(f"项目目录不存在 {target}")
    tool = "claude" if args.tool == "claudecode" else args.tool
    reports = {}
    for client in [tool] if tool else CONFIG_DIRS:
        config, record = find_record(target, client)
        if not tool and not record and not agent_file(config, client).is_file():
            continue
        checks = {
            "skills": check_skills(target, client, config, record),
            "agent": check_agent(target, config, client),
            "knowledge": check_knowledge(target, client),
        }
        complete = all(check["status"] == "ok" for check in checks.values())
        reports[client] = {"complete": complete, **checks}
    report = {"target": str(target), "clients": reports}
    if reports:
        opmodel = check_opmodel(target)
        for client_report in reports.values():
            client_report["opmodel"] = opmodel
    else:
        report["detail"] = "未能识别客户端，请用 --tool 指定要验证的客户端"
    RESULT_LOGGER.info("%s", json.dumps(report, indent=2, ensure_ascii=False))
    return (
        0 if reports and all(client["complete"] for client in reports.values()) else 1
    )


if __name__ == "__main__":
    sys.exit(main())
