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

"""Prepare one harness phase's Agent workspace against the installed asset root."""

import argparse
import fcntl
import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import shlex
import shutil
import stat
import sys
import tempfile
import yaml

from assemble_workflow import context_path, load_yaml, validate_context

# Keep machine-readable responses separate from diagnostic logs.
RESULT_LOGGER = logging.getLogger(__name__ + ".result")
RESULT_LOGGER.setLevel(logging.INFO)
RESULT_LOGGER.propagate = False
_RESULT_HANDLER = logging.StreamHandler(sys.stdout)
_RESULT_HANDLER.setFormatter(logging.Formatter("%(message)s"))
RESULT_LOGGER.addHandler(_RESULT_HANDLER)

# The initialization config is written by the installer and keeps its own version.
INIT_SCHEMA = 1
# The per-run context is owned by this tool; bump it when the layout changes.
CONTEXT_SCHEMA = 3
# Derived read-only working views; the harness excludes them from snapshots.
SANDBOX_DIR = "sandbox"
VERIFY_SANDBOX_DIR = "sandbox.verify"
CONFIRMED_INPUTS = ("需求分析.md", "环境信息.md")

PREFIX = "ops-direct-invoke-"
LANGUAGE_SPEC_SKILLS = {
    "ascendc": "ops-spec-gen",
    "dsl": "cannbot-dsl-spec-gen",
}
SKILL_DIRS = {"codex": ".agents/skills", "opencode": ".agents/skills",
              "cannbot": ".agents/skills", "claude": ".claude/skills",
              "dsh": ".dsh/skills", "pi": ".pi/skills", "trae": ".trae/skills",
              "trae-cn": ".trae-cn/skills", "codearts": ".codeartsdoer/skills",
              "hermes": ".hermes/skills"}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"refusing to replace a symlink: {path}")
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
        except BaseException:
            temporary.unlink()
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def metadata(directory):
    text = (Path(directory) / "SKILL.md").read_text(encoding="utf-8")
    match = re.match(r"\A---\s*\n(.*?)\n---(?:\n|$)", text, re.S)
    data = yaml.safe_load(match.group(1)) if match else None
    if not isinstance(data, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(data.get("name", ""))):
        raise ValueError(f"invalid Skill metadata: {directory}")
    return data


def install_digest(asset_root, external_root, extra=(), *, file_cache=None):
    """Hash installed inputs, including linked targets, once per distinct real path per scan."""
    cache = {}
    visiting = set()
    if file_cache is None:
        file_cache = {}

    def content(path):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            target = path.readlink()
            # resolve(strict=True) also rejects cyclic and dangling links.
            return hashlib.sha256(b"link\0" + os.fsencode(target) + b"\0" + content(path.resolve(strict=True))).digest()
        if path in cache:
            return cache[path]
        if path in visiting:
            raise ValueError(f"cyclic asset link: {path}")
        h = hashlib.sha256()
        if stat.S_ISDIR(info.st_mode):
            h.update(b"directory\0")
            visiting.add(path)
            for child in sorted(path.iterdir()):
                if child.name in {".git", "__pycache__"} or child.suffix == ".pyc":
                    continue
                h.update(os.fsencode(child.name) + b"\0" + content(child))
            visiting.remove(path)
        else:
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"unsupported installed asset type: {path}")
            key = str(path)
            stamp = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
            previous = file_cache.get(key)
            if previous and previous[0] == stamp:
                cache[path] = bytes.fromhex(previous[1])
                return cache[path]
            h.update(b"file\0")
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    h.update(chunk)
            file_cache[key] = [stamp, h.hexdigest()]
        cache[path] = h.digest()
        return cache[path]

    result = hashlib.sha256()
    for root in sorted(set(map(Path, [asset_root, external_root, *extra]))):
        result.update(os.fsencode(root) + b"\0" + content(root))
    return result.hexdigest()


def verify_assets(context):
    assets = context["assets"]
    cache = Path(context["session_dir"]) / "asset-files.json"
    fingerprints = read_json(cache) if cache.is_file() else {}
    actual = install_digest(context["plugin_root"], context["external_skills_root"], assets["extra"],
                            file_cache=fingerprints)
    if actual != assets["digest"]:
        raise ValueError("assets changed since this session was created; start a new session")


def copy_resources(source, destination):
    # Dereference links so a materialized copy never follows a later source update.
    shutil.copytree(source, destination, symlinks=False,
                    ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))


def relocate_text(root, roots, new):
    """Relocate installer-generated absolute references in a private frozen copy."""
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if b"\0" in stream.read(8192):
                continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeError:
            continue
        updated = text
        for old in roots:
            updated = updated.replace(old, new)
        if updated != text:
            path.write_text(updated, encoding="utf-8")


