#!/usr/bin/env python3
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------

"""Prepare installed direct-invoke inputs for the unchanged DSH native scheduler."""

import argparse
import json
from pathlib import Path
import sys

from workspace import (RESULT_LOGGER, installed_bindings, load_context, phase_identity, prepare_phase,
                       read_json, validate_graph_context, verify_assets)


def validate_installation(work, context):
    candidates = (parent / ".cannbot/ops-direct-invoke.json" for parent in work.parents)
    config_path = next((path for path in candidates if path.is_file()), None)
    if config_path is None or str(config_path.parent.parent) != context["project_root"]:
        raise ValueError("Invalid direct-invoke installation: round belongs to another project")
    project = config_path.parent.parent
    config = read_json(config_path)
    assets = project / ".cannbot/plugins/ops-direct-invoke"
    if (config.get("tool") != "dsh" or config.get("asset_root") != str(assets)
            or config.get("external_skills_root") != str(assets / "external-skills")):
        raise ValueError("Invalid direct-invoke installation")
    registry = read_json(project / ".dsh/cannbot-plugin.json")
    plugins = (item for item in registry["plugins"] if item.get("plugin") == "ops-direct-invoke")
    if not any((project / item.get("assets", "")).resolve() == assets.resolve() for item in plugins):
        raise ValueError("Invalid direct-invoke installation: plugin is not registered")
    selection = context["selection"]
    bindings, extra = installed_bindings(config, selection["language"], selection["engineering"])
    keys = ("plugin_root", "external_skills_root", "skills",
            "performance_root", "performance_alias", "performance_skills")
    if any(context.get(key) != bindings.get(key) for key in keys) or context["assets"]["extra"] != extra:
        raise ValueError("context differs from the installed workflow bindings")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--yaml", type=Path)
    args = parser.parse_args()
    work = args.work_dir.resolve(strict=True)
    context = load_context(work, verify=False)
    if context["provider"] != "dsh":
        raise ValueError("provider differs from this run's initialized client")
    validate_installation(work, context)
    if args.yaml:
        verify_assets(context)
        validate_graph_context(args.yaml, work, context)
        RESULT_LOGGER.info("{}")
        return
    request = json.load(sys.stdin)
    if Path(request["workDir"]).resolve() != work:
        raise ValueError("node belongs to another workflow")
    prepared = prepare_phase({"task_id": request["taskId"], "agent": request["role"],
                              "_phase": request["phase"], "prompt": request["prompt"]}, work, context)
    cwd = Path(prepared["cwd"]).resolve(strict=True)
    if cwd not in {Path(entry).resolve() for entry in prepared["cwd_allowlist"]}:
        raise ValueError("Phase cwd must be prepared by this workflow")
    identity = Path(prepared["identity"]).resolve(strict=True)
    expected = phase_identity(context, prepared["role"], prepared["skills"])
    if (identity != expected.resolve(strict=True)
            or (cwd / "AGENTS.md").resolve(strict=True) != identity):
        raise ValueError("Invalid phase identity location")
    prompt = ("Execute one Python-scheduled workflow node using the DSH agent loop.\n"
              f"Phase identity: {identity}\nSelected Skills: {json.dumps(prepared['skills'])}\n"
              f"Role instructions (frontmatter is metadata):\n{identity.read_text(encoding='utf-8')}\n\n"
              "Follow the task's verdict callback instructions. "
              "Python owns dependencies, retries, approvals and status updates.\n"
              + prepared["prompt"])
    RESULT_LOGGER.info("%s", json.dumps({"cwd": str(cwd), "prompt": prompt}, ensure_ascii=False))


if __name__ == "__main__":
    main()
