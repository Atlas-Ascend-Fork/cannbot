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
"""安装器集成测试用的不联网沙箱。

伪造 init.sh 需要的最小仓库布局：

    <repo>/plugins-community/tilelang2ascendc-ops-generator/   插件源码副本（不含 asc-devkit、tests、模板）
    <repo>/vendor/cannbot-skills/ops/<skill>/SKILL.md          每个依赖 skill 一个占位目录

插件副本里的 asc-devkit 是一个没有任何提交的 git 仓库：安装器既不会联网 clone，也不会
误操作外层仓库。
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))

from runtime import BASH, GIT  # noqa: E402


PLUGIN_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_NAME = PLUGIN_ROOT.name
PLUGIN_REL = Path("plugins-community") / PLUGIN_NAME
VENDOR_REL = Path("vendor") / "cannbot-skills"
_COPY_IGNORE = shutil.ignore_patterns(
    "asc-devkit", "__pycache__", ".ruff_cache", "tests", "templates", "*.pyc"
)
# 运行 init.sh 时需要隔离的宿主环境变量
_HOST_ENV = (
    "DSH_HOME",
    "PROJECT_ROOT",
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_PLUGIN_ROOT",
    "CANNBOT_PROJECT_ROOT",
)


def declared_skills():
    """与 init.sh 相同的规则：AGENTS.md 与 agents/*.md frontmatter 的 skills 并集，去掉 triton。"""
    skills = set()
    for path in [
        PLUGIN_ROOT / "AGENTS.md",
        *sorted((PLUGIN_ROOT / "agents").glob("*.md")),
    ]:
        match = re.match(
            r"^---\n(.*?)\n---", path.read_text(encoding="utf-8"), re.DOTALL
        )
        block = re.search(
            r"^skills:\n((?:\s+-\s+.+\n?)*)", match.group(1), re.MULTILINE
        )
        skills.update(re.findall(r"^\s+-\s+(.+)$", block.group(0), re.MULTILINE))
    return sorted(
        skill for skill in skills if not re.search(r"triton", skill, re.IGNORECASE)
    )


def plugin_copy(repo):
    return Path(repo) / PLUGIN_REL


def init_script(repo):
    return plugin_copy(repo) / "init.sh"


def build_repo(root):
    """在 <root>/repo 下伪造仓库布局，返回仓库根。"""
    repo = Path(root) / "repo"
    plugin = repo / PLUGIN_REL
    shutil.copytree(PLUGIN_ROOT, plugin, ignore=_COPY_IGNORE)
    # 模板目录不拷贝（体积大），只补上渲染后会被引用到的文件
    for relative in ("templates/design-template.md", "templates/archive_tasks/.keep"):
        placeholder = plugin / "workflows" / relative
        placeholder.parent.mkdir(parents=True, exist_ok=True)
        placeholder.touch()
    # 空的 git 仓库占位：Step 4 的 checkout / pull 都在本地失败并被安装器降级为告警
    devkit = plugin / "asc-devkit"
    devkit.mkdir()
    subprocess.run([GIT, "init", "-q", str(devkit)], check=True)
    for skill in declared_skills():
        if (plugin / "skills" / skill).is_dir():
            continue
        skill_dir = repo / VENDOR_REL / "ops" / skill
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: installer test placeholder\n---\n",
            encoding="utf-8",
        )
    return repo


def make_project(root, name="proj"):
    """独立的 git 工程：Codex/DSH 的项目根按 .git 祖先推导，不能落到外层仓库。"""
    project = Path(root) / name
    project.mkdir()
    subprocess.run([GIT, "init", "-q", str(project)], check=True)
    return project


def _is_host_variable(name):
    """宿主（外层工程或正在运行的 agent）注入的变量，不能带进沙箱。"""
    if name in _HOST_ENV:
        return True
    return name.startswith("CANNBOT_") or name.lower().endswith("_proxy")


def isolated_env(home):
    """沙箱的环境变量：去掉宿主注入的变量，断网，并把 HOME 指向沙箱。"""
    env = {}
    for name, value in os.environ.items():
        if not _is_host_variable(name):
            env[name] = value
    env.update(
        HOME=str(home),
        GIT_OPTIONAL_LOCKS="0",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_SYSTEM=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    return env


def run(repo, *args, home, cwd=None):
    """执行沙箱里的 init.sh，返回 CompletedProcess。断网、隔离 HOME 和宿主注入的变量。"""
    return subprocess.run(
        [BASH, str(init_script(repo)), *args],
        cwd=str(cwd or repo),
        env=isolated_env(home),
        capture_output=True,
        text=True,
        timeout=180,
        shell=False,
    )