def select_custom(root, config, language, engineering):
    root = Path(root) / "skills/custom-skills"
    platform, repo = config["platform"], config["repo"]
    if platform not in {"ascend", "kirin"} or repo not in {"cannbench", "common"}:
        raise ValueError("unsupported repository or platform")
    if repo == "cannbench" and platform != "ascend":
        raise ValueError("cannbench supports Ascend only; Kirin uses the kirin-common repository guide")
    languages = read_json(root / "env-check" / platform / "platform.json")["languages"]
    if language not in languages:
        raise ValueError(f"{platform} does not support language {language}")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", engineering):
        raise ValueError("invalid engineering selection")
    support = read_json(root / "engineering" / engineering / "support.json")
    if platform not in support["platforms"] or language not in support["languages"]:
        raise ValueError(f"engineering {engineering} does not support {platform}/{language}")
    selected = {"requirement": root / "requirement" / platform,
                "repo-guide": root / "repo-guide" / ("kirin-common" if platform == "kirin" else repo),
                "env-check": root / "env-check" / platform / language,
                "doc-templates": root / "doc-templates" / platform / language,
                "engineering": root / "engineering" / engineering}
    if platform == "kirin":
        # Kirin runs performance analysis on the built-in perf Skills instead of
        # the performance plugin; baseline is collected before analysis.
        selected["kirin-perf-baseline-evaluate"] = root / "kirin-perf-baseline-evaluate"
        selected["kirin-perf-analysis"] = root / "kirin-perf-analysis"
    for name, source in selected.items():
        if metadata(source)["name"] != PREFIX + name:
            raise ValueError(f"Skill name mismatch: {source}")
    return selected


def skill_closure(names, available):
    if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
        raise ValueError("phase skills must be a list of Skill names")
    selected, visiting = {}, set()

    def visit(name):
        if name in visiting:
            raise ValueError(f"cyclic Skill dependency: {name}")
        if name in selected:
            return
        if name not in available:
            raise ValueError(f"required Skill is not available in this selection: {name}")
        visiting.add(name)
        source = Path(available[name])
        data = metadata(source)
        if data["name"] != name:
            raise ValueError(f"registered Skill name mismatch: {source}")
        required = (data.get("metadata") or {}).get("required_skills", [])
        if not isinstance(required, list) or any(not isinstance(n, str) for n in required):
            raise ValueError(f"invalid required_skills: {source}")
        for dependency in required:
            visit(dependency)
        visiting.remove(name)
        selected[name] = source

    for name in names:
        visit(name)
    return selected


def phase_skills(declaration, selection):
    names = declaration.get("skills")
    if not isinstance(names, list):
        raise ValueError("phase has no declared skill set")
    names = list(names)
    variants = declaration.get("skills_by_platform")
    if variants is not None:
        platform = selection["platform"]
        if not isinstance(variants, dict) or platform not in variants:
            raise ValueError(f"task does not support platform {platform}")
        if not isinstance(variants[platform], list):
            raise ValueError("platform skills must be a list")
        names.extend(variants[platform])
    return names


def register_snapshot_skills(source, external, selected, overrides, language=None):
    """Resolve every selectable Skill to its installed location under the asset root."""
    available = {PREFIX + name: str(source / path.relative_to(source))
                 for name, path in selected.items()}
    for name, override in overrides.items():
        if name not in {PREFIX + "requirement", PREFIX + "repo-guide"}:
            raise ValueError(f"unsupported Skill override: {name}")
        if metadata(override)["name"] != name:
            raise ValueError(f"override name mismatch: {name}")
        # Overrides live outside the asset root; the installer registers their
        # installed copy, so resolve through the recorded path when present.
        available[name] = str(Path(override))
    disallowed_spec = {
        skill_name
        for lang, skill_name in LANGUAGE_SPEC_SKILLS.items()
        if language is not None and lang != language
    }
    for path in sorted(Path(external).iterdir()):
        if not (path / "SKILL.md").is_file():
            continue
        name = metadata(path)["name"]
        if name in disallowed_spec:
            continue
        if name in available:
            raise ValueError(f"duplicate Skill name: {name}")
        available[name] = str(path)
    return available


def register_performance_skills(performance, registry):
    perf_registry = read_json(Path(performance) / registry)
    perf_skills = {}
    for record in perf_registry.get("plugins", []):
        if record.get("plugin") != "ops-perf-optimize":
            continue
        for relative in record.get("skills", []):
            path = Path(performance) / relative
            if Path(relative).is_absolute() or ".." in Path(relative).parts:
                raise ValueError("performance Skill path escapes installed workspace")
            name = metadata(path)["name"]
            perf_skills[name] = str(path)
        # The knowledge installer publishes these separately from plugin Skills.
        # Bind them only to delegated phases, where auto-discovery is not reliable.
        if record.get("tool") in {"pi", "hermes"} and record.get("knowledgeIndex") == "ready":
            for name in ("knowledge-query", "ascendc-api-knowledge-query"):
                perf_skills.setdefault(name, str(performance / ".agents/skills" / name))
    if "ops-perf-optimize-workflow" not in perf_skills:
        raise ValueError("performance workflow is not completely installed")
    return perf_skills


def mount_performance_assets(config, performance, available):
    """Publish the performance plugin's selectable Skills from its installed root."""
    registry = Path(config["performance_registry"]).resolve(strict=True).relative_to(performance)
    perf_skills = register_performance_skills(performance, registry)
    # Only the public entry is selectable by an outer task. Its complete
    # installation is mounted when that task executes the delegated workflow.
    available["ops-perf-optimize-workflow"] = perf_skills["ops-perf-optimize-workflow"]
    if "ops-theoretical-performance-estimation" in perf_skills:
        available.setdefault(
            "ops-theoretical-performance-estimation",
            perf_skills["ops-theoretical-performance-estimation"],
        )
    return perf_skills


def validate_preparation(config, work, task, provider):
    if config.get("schema_version") != 1:
        raise ValueError("unsupported initialization configuration; run init first")
    if not task.strip():
        raise ValueError("task must describe the confirmed task kind")
    provider = provider or config["tool"]
    if provider not in SKILL_DIRS:
        raise ValueError(f"unsupported client: {provider}")
    if provider != config["tool"]:
        raise ValueError(f"client {provider} differs from initialized client {config['tool']}; "
                         "run init with the target client first")
    if any(os.path.lexists(work / name) for name in ["context.json", ".workflow/status.json"]):
        raise ValueError("run already exists; resume its context or choose a new directory")
    return provider


def check_session(session_dir, op):
    """A session belongs to one operator; further rounds append workflows to it."""
    session_dir = Path(session_dir)
    record = session_dir / "session.json"
    if not record.exists():
        return None
    data = read_json(record)
    if data.get("op") != op:
        raise ValueError(
            f"session directory {session_dir} already belongs to operator {data.get('op')!r}; "
            "choose another session name or confirm with the user")
    return data


def write_session(session_dir, record, op, number, context):
    """Called with the session lock held. A pending ledger entry can be retried."""
    if not record:
        record = {"op": op, "created_at": context["created_at"], "assets": context["assets"], "workflows": []}
    for prior in record["workflows"]:
        if prior["work_dir"] == context["work_dir"]:
            if prior["task"] != context["selection"]["task"]:
                raise ValueError("unfinished round has a different task; use a new work directory")
            return
    record["workflows"].append({"number": number, "work_dir": context["work_dir"],
                                "task": context["selection"]["task"], "status": "created",
                                "created_at": context["created_at"]})
    write_json(session_dir / "session.json", record)


def validate_code_dir(config, work, engineering, code_dir):
    """Reject a code directory that contradicts the selected engineering model.

    DSL work declares sources under the run directory (``impl/``, ``test/``); a
    direct-invoke project keeps its code in a real project directory. Either way
    the recorded path must resolve to a real directory, never to a symlink alias
    or a path inside the run directory when a project directory is expected.
    """
    if code_dir is None:
        if engineering != "cannbot-dsl":
            raise ValueError("provide a project --code-dir")
        code_dir = work
    code_dir = Path(code_dir).resolve()
    work = Path(work).resolve()
    if engineering == "cannbot-dsl" and code_dir != work:
        raise ValueError("cannbot-dsl requires --code-dir to be the workflow directory")
    if engineering != "cannbot-dsl" and code_dir.is_relative_to(work):
        raise ValueError("this engineering model needs a real project directory for --code-dir")
    return code_dir


def bind_pm_skills(available, work):
    # PM reads these flat entries before scheduling; separate runs may choose different languages.
    pm_root = Path(work) / ".workflow/pm-skills"
    owned_directory(pm_root)
    closure = skill_closure([PREFIX + "env-check", PREFIX + "engineering"], available)
    for name, path in closure.items():
        link(path, pm_root / name)
    return pm_root


def prepare(config_path, work, language, task, engineering, code_dir, provider=None, session_dir=None, op=None):
    config = read_json(config_path)
    if work is None and session_dir is None:
        raise ValueError("provide --work-dir or --session-dir")
    session = Path(session_dir).resolve() if session_dir else Path(work).resolve().parent
    if work is not None and Path(work).resolve().parent != session:
        raise ValueError("work directory must be directly inside the session")
    session.mkdir(parents=True, exist_ok=True)
    with (session / ".session.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pending = session / ".pending-round.json"
        if pending.exists():
            finish_round(session, read_json(pending))
        op = op if op is not None else task
        if not op.strip():
            raise ValueError("operator name must not be empty")
        record = check_session(session, op) or {}
        rounds = record.get("workflows", [])
        number = max((r["number"] for r in rounds), default=0) + 1
        if work is None:
            while (session / f"workflow{number}").exists():
                number += 1
            work = session / f"workflow{number}"
        work = Path(work).resolve()
        match = re.fullmatch(r"workflow([1-9][0-9]*)", work.name)
        if match:
            number = int(match[1])
        for previous in rounds:
            if previous["work_dir"] == str(work):
                number = previous["number"]
            elif previous["number"] == number:
                raise ValueError(f"workflow number {number} is already in use")
        provider = validate_preparation(config, work, task, provider)
        selection = {key: config[key] for key in ("repo", "platform", "chip", "preferences")}
        selection.update(language=language, task=task, engineering=engineering)
        return prepare_round(config_path, config, work, selection, code_dir, provider, session, op, number, record)


def installed_bindings(config, language, engineering):
    source = Path(config["asset_root"]).resolve(strict=True)
    selected = select_custom(source, config, language, engineering)
    external = Path(config["external_skills_root"]).resolve(strict=True)
    # Kirin initialization installs no performance plugin, so its config has no root.
    performance = (Path(config["performance_root"]).resolve(strict=True)
                   if config.get("performance_root") else None)
    overrides = config.get("skill_overrides", {})
    available = register_snapshot_skills(source, external, selected, overrides, language=language)
    perf_skills = {}
    if performance is not None:
        perf_skills = mount_performance_assets(config, performance, available)
    extra = list(overrides.values())
    if performance is not None:
        extra.extend([config["performance_registry"], str(performance / ".cannbot/plugins/ops-perf-optimize/AGENTS.md"),
                      *perf_skills.values()])

    bindings = {"plugin_root": str(source), "external_skills_root": str(external), "skills": available}
    if performance is not None:
        bindings.update(performance_root=str(performance), performance_skills=perf_skills)
        if config["performance_root"] != str(performance):
            bindings["performance_alias"] = config["performance_root"]
    return bindings, sorted(set(extra))


def prepare_round(config_path, config, work, selection, code_dir, provider, session, op, number, record):
    engineering = selection["engineering"]
    bindings, extra = installed_bindings(config, selection["language"], engineering)
    source = bindings["plugin_root"]
    external = bindings["external_skills_root"]
    code_dir = validate_code_dir(config, work, engineering, code_dir)
    cache = session / "asset-files.json"
    fingerprints = read_json(cache) if record and cache.is_file() else {}
    summary = install_digest(source, external, extra, file_cache=fingerprints)
    if record and record["assets"]["digest"] != summary:
        raise ValueError("assets changed since this session was created; start a new session")
    write_json(cache, fingerprints)
    pm_skills_root = bind_pm_skills(bindings["skills"], work)
    created_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    context = {"schema_version": CONTEXT_SCHEMA, "plugin": "ops-direct-invoke", "work_dir": str(work),
               "provider": provider, "created_at": created_at,
               "selection": selection,
               "code_dir": str(code_dir), "project_root": str(Path(config_path).resolve().parent.parent),
               "pm_skills_root": str(pm_skills_root), **bindings,
               "sources": {"plugin": source, "external-skills": external}}
    if "performance_root" in bindings:
        context["sources"]["performance"] = bindings["performance_root"]
    devkit = config.get("asc_devkit_dir") or os.environ.get("ASC_DEVKIT_DIR")
    if devkit and (Path(devkit) / "docs/zh/api").is_dir():
        context["asc_devkit_dir"] = str(Path(devkit).resolve(strict=True))
    shared = session / "deliverables"
    latest = shared / "latest"
    documents = shared / f"workflow{number}"
    documents.mkdir(parents=True, exist_ok=True)
    prior = latest if latest.is_dir() else shared
    for name in CONFIRMED_INPUTS:
        if (prior / name).is_file() and not (documents / name).exists():
            shutil.copyfile(prior / name, documents / name)
    context["session_dir"] = str(session)
    context["deliverables_dir"] = str(documents)
    context["assets"] = {"path": str(source), "external": str(external), "extra": extra,
                         "digest": summary, "generated_at": created_at}
    (work / ".workflow").mkdir(parents=True, exist_ok=True)
    pending = {"context": context, "op": op, "number": number}
    write_json(session / ".pending-round.json", pending)
    finish_round(session, pending)
    return context


def finish_round(session, pending):
    """Replay publication under the session lock after an interrupted prepare."""
    context, op, number = pending["context"], pending["op"], pending["number"]
    work = Path(context["work_dir"])
    shared = session / "deliverables"
    documents = shared / f"workflow{number}"
    if work.parent != session or context["deliverables_dir"] != str(documents):
        raise ValueError("pending round belongs to another session")
    record = check_session(session, op) or {}
    write_session(session, record, op, number, context)
    manifest = work / "context.json"
    if not manifest.exists():
        write_json(manifest, context)
    elif read_json(manifest) != context:
        raise ValueError("existing context differs from pending round")
    if number >= max((r["number"] for r in record.get("workflows", [])), default=0):
        with tempfile.TemporaryDirectory(dir=shared) as staging:
            pointer = Path(staging) / "latest"
            pointer.symlink_to(documents.name, target_is_directory=True)
            os.replace(pointer, shared / "latest")
    (session / ".pending-round.json").unlink()


def load_context(work, verify=True):
    work = Path(work).resolve()
    context_path_ = work / "context.json"
    if not context_path_.exists():
        raise ValueError(f"旧布局或未初始化的运行：缺少 {context_path_}；请新建 session")
    context = read_json(context_path_)
    if context.get("schema_version") != CONTEXT_SCHEMA:
        raise ValueError("旧布局，请新建 session（context schema 已升级）")
    if context.get("plugin") != "ops-direct-invoke" or context.get("work_dir") != str(work):
        raise ValueError("context belongs to another workflow; do not move an existing run")
    asset_root = Path(context["plugin_root"])
    if asset_root != Path(context["assets"]["path"]):
        raise ValueError("plugin root must be this session's asset root")
    session = work.parent
    if context["session_dir"] != str(session):
        raise ValueError("context belongs to another session")
    record = read_json(session / "session.json")
    if record["assets"]["digest"] != context["assets"]["digest"]:
        raise ValueError("context assets differ from this session")
    entry = next((r for r in record["workflows"] if r["work_dir"] == str(work)), None)
    if not entry or context["deliverables_dir"] != str(session / "deliverables" / f"workflow{entry['number']}"):
        raise ValueError("context belongs to another round")
    if verify:
        verify_assets(context)
    return context


def phase_identity(context, role, skills):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", role):
        raise ValueError(f"invalid role: {role}")
    identity = Path(context["plugin_root"]) / "agents" / (role + ".md")
    if role == "perf-optimize" and "ops-perf-optimize-workflow" in skills:
        identity = Path(context["performance_root"]) / ".cannbot/plugins/ops-perf-optimize/AGENTS.md"
    if not identity.is_file():
        raise ValueError(f"identity not in the installed assets: {role}")
    return identity


def validate_node_context(node, binding, task_id, sidecar, context, platforms):
    validate_context({"context": binding}, sidecar)
    for phase in ["execute", "verify"]:
        declaration = binding.get(phase, {})
        variants = declaration.get("skills_by_platform")
        if isinstance(variants, dict) and set(variants) - platforms:
            unknown = sorted(set(variants) - platforms)
            raise ValueError(f"unknown Skill platforms for {task_id}/{phase}: {unknown}")
        names = phase_skills(declaration, context["selection"])
        skills = skill_closure(names, context["skills"])
        role = node["executor" if phase == "execute" else "verifier"]
        phase_identity(context, role, skills)


def freeze_graph_inputs(path, workflow, graphs, confirmed, claude_session=None):
    manifest = {"workflow": str(Path(workflow).resolve()), "graphs": graphs,
                "confirmed_inputs": confirmed}
    if path.exists():
        previous = read_json(path)
        if previous["workflow"] != str(Path(workflow).resolve()):
            raise ValueError("resume must use the original workflow file")
        if confirmed != previous["confirmed_inputs"]:
            raise ValueError("confirmed round inputs changed; restore the originals or start a new round")
        for name, expected in previous["graphs"].items():
            if graphs.get(name) != expected:
                raise ValueError(f"frozen workflow changed or missing: {name}")
        if claude_session and "claude_model" in previous:
            manifest["claude_model"] = previous["claude_model"]
    elif claude_session and os.path.lexists(claude_session):
        # The console records the resolved model, including when the user chose the default.
        session = read_json(claude_session)
        model = session.get("model") if isinstance(session, dict) else None
        if not isinstance(model, str) or not re.fullmatch(r"(?!-)[^\s\x00-\x1f]{1,160}", model):
            raise ValueError("invalid or missing main Claude model in claude-session.json")
        manifest["claude_model"] = model
    write_json(path, manifest)


def confirm_round_inputs(manifest, deliverables, required_inputs):
    """Pin the first launch's documents under the inputs lock and hash that copy on every dispatch."""
    confirmed = manifest.parent / ".workflow/confirmed-inputs"
    if manifest.exists() and not confirmed.is_dir():
        raise ValueError("confirmed round inputs missing; restore the originals or start a new round")
    documents = confirmed if confirmed.is_dir() else deliverables
    present = [name for name in CONFIRMED_INPUTS if (documents / name).is_file()]
    missing = sorted(required_inputs.difference(present))
    if missing:
        raise ValueError(f"missing confirmed round inputs in {documents}: {', '.join(missing)}")
    if not confirmed.exists():
        with tempfile.TemporaryDirectory(dir=confirmed.parent) as staging:
            draft = Path(staging) / "inputs"
            draft.mkdir()
            for name in present:
                shutil.copyfile(documents / name, draft / name)
            os.rename(draft, confirmed)
    return {name: hashlib.sha256((confirmed / name).read_bytes()).hexdigest() for name in present}


def load_node_declarations(sidecar, nodes):
    if not sidecar.is_file():
        raise ValueError(f"workflow context file missing: {sidecar}; assemble the workflow first")
    declarations = load_yaml(sidecar)
    normal_ids = {node["id"] for node in nodes if node.get("task_type") != "subgraph"}
    if not isinstance(declarations, dict) or set(declarations) != normal_ids:
        raise ValueError(f"workflow context must declare every normal node: {sidecar}")
    return declarations


def validate_graph_context(workflow, work, context):
    """Validate capabilities before scheduling; freeze already materialized inputs."""
    work = Path(work).resolve()
    graphs, nodes, bindings, visiting = {}, {}, {}, set()
    required_inputs = set()
    platform_root = Path(context["plugin_root"]) / "skills/custom-skills/env-check"
    platforms = {path.parent.name for path in platform_root.glob("*/platform.json")}

    def visit_subgraph(node, task_id):
        child = (work / node["file"]).resolve()
        if not child.is_relative_to(work):
            raise ValueError(f"subgraph path escapes workflow: {child}")
        if child.exists():
            visit(child, task_id + "/")

    def visit(path, prefix=""):
        path = path.resolve(strict=True)
        if path in visiting:
            raise ValueError(f"recursive workflow file: {path}")
        visiting.add(path)
        data = load_yaml(path)
        sidecar = context_path(path)
        declarations = load_node_declarations(sidecar, data["nodes"])
        for source, parsed in ((path, data), (sidecar, declarations)):
            graphs[str(source)] = hashlib.sha256(source.read_bytes()).hexdigest()
            prompt_text = str(parsed)
            required_inputs.update(name for name in CONFIRMED_INPUTS if f"$ROUND_INPUTS_DIR/{name}" in prompt_text)
        for node in data["nodes"]:
            task_id = prefix + node["id"]
            if node.get("task_type") == "subgraph":
                visit_subgraph(node, task_id)
                continue
            nodes[task_id] = node
            bindings[task_id] = declarations[node["id"]]
            validate_node_context(node, bindings[task_id], task_id, sidecar, context, platforms)
        visiting.remove(path)
        return data.get("workflow")

    path = work / "run-inputs.json"
    lock_dir = work / ".workflow"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / "inputs.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        kind = visit(Path(workflow))
        for point in context["selection"]["preferences"].get("review_points", []):
            by_id = point in nodes and nodes[point].get("require_approval")
            by_prompt = any(isinstance(node.get("require_approval"), list)
                            and point in node["require_approval"] for node in nodes.values())
            if not by_id and not by_prompt:
                raise ValueError(f"requested review point is not bound to require_approval: {point}")
        hashes = confirm_round_inputs(path, Path(context["deliverables_dir"]), required_inputs)
        claude_session = None
        if kind == "op-dev" and context["selection"]["language"] == "dsl" and context["provider"] == "claude":
            claude_session = Path(context["project_root"]) / ".cannbot/claude-session.json"
        freeze_graph_inputs(path, workflow, graphs, hashes, claude_session)
    return bindings


def owned_directory(path):
    """Do not follow a user-created alias while constructing writable contexts."""
    path = Path(path).absolute()
    if path.resolve() != path:
        raise ValueError(f"phase directory must not traverse a symlink: {path}")
    path.mkdir(parents=True, exist_ok=True)


def link(source, destination):
    source, destination = Path(source), Path(destination)
    if destination.is_symlink() and destination.resolve() == source.resolve():
        return
    if os.path.lexists(destination):
        raise ValueError(f"refusing to replace phase workspace file: {destination}")
    owned_directory(destination.parent)
    destination.symlink_to(source)


def mount_performance_configuration(perf, cwd, roots):
    client_dirs = {Path(path).parts[0] for path in SKILL_DIRS.values()} | {".opencode", ".codex"}
    for path in perf.iterdir():
        if path.name not in client_dirs:
            continue
        # Configuration must stay phase-local; skills themselves remain frozen.
        destination = cwd / path.name
        if destination.is_symlink():
            raise ValueError(f"phase configuration must be a private directory: {destination}")
        if not destination.exists():
            shutil.copytree(path, destination, ignore=shutil.ignore_patterns("skills"))
            relocate_text(destination, roots, str(cwd))
        if (path / "skills").is_dir():
            for skill in (path / "skills").iterdir():
                link(skill, destination / "skills" / skill.name)


def mount_performance_state(perf, cwd, roots):
    # Generated configuration and runtime output are writable phase state;
    # installed dependencies and plugin resources continue to use the snapshot.
    state = cwd / ".cannbot"
    owned_directory(state)
    if not (perf / ".cannbot").is_dir():
        return
    for path in (perf / ".cannbot").iterdir():
        destination = state / path.name
        if path.name in {"plugins", "dependencies"}:
            link(path, destination)
            continue
        if os.path.lexists(destination):
            continue
        if path.is_dir():
            shutil.copytree(path, destination)
            relocate_text(destination, roots, str(cwd))
        else:
            shutil.copy2(path, destination)
            relocate_text(state, roots, str(cwd))


def mount_performance(context, cwd):
    # Mount the original isolated installation, including dependency hooks
    # and configuration. Its own internal scheduling remains a black box.
    perf = Path(context["performance_root"])
    # Installed configuration can refer to the symlink or its resolved target.
    roots = {str(perf), context.get("performance_alias", str(perf))}
    prefixes = sorted(roots, key=len, reverse=True)
    mount_performance_configuration(perf, cwd, prefixes)
    mount_performance_state(perf, cwd, prefixes)
    for path in perf.iterdir():
        if path.name not in {"AGENTS.md", "CLAUDE.md", ".cannbot"} and not os.path.lexists(cwd / path.name):
            link(path, cwd / path.name)


def link_phase_skills(cwd, skills, provider, identity, role):
    skill_dir = cwd / SKILL_DIRS[provider]
    for skill_name, source in skills.items():
        destination = skill_dir / skill_name
        link(source, destination)
    if provider == "claude":
        link(identity, cwd / "CLAUDE.md")
    if provider in {"opencode", "cannbot", "claude"}:
        client_dir = ".claude" if provider == "claude" else ".opencode"
        agent_file = cwd / client_dir / "agents" / (role + ".md")
        if not agent_file.exists():
            link(identity, agent_file)
    return skill_dir


def task_directory_name(task_id: str) -> str:
    """Flatten a task id into one path-safe directory name.

    Subgraph children are materialized as ``parent/child``. Clients such as
    opencode percent-decode ``PWD`` when they create a session, so escapes like
    ``%2F`` must not appear in the directory name; flatten with the same ``__``
    separator the harness already uses for report file names.
    """
    return task_id.replace("~", "~~").replace("_", "~u").replace("/", "__")


def sandbox_links(context, skills):
    """Describe the read-only working view: project code root plus this phase's Skills."""
    links = [("code", Path(context["code_dir"]))]
    skill_root = SKILL_DIRS[context["provider"]]
    for name, path in sorted(skills.items()):
        links.append((f"{skill_root}/{name}", Path(path)))
    return links


def publish_view(destination, links):
    """Build a derived view in a temporary directory and publish it atomically.

    ``os.replace`` cannot move a directory onto an existing non-empty one, so
    the old view is renamed aside first; the published path itself never shows
    a half-built tree.
    """
    destination = Path(destination)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-", dir=destination.parent))
    try:
        for relative, source in links:
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not os.path.lexists(target):
                target.symlink_to(os.path.relpath(source, target.parent), target_is_directory=True)
        retired = None
        if os.path.lexists(destination):
            retired = Path(tempfile.mkdtemp(prefix=f".{destination.name}-old-", dir=destination.parent))
            retired.rmdir()
            os.rename(destination, retired)
        os.replace(staging, destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    if retired is not None:
        shutil.rmtree(retired, ignore_errors=True)
    return destination


def write_phase_context(cwd, envelope, skill_dir, prompt):
    manifest = cwd / "context.json"
    if manifest.exists() and read_json(manifest) != envelope:
        raise ValueError("phase bindings changed; use the original run")
    write_json(manifest, envelope)
    env = envelope["env"]
    exports = "\n".join(f"export {key}={shlex.quote(value)}" for key, value in env.items() if key != "PWD")
    envelope["prompt"] = (f"当前阶段工作目录：{cwd}\n只读工作视图：{envelope['sandbox']}\n"
                          "临时文件和检查日志使用当前阶段目录下的相对路径，需要唯一文件名时使用 mktemp -p \"$PWD\"。"
                          "需要从源码和构建快照之外加载已安装产物时，"
                          "从当前阶段目录启动新进程即可。\n"
                          f"身份文件：{envelope['identity']}\n"
                          f"只使用本阶段技能目录：{skill_dir}\n共享路径（新 shell 沿用）：\n{exports}\n\n"
                          + prompt)
    return envelope


def phase_environment(work, context, cwd, sandbox, skills):
    env = {"WORK_DIR": str(work), "CODE_DIR": context["code_dir"], "PWD": str(cwd),
           "PROJECT_ROOT": context["project_root"], "SESSION_DIR": context["session_dir"],
           "DELIVERABLES_DIR": context["deliverables_dir"],
           "SANDBOX_DIR": str(sandbox), "ROUND_INPUTS_DIR": str(work / ".workflow/confirmed-inputs"),
           "USER_PROMPT": str(work / ".workflow/user_prompt.md"),
           "OPS_DIRECT_INVOKE_ROOT": str(Path(context["plugin_root"])),
           "EXTERNAL_SKILLS_DIR": context["external_skills_root"],
           "DOC_TEMPLATES_DIR": context["skills"][PREFIX + "doc-templates"],
           "HARNESS_SKILL_DIR": context["skills"]["workflow-orchestrator"]}
    if context["provider"] == "hermes":
        # A parent Hermes terminal may still point at the PM's project directory.
        env["TERMINAL_CWD"] = str(cwd)
    if "ascendc-docs-search" in skills and "asc_devkit_dir" in context:
        env["ASC_DEVKIT_DIR"] = context["asc_devkit_dir"]
    return env


def prepare_phase(entry, work, context=None):
    work = Path(work).resolve()
    context = context or load_context(work, verify=False)
    phase = entry["_phase"]
    if phase not in {"execute", "verify", "advice"}:
        raise ValueError(f"unknown harness phase: {phase}")
    task_id = entry["task_id"]
    if not isinstance(task_id, str) or not task_id or task_id in {".", ".."}:
        raise ValueError("invalid task id")
    name = "verifier" if phase == "verify" else phase
    cwd = work / "agents" / task_directory_name(task_id) / name
    role = entry["agent"] if phase != "advice" else "ops-direct-invoke-architect"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", role):
        raise ValueError("invalid role name")
    # A reinstall during a live session changes the installed assets; refuse to
    # keep dispatching instead of mixing two asset versions in one run.
    verify_assets(context)
    inputs = read_json(work / "run-inputs.json")
    bindings = validate_graph_context(inputs["workflow"], work, context)
    if phase == "advice":
        names = []
    else:
        if task_id not in bindings:
            raise ValueError(f"task has no declared phase context: {task_id}")
        names = phase_skills(bindings[task_id].get(phase, {}), context["selection"])
    skills = skill_closure(names, context["skills"])
    identity = phase_identity(context, role, skills)
    delegated = "ops-perf-optimize-workflow" in skills
    if delegated:
        skills.update({name: Path(path) for name, path in context["performance_skills"].items()})
    views = work / ".workflow" / (VERIFY_SANDBOX_DIR if phase == "verify" else SANDBOX_DIR)
    owned_directory(views)
    sandbox = publish_view(views / (task_directory_name(task_id) + "." + phase),
                           sandbox_links(context, skills))
    owned_directory(cwd)
    link(identity, cwd / "AGENTS.md")
    if delegated:
        mount_performance(context, cwd)
    skill_dir = link_phase_skills(cwd, skills, context["provider"], identity, role)
    env = phase_environment(work, context, cwd, sandbox, skills)
    envelope = {"task_id": task_id, "phase": phase, "role": role, "cwd": str(cwd),
                "identity": str(identity), "sandbox": str(sandbox), "cwd_allowlist": [str(cwd)],
                "skills": {n: str(p) for n, p in skills.items()}, "env": env}
    if "claude_model" in inputs:
        envelope["claude_model"] = inputs["claude_model"]
    return write_phase_context(cwd, envelope, skill_dir, entry["prompt"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--language", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--engineering", required=True)
    parser.add_argument("--code-dir", type=Path)
    parser.add_argument("--provider")
    parser.add_argument("--op", help="operator name; used to keep one session per operator")
    parser.add_argument("--session-dir", type=Path, help="session directory; defaults to the work directory's parent")
    args = parser.parse_args()
    try:
        if args.code_dir is None and args.engineering != "cannbot-dsl":
            parser.error("--code-dir is required for direct-invoke projects")
        context = prepare(args.config, args.work_dir, args.language, args.task,
                          args.engineering, args.code_dir, args.provider, args.session_dir, op=args.op)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as error:
        parser.error(str(error))
    result = {"work_dir": context["work_dir"], "context": str(Path(context["work_dir"]) / "context.json"),
              "plugin_root": context["plugin_root"], "session_dir": context["session_dir"],
              "deliverables_dir": context["deliverables_dir"]}
    RESULT_LOGGER.info("%s", json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
