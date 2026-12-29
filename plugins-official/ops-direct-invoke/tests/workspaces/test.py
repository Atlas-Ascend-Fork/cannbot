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

"""Real filesystem and public harness integration; no model or device is used."""

import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

sys.dont_write_bytecode = True
PLUGIN = Path(__file__).resolve().parents[2]
REPO = PLUGIN.parents[1]
sys.path.insert(0, str(PLUGIN / "tools"))
sys.path.insert(0, str(REPO / "harness/workflow-orchestrator/scripts"))
from harness_entry import phase_command
from orchestrator import PROVIDERS
from workspace import (
    prepare,
    prepare_phase,
    load_context,
    write_json,
    metadata,
    phase_skills,
    task_directory_name,
    validate_graph_context,
)
from assemble_workflow import assemble, context_path, split_context, publish_workflow, write_template


def skill(path, name):
    path.mkdir(parents=True, exist_ok=True)
    (path / "SKILL.md").write_text(f"---\nname: {name}\ndescription: fixture\n---\n{name}\n")


def _assert_flash_skill_binding(testcase, node, bindings, context):
    for phase, role in [("execute", "executor"), ("verify", "verifier")]:
        with testcase.subTest(node=node["id"], phase=phase):
            entry = {**testcase.entry(phase, node["id"]), "agent": node[role]}
            result = prepare_phase(entry, testcase.work)
            visible = Path(result["cwd"]) / ".agents/skills"
            expected = set(bindings[node["id"]][phase]["skills"])
            actual = {path.name for path in visible.iterdir()} if visible.exists() else set()
            testcase.assertEqual(actual, expected)
            for name in expected:
                testcase.assertEqual(metadata(visible / name)["name"], name)
                testcase.assertEqual((visible / name / "SKILL.md").read_bytes(),
                                     (Path(context["skills"][name]) / "SKILL.md").read_bytes())
            testcase.assertEqual(Path(result["identity"]).read_bytes(),
                                 (testcase.source / "agents" / (node[role] + ".md")).read_bytes())
            templates = Path(result["env"]["DOC_TEMPLATES_DIR"])
            testcase.assert_linked_resources(
                templates, testcase.source / "skills/custom-skills/doc-templates/ascend/dsl")



def _run_flash_front_tasks_bind_skills(testcase):
    template = testcase.source / "orchestrations/workflows/ascend/cannbot-dsl/op-dev.yaml"
    reference = yaml.safe_load(template.read_text(encoding="utf-8"))
    front_tasks = {"工作区与环境准备", "需求与规格", "性能用例准备", "黑盒用例与主参考生成", "方案设计与实现", "局部性能调优"}
    external = testcase.root / "external"
    front_ids = _prepare_flash_external(template, reference, front_tasks, external)
    testcase.assertEqual(len(front_ids), len(front_tasks))
    context = testcase.freeze(language="dsl", engineering="cannbot-dsl")
    workflow = testcase.work / "workflow.yaml"
    graph = write_template(template, workflow)
    (Path(context["deliverables_dir"]) / "环境信息.md").write_text("confirmed environment")
    bindings = validate_graph_context(workflow, testcase.work, context)
    _bind_flash_graph(testcase, graph, front_ids, bindings, context)


def _prepare_flash_external(template, reference, front_tasks, external):
    front_ids = set()
    for node in reference["nodes"]:
        task = template.parent / node["yaml"]
        content = yaml.safe_load(task.read_text(encoding="utf-8"))
        if task.stem in front_tasks:
            front_ids.add(node["id"])
        _ensure_flash_skills(content, external)
    return front_ids


def _ensure_flash_skills(content, external):
    for declaration in content["context"].values():
        for name in declaration["skills"]:
            if not (external / name / "SKILL.md").exists():
                skill(external / name, name)


def _bind_flash_graph(testcase, graph, front_ids, bindings, context):
    for node in graph["nodes"]:
        if node["id"] in front_ids:
            _assert_flash_skill_binding(testcase, node, bindings, context)


class WorkspaceTests(unittest.TestCase):
    stage_clients = (("pi", ".pi/skills"), ("hermes", ".hermes/skills"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="direct-invoke-context-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "assets"
        self.source.mkdir()
        for relative in ["agents", "docs", "orchestrations", "tools", "skills/custom-skills"]:
            shutil.copytree(PLUGIN / relative, self.source / relative,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        external = self.root / "external"
        external.mkdir()
        for name in ["ascendc-direct-invoke-template", "ascendc-kirin-direct-invoke-template",
                     "cannbot-dsl-best-practice",
                     "cannbot-dsl-test-generator", "cannbot-dsl-env-check", "ops-kirin-simulator",
                     "ascendc-st-design", "fixture-executor", "fixture-verifier"]:
            skill(external / name, name)
        shutil.copytree(REPO / "harness/workflow-orchestrator", external / "workflow-orchestrator",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        self.config = self.root / ".cannbot/ops-direct-invoke.json"
        self.config.parent.mkdir()
        self.install_client("codex", ".agents/skills", self.root / "performance")
        self.work = self.root / "project with spaces" / "workflow1"

    def install_client(self, tool, skill_dir, performance):
        names = ["ops-perf-optimize-workflow", "perf-stage"]
        for name in names:
            skill(performance / skill_dir / name, name)
        for name in ["knowledge-query", "ascendc-api-knowledge-query"]:
            skill(performance / ".agents/skills" / name, name)
        registry = performance / f".{tool}/cannbot-plugin.json"
        registry.parent.mkdir(exist_ok=True)
        plugin = {
            "plugin": "ops-perf-optimize",
            "tool": tool,
            "knowledgeIndex": "ready",
            "skills": [f"{skill_dir}/{name}" for name in names],
        }
        write_json(registry, {"schemaVersion": 2, "plugins": [plugin]})
        (performance / ".cannbot").mkdir()
        (performance / ".cannbot/knowledge.env").write_text(f"KB_ROOT={performance}/knowledge\n")
        identity = performance / ".cannbot/plugins/ops-perf-optimize/AGENTS.md"
        identity.parent.mkdir(parents=True)
        shutil.copy2(REPO / "plugins-official/ops-perf-optimize/AGENTS.md", identity)
        write_json(self.config, {
            "schema_version": 1, "repo": "common", "platform": "ascend", "chip": "Ascend950",
            "preferences": {"interaction": "confirm", "review_points": []},
            "tool": tool, "asset_root": str(self.source), "external_skills_root": str(self.root / "external"),
            "performance_root": str(performance), "performance_registry": str(registry),
        })

    def freeze(self, **kwargs):
        engineering = kwargs.get("engineering", "common")
        default_code = self.work if engineering == "cannbot-dsl" else self.root / "operator source"
        return prepare(self.config, self.work, kwargs.get("language", "ascendc"),
                       kwargs.get("op", "operator-development"), engineering,
                       kwargs.get("code", default_code), kwargs.get("provider"))

    def entry(self, phase="execute", task="example"):
        return {"task_id": task, "_phase": phase,
                "agent": "ops-direct-invoke-verifier" if phase == "verify" else "ops-direct-invoke-developer",
                "prompt": "phase-visible contract only"}

    def bind(self, names=None, verify=None, role="ops-direct-invoke-developer"):
        workflow = self.work / "workflow.yaml"
        graph, bindings = split_context({"nodes": [{"id": "example", "task_type": "normal", "executor": role,
            "verifier": "ops-direct-invoke-verifier", "context": {
            "execute": {"skills": names if names is not None else ["fixture-executor"]},
            "verify": {"skills": verify if verify is not None else ["fixture-verifier"]}}}]})
        workflow.write_text(yaml.safe_dump(graph))
        context_path(workflow).write_text(yaml.safe_dump(bindings))
        validate_graph_context(workflow, self.work, load_context(self.work))

    def assert_linked_resources(self, visible, expected):
        pending, visited = ["SKILL.md"], set()
        while pending:
            resource = pending.pop()
            if resource in visited:
                continue
            visited.add(resource)
            # Match path.join/resolve: normalize before opening the visible link.
            document = Path(os.path.normpath(visible / resource))
            contents = document.read_text(encoding="utf-8")
            self.assertEqual(contents, (expected / resource).read_text(encoding="utf-8"))
            prose = re.sub(r"^```[^\n]*\n[\s\S]*?^```\s*$", "", contents, flags=re.MULTILINE)
            for link in re.findall(r"\[[^\]]*\]\(([^)]+)\)", prose):
                target = link.strip("<>").split("#", 1)[0]
                if not target or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target) or "$" in target:
                    continue
                path = Path(os.path.normpath(document.parent / target))
                self.assertTrue(path.is_relative_to(visible), f"{document}: {target} escapes linked Skill")
                local = path.relative_to(visible)
                self.assertEqual(path.read_bytes(), (expected / local).read_bytes(), str(path))
                if path.suffix == ".md":
                    pending.append(str(local))

    def assert_phase_resource_links(self, platform, language):
        for phase in ["execute", "verify"]:
            result = prepare_phase(self.entry(phase), self.work)
            for family in ["env-check", "doc-templates"]:
                visible = Path(result["cwd"]) / ".agents/skills" / ("ops-direct-invoke-" + family)
                source = self.source / "skills/custom-skills" / family / platform / language
                self.assert_linked_resources(visible, source)

    def test_phase_skills_resolve_resources_from_flat_client_paths(self):
        original = json.loads(self.config.read_text())
        for platform, language, engineering in [("ascend", "ascendc", "common"),
                                                ("ascend", "dsl", "cannbot-dsl"),
                                                ("kirin", "ascendc", "kirin-common")]:
            with self.subTest(platform=platform, language=language):
                write_json(self.config, {**original, "platform": platform, "chip": platform})
                self.work = self.root / f"{platform}-{language}" / "workflow1"
                frozen = self.freeze(language=language, engineering=engineering)
                pm_root = Path(frozen["pm_skills_root"])
                env = pm_root / "ops-direct-invoke-env-check"
                self.assert_linked_resources(env, self.source / "skills/custom-skills/env-check" / platform / language)
                for dependency in metadata(env).get("metadata", {}).get("required_skills", []):
                    self.assertEqual(metadata(pm_root / dependency)["name"], dependency)
                self.assertEqual((pm_root / "ops-direct-invoke-engineering").resolve(),
                                 Path(frozen["skills"]["ops-direct-invoke-engineering"]))
                names = ["ops-direct-invoke-env-check", "ops-direct-invoke-doc-templates"]
                self.bind(names=names, verify=names)
                self.assert_phase_resource_links(platform, language)
                leaf = PLUGIN / "skills/custom-skills/doc-templates" / platform / language
                self.assertFalse((leaf.parents[1] / "common").exists())
                for resource in leaf.rglob("*"):
                    self.assertFalse(resource.is_symlink(), f"template resources must be independent: {resource}")

    def assert_blackbox_phase(self, node, platform, phase, role):
        agent = node.get(role)
        self.assertIsNotNone(agent)
        entry = {**self.entry(phase, node["id"]), "agent": agent}
        result = prepare_phase(entry, self.work)
        visible = Path(result["cwd"]) / ".agents/skills/ascendc-st-design"
        expected = platform == "ascend" and phase == "execute"
        self.assertEqual(visible.exists(), expected)
        if expected:
            self.assertEqual(metadata(visible)["name"], "ascendc-st-design")
        self.assertEqual(Path(result["identity"]).read_bytes(),
                         (self.source / "agents" / (agent + ".md")).read_bytes())

    def test_blackbox_task_mounts_test_design_skill_only_for_ascend_execution(self):
        original = json.loads(self.config.read_text())
        for platform, engineering in [("ascend", "common"), ("kirin", "kirin-common")]:
            with self.subTest(platform=platform):
                write_json(self.config, {**original, "platform": platform, "chip": platform})
                self.work = self.root / platform / "workflow1"
                context = self.freeze(engineering=engineering)
                task = self.source / "orchestrations/tasks/ascend/ascendc/黑盒测试设计.yaml"
                graph = assemble([task], [], [0])
                workflow = self.work / "workflow.yaml"
                publish_workflow(graph, workflow)
                for name in ["需求分析.md", "环境信息.md"]:
                    (Path(context["deliverables_dir"]) / name).write_text("confirmed")
                validate_graph_context(workflow, self.work, context)
                node = graph["nodes"][0]
                for phase, role in [("execute", "executor"), ("verify", "verifier")]:
                    self.assert_blackbox_phase(node, platform, phase, role)

    def test_flash_front_tasks_bind_skills_from_the_main_template(self):
        _run_flash_front_tasks_bind_skills(self)

    def test_template_supplemental_skills_reach_only_their_declared_phases(self):
        context = self.freeze()
        task = self.root / "supplemental-task.yaml"
        task.write_text(yaml.safe_dump({
            "task_type": "normal", "title": "supplemental skills", "goal": ["produce evidence"],
            "approach": ["{{var:executor_skills}}"], "procedure": ["{{var:verifier_skills}}"],
            "acceptance": ["evidence exists"], "out_of_scope": ["unrelated work"],
            "executor": "ops-direct-invoke-developer", "verifier": "ops-direct-invoke-verifier",
            "on_exhaust": "exit",
            "variables": {"executor_skills": "无补充 Skill。", "verifier_skills": "无补充 Skill。"},
            "context": {"execute": {"skills": []}, "verify": {"skills": []}}}))
        supplied = {
            "executor_skills": {"text": "执行说明，保存 $WORK_DIR 下的原始证据。\n不修改此说明。",
                                "skills": ["fixture-executor"],
                                "skills_by_platform": {"ascend": ["ops-direct-invoke-engineering"]}},
            "verifier_skills": {"text": "验收说明，独立审查 $WORK_DIR 下的证据。",
                                "skills": ["fixture-verifier"]}}
        template = self.root / "supplemental-template.yaml"
        definition = {"use_when": "supplemental skill fixture", "workflow": "ops-direct-invoke",
                      "max_parallel": 1, "nodes": [{"id": "0", "yaml": task.name,
                      "depends_on": [], "max_retries": 0, "variables": supplied}]}
        template.write_text(yaml.safe_dump(definition))
        workflow = self.work / "workflow.yaml"
        graph = write_template(template, workflow)
        validate_graph_context(workflow, self.work, context)
        node = graph["nodes"][0]
        for phase, field, variable, names in [
                ("execute", "approach", "executor_skills", {"fixture-executor",
                 "ops-direct-invoke-engineering", "ascendc-direct-invoke-template"}),
                ("verify", "procedure", "verifier_skills", {"fixture-verifier"})]:
            declaration = supplied.get(variable)
            self.assertIsNotNone(declaration)
            self.assertEqual(node.get(field), [declaration["text"]])
            result = prepare_phase(self.entry(phase, node["id"]), self.work)
            visible = Path(result["cwd"]) / ".agents/skills"
            self.assertEqual({path.name for path in visible.iterdir()}, names)
            for name in names:
                source = context["skills"].get(name)
                self.assertIsNotNone(source)
                self.assertEqual((visible / name / "SKILL.md").read_bytes(),
                                 (Path(source) / "SKILL.md").read_bytes())
        self.assert_invalid_supplemental_skills(supplied, template, definition)

    def assert_invalid_supplemental_skills(self, supplied, template, definition):
        for name, skills, variants, error in [
                ("missing-skill", ["missing-supplemental-skill"], {"ascend": []},
                 "required Skill is not available.*missing-supplemental-skill"),
                ("unknown-platform", [], {"ascend": [], "asend": ["fixture-executor"]},
                 "unknown Skill platforms.*asend")]:
            with self.subTest(name=name):
                supplied["executor_skills"].update(skills=skills, skills_by_platform=variants)
                template.write_text(yaml.safe_dump(definition))
                self.work = self.root / name
                context = self.freeze()
                workflow = self.work / "workflow.yaml"
                write_template(template, workflow)
                with self.assertRaisesRegex(ValueError, error):
                    validate_graph_context(workflow, self.work, context)

    def test_skipped_devkit_install_accepts_a_local_documentation_checkout(self):
        checkout = self.root / "local devkit"
        with patch.dict(os.environ, {"ASC_DEVKIT_DIR": str(checkout)}):
            self.assertNotIn("asc_devkit_dir", self.freeze())
            (checkout / "docs/zh/api").mkdir(parents=True)
            self.work = self.root / "with-local-checkout"
            self.assertEqual(self.freeze()["asc_devkit_dir"], str(checkout))

    def test_docs_search_reads_the_frozen_devkit_from_each_bound_phase(self):
        checkout = self.root / "devkit revision 1"
        docs = checkout / "docs/zh/api"
        docs.mkdir(parents=True)
        (docs / "Add.md").write_text("Add API")
        installed = self.root / "asc-devkit"
        installed.symlink_to(checkout, target_is_directory=True)
        config = json.loads(self.config.read_text())
        write_json(self.config, {**config, "asc_devkit_dir": str(installed)})
        skill(self.root / "external/ascendc-docs-search", "ascendc-docs-search")
        self.freeze()
        installed.unlink()
        installed.symlink_to(self.root / "new revision")
        self.bind(names=["ascendc-docs-search"], verify=["ascendc-docs-search"])
        for phase in ["execute", "verify"]:
            result = prepare_phase(self.entry(phase), self.work)
            self.assertEqual(result["env"]["ASC_DEVKIT_DIR"], str(checkout))
            exports = [line for line in result["prompt"].splitlines() if line.startswith("export ")]
            script = "\n".join(exports + ['cat "$ASC_DEVKIT_DIR/docs/zh/api/Add.md"'])
            read = subprocess.run(["sh", "-c", script], cwd=result["cwd"], check=True,
                                  capture_output=True, text=True, env={"PATH": os.defpath})
            self.assertEqual(read.stdout, "Add API")
        self.assertNotIn("ASC_DEVKIT_DIR", prepare_phase(self.entry("advice"), self.work)["env"])

    def test_phases_use_only_declared_skills_and_frozen_sources(self):
        context = self.freeze()
        self.bind()
        execution = prepare_phase(self.entry(), self.work)
        verifier = prepare_phase(self.entry("verify"), self.work)
        self.assertNotEqual(execution["cwd"], verifier["cwd"])
        for result, expected in [(execution, "fixture-executor"), (verifier, "fixture-verifier")]:
            cwd = Path(result["cwd"])
            self.assertEqual(result["env"]["PWD"], str(cwd))
            self.assertEqual(result["env"]["WORK_DIR"], str(self.work))
            self.assertEqual(result["env"]["CODE_DIR"], str(self.root / "operator source"))
            self.assertEqual(result["env"]["PROJECT_ROOT"], str(self.root))
            self.assertEqual({p.name for p in (cwd / ".agents/skills").iterdir()}, {expected})
            self.assertTrue((cwd / "AGENTS.md").is_symlink())
            self.assertEqual((cwd / "AGENTS.md").resolve(),
                             self.source / "agents" / Path(result["identity"]).name)
        advice_entry = self.entry("advice")
        advice_entry["agent"] = "general"
        advice = prepare_phase(advice_entry, self.work)
        self.assertEqual(advice["role"], "ops-direct-invoke-architect")
        self.assertEqual(Path(advice["identity"]).read_bytes(),
                         (self.source / "agents/ops-direct-invoke-architect.md").read_bytes())
        self.assertEqual(load_context(self.work), context)
        self.assertEqual(prepare_phase(self.entry(), self.work), execution)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.freeze()
        # Editing the installed assets is exactly the "assets changed" case: the
        # run refuses to keep dispatching with a different asset version.
        (Path(context["plugin_root"]) / "agents/ops-direct-invoke-developer.md").write_text("tampered assets")
        with self.assertRaisesRegex(ValueError, "assets changed"):
            load_context(self.work)
        with self.assertRaisesRegex(ValueError, "assets changed"):
            prepare_phase(self.entry(), self.work)

    def test_sandbox_is_a_derived_view_outside_rollback(self):
        """The working view is rebuilt on every dispatch and never holds user files."""
        context = self.freeze()
        self.bind()
        execution = prepare_phase(self.entry(), self.work)
        sandbox = Path(execution["env"]["SANDBOX_DIR"])
        self.assertEqual(sandbox, self.work / ".workflow/sandbox/example.execute")
        self.assertEqual(execution["sandbox"], str(sandbox))
        # The view links the code root and exactly this phase's Skills.
        self.assertEqual((sandbox / "code").resolve(), Path(context["code_dir"]))
        linked = {p.name for p in (sandbox / ".agents/skills").iterdir()}
        self.assertEqual(linked, {"fixture-executor"})
        # Writing into a derived view does not survive the next dispatch.
        (sandbox / "scratch.txt").write_text("agent draft")
        prepare_phase(self.entry(), self.work)
        self.assertFalse((sandbox / "scratch.txt").exists())
        # verify uses its own view so concurrent phases never share one.
        verifier = prepare_phase(self.entry("verify"), self.work)
        self.assertEqual(Path(verifier["env"]["SANDBOX_DIR"]), self.work / ".workflow/sandbox.verify/example.verify")
        self.assertNotEqual(execution["env"]["SANDBOX_DIR"], verifier["env"]["SANDBOX_DIR"])
        # Neither view is part of the harness snapshot/rollback surface.
        import orchestrator as harness
        checkpoint = self.work / ".workflow/checkpoints/example"
        harness.copy_tree(str(self.work), str(checkpoint))
        self.assertFalse((checkpoint / ".workflow").exists())
        harness.clear_tree(str(self.work))
        self.assertTrue((sandbox / "code").is_symlink())
        self.assertTrue((Path(verifier["sandbox"]) / "code").is_symlink())
        harness.copy_tree(str(checkpoint), str(self.work))
        self.assertEqual(prepare_phase(self.entry(), self.work)["sandbox"], str(sandbox))

    def test_deliverables_are_per_session_and_survive_rounds(self):
        """One operator keeps one session directory; later rounds append to it."""
        session = self.work.parent
        context = self.freeze()
        self.assertEqual(Path(context["deliverables_dir"]), session / "deliverables/workflow1")
        self.assertTrue(Path(context["deliverables_dir"]).is_dir())
        self.bind()
        bound = prepare_phase(self.entry(), self.work)
        self.assertEqual(bound["env"]["DELIVERABLES_DIR"], str(Path(context["deliverables_dir"])))
        self.assertEqual(bound["env"]["SESSION_DIR"], str(session))
        record = json.loads((session / "session.json").read_text())
        self.assertEqual(record["op"], "operator-development")
        self.assertEqual(len(record["workflows"]), 1)
        # A second round of the same operator appends instead of replacing.
        self.work = session / "workflow2"
        self.freeze()
        record = json.loads((session / "session.json").read_text())
        self.assertEqual([w["number"] for w in record["workflows"]], [1, 2])
        # A different operator must not silently take over the session.
        self.work = session / "workflow3"
        with self.assertRaisesRegex(ValueError, "already belongs to operator"):
            self.freeze(op="another-op")

    def test_parallel_round_allocation_and_confirmed_inputs(self):
        from concurrent.futures import ThreadPoolExecutor
        session = self.work.parent
        cli = [sys.executable, "-B", str(PLUGIN / "tools/workspace.py"), "--config", str(self.config),
               "--session-dir", str(session), "--op", "Add", "--language", "ascendc",
               "--engineering", "common", "--code-dir", str(self.root / "code")]

        def create(task):
            output = subprocess.check_output(cli + ["--task", task], text=True)
            return load_context(Path(json.loads(output)["work_dir"]))

        with ThreadPoolExecutor(max_workers=2) as pool:
            contexts = list(pool.map(create, ["development", "repair"]))
        record = json.loads((session / "session.json").read_text())
        self.assertEqual(record["op"], "Add")
        self.assertEqual({r["number"] for r in record["workflows"]}, {1, 2})
        self.assertEqual({r["task"] for r in record["workflows"]}, {"development", "repair"})
        self.work = Path(contexts[0]["work_dir"])
        first = Path(contexts[0]["deliverables_dir"]) / "需求分析.md"
        first.write_text("confirmed")
        self.bind()
        first.write_text("edited after launch")
        (Path(contexts[1]["deliverables_dir"]) / first.name).write_text("other round")
        restored = prepare_phase(self.entry(), self.work)
        self.assertEqual((Path(restored["env"]["ROUND_INPUTS_DIR"]) / first.name).read_text(), "confirmed")

    def test_missing_required_document_can_be_supplied_before_launch(self):
        context = self.freeze()
        workflow = self.work / "workflow.yaml"
        graph, bindings = split_context({"nodes": [{"id": "example", "task_type": "normal",
            "goal": ["read $ROUND_INPUTS_DIR/需求分析.md"], "executor": "ops-direct-invoke-developer",
            "verifier": "ops-direct-invoke-verifier",
            "context": {"execute": {"skills": []}, "verify": {"skills": []}}}]})
        workflow.write_text(yaml.safe_dump(graph, allow_unicode=True))
        context_path(workflow).write_text(yaml.safe_dump(bindings))
        with self.assertRaisesRegex(ValueError, "missing confirmed"):
            validate_graph_context(workflow, self.work, context)
        (Path(context["deliverables_dir"]) / "需求分析.md").write_text("confirmed")
        validate_graph_context(workflow, self.work, context)
        pinned = self.work / ".workflow/confirmed-inputs/需求分析.md"
        self.assertEqual(pinned.read_text(), "confirmed")
        pinned.write_text("modified")
        with self.assertRaisesRegex(ValueError, "confirmed round inputs changed"):
            prepare_phase(self.entry(), self.work)

    def test_interrupted_round_publication_is_completed_before_the_next_round(self):
        first = self.work

        def fail_before_manifest(path, value):
            if Path(path) == first / "context.json":
                raise OSError("interrupted")
            write_json(path, value)

        with patch("workspace.write_json", side_effect=fail_before_manifest):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.freeze()
        self.work = first.parent / "workflow2"
        self.freeze()
        self.assertEqual(load_context(first)["work_dir"], str(first))
        record = json.loads((first.parent / "session.json").read_text())
        self.assertEqual([r["number"] for r in record["workflows"]], [1, 2])
        self.assertFalse((first.parent / ".pending-round.json").exists())

    def test_linked_skill_change_blocks_dispatch_and_later_rounds(self):
        installed = self.root / "external/fixture-executor"
        checkout = self.root / "checkout"
        installed.rename(checkout)
        installed.symlink_to(checkout, target_is_directory=True)
        self.freeze()
        self.bind()
        with (checkout / "SKILL.md").open("a") as output:
            output.write("updated body")
        with self.assertRaisesRegex(ValueError, "assets changed"):
            prepare_phase(self.entry(), self.work)
        self.work = self.work.parent / "workflow2"
        with self.assertRaisesRegex(ValueError, "assets changed"):
            self.freeze()
        self.assertEqual(len(json.loads((self.work.parent / "session.json").read_text())["workflows"]), 1)

    def test_parallel_nodes_keep_their_skill_views(self):
        from concurrent.futures import ThreadPoolExecutor
        self.freeze()
        graph, bindings = split_context({"nodes": [
            {"id": name, "task_type": "normal", "executor": "ops-direct-invoke-developer",
             "verifier": "ops-direct-invoke-verifier",
             "context": {"execute": {"skills": [name]}, "verify": {"skills": []}}}
            for name in ["fixture-executor", "fixture-verifier"]]})
        workflow = self.work / "workflow.yaml"
        workflow.write_text(yaml.safe_dump(graph))
        context_path(workflow).write_text(yaml.safe_dump(bindings))
        validate_graph_context(workflow, self.work, load_context(self.work))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda name: prepare_phase(self.entry(task=name), self.work), bindings))
        for result in results:
            links = Path(result["sandbox"]) / ".agents/skills"
            self.assertEqual([link.name for link in links.iterdir()], [result["task_id"]])

    def test_combinations_dependencies_and_overrides(self):
        with self.assertRaisesRegex(ValueError, "run init with the target client"):
            self.freeze(provider="claude")
        self.assertFalse(self.work.exists())
        config = json.loads(self.config.read_text())
        config.update(platform="kirin", chip="Kirin")
        write_json(self.config, config)
        with self.assertRaisesRegex(ValueError, "does not support"):
            self.freeze(language="dsl", engineering="cannbot-dsl")
        self.assertFalse(self.work.exists())
        with self.assertRaisesRegex(ValueError, "does not support"):
            self.freeze(engineering="common")
        config["repo"] = "cannbench"
        write_json(self.config, config)
        with self.assertRaisesRegex(ValueError, "kirin-common repository guide"):
            self.freeze(engineering="kirin-common")
        self.assertFalse(self.work.exists())
        config["repo"] = "common"
        override = self.root / "override"
        skill(override, "ops-direct-invoke-repo-guide")
        config["skill_overrides"] = {"ops-direct-invoke-repo-guide": str(override)}
        write_json(self.config, config)
        context = self.freeze(engineering="kirin-common")
        self.bind(names=["ops-direct-invoke-engineering", "ops-direct-invoke-env-check",
                         "ops-direct-invoke-repo-guide"])
        bound = prepare_phase(self.entry(), self.work)
        self.assertIn("ops-kirin-simulator", bound["skills"])
        # The override resolves to its installed source; the run no longer freezes
        # a private copy, so the recorded path is the installed one.
        self.assertEqual(Path(bound["skills"]["ops-direct-invoke-repo-guide"]), override)
        (override / "SKILL.md").write_text("updated after freeze")
        with self.assertRaisesRegex(ValueError, "assets changed"):
            load_context(self.work)
        self.assertEqual(phase_skills({"skills": [], "skills_by_platform": {"kirin": ["ops-kirin-simulator"]}},
                                     context["selection"]), ["ops-kirin-simulator"])
        with self.assertRaisesRegex(ValueError, "does not support platform"):
            phase_skills({"skills": [], "skills_by_platform": {"ascend": []}}, context["selection"])

    def test_kirin_preparation_skips_performance_plugin(self):
        config = json.loads(self.config.read_text())
        config.update(platform="kirin", chip="kirin")
        for key in ["performance_root", "performance_registry"]:
            del config[key]
        write_json(self.config, config)
        self.work = self.root / "kirin" / "workflow1"
        context = self.freeze(engineering="kirin-common")
        self.assertEqual(context["selection"]["platform"], "kirin")
        self.assertNotIn("performance_root", context)
        self.assertNotIn("performance_skills", context)
        self.assertNotIn("performance", context["sources"])
        self.assertIn("digest", context["assets"])
        self.assertNotIn("ops-perf-optimize-workflow", context["skills"])
        self.bind(names=["ops-kirin-simulator"], verify=["fixture-verifier"])
        result = prepare_phase(self.entry(), self.work)
        self.assertEqual(Path(result["identity"]).read_bytes(),
                         (self.source / "agents" / "ops-direct-invoke-developer.md").read_bytes())
        with self.assertRaisesRegex(ValueError, "ops-perf-optimize-workflow"):
            self.bind(names=["ops-perf-optimize-workflow"])

    def test_pi_and_hermes_stage_only_their_declared_skills(self):
        for tool, skill_dir in self.stage_clients:
            with self.subTest(tool=tool):
                self.install_client(tool, skill_dir, self.root / f"performance-{tool}")
                self.work = self.root / tool / "workflow1"
                context = self.freeze(provider=tool)
                self.assertEqual(context["provider"], tool)
                self.bind()
                self.assert_phase_skill(context, skill_dir, "execute", "fixture-executor")
                self.assert_phase_skill(context, skill_dir, "verify", "fixture-verifier")

    def assert_phase_skill(self, context, skill_dir, phase, name):
        result = prepare_phase(self.entry(phase), self.work)
        cwd = Path(result["cwd"])
        self.assertEqual((cwd / "AGENTS.md").resolve(), Path(result["identity"]))
        self.assertIn(str(cwd / skill_dir), result["prompt"])
        for root in (cwd, Path(result["sandbox"])):
            visible = root / skill_dir
            self.assertEqual({p.name for p in visible.iterdir()}, {name})
            self.assertTrue((visible / name).is_symlink())
            self.assertEqual((visible / name).resolve(), Path(context["skills"][name]))

    def test_performance_mount_preserves_original_skills_and_dependencies(self):
        self.assert_performance_mount("codex", ".agents/skills")
        for tool, skill_dir in self.stage_clients:
            with self.subTest(tool=tool):
                self.install_client(tool, skill_dir, self.root / f"performance-{tool}")
                self.work = self.root / tool / "workflow1"
                self.assert_performance_mount(tool, skill_dir)

    def assert_performance_mount(self, tool, skill_dir):
        context = self.freeze()
        self.bind(names=["ops-perf-optimize-workflow"], verify=[], role="perf-optimize")
        entry = self.entry()
        entry["agent"] = "perf-optimize"
        result = prepare_phase(entry, self.work)
        cwd = Path(result["cwd"])
        self.assertEqual(Path(result["identity"]).read_bytes(),
                         (REPO / "plugins-official/ops-perf-optimize/AGENTS.md").read_bytes())
        self.assertEqual((cwd / "AGENTS.md").resolve(), Path(result["identity"]))
        client = cwd / f".{tool}"
        self.assertFalse(client.is_symlink())
        self.assertTrue((client / "cannbot-plugin.json").is_file())
        for name, source in context["performance_skills"].items():
            view = Path(result["sandbox"]) / skill_dir / name
            self.assertTrue(view.is_symlink())
            self.assertEqual(view.resolve(), Path(source).resolve())
        for name in ["ops-perf-optimize-workflow", "perf-stage", "knowledge-query", "ascendc-api-knowledge-query"]:
            path = cwd / skill_dir / name
            self.assertTrue(path.is_symlink(), name)
            # The performance plugin keeps its own installation; phases mount it in place.
            self.assertTrue(path.resolve().is_relative_to(context["performance_root"]))
            self.assertEqual(metadata(path)["name"], name)
        self.assertIn(str(cwd), (cwd / ".cannbot/knowledge.env").read_text())
        runtime = cwd / ".cannbot/workspaces/tool"
        runtime.mkdir(parents=True)
        (runtime / "result.txt").write_text("mutable performance tool output")
        self.assertEqual(load_context(self.work), context)
        self.assertEqual(prepare_phase(entry, self.work), result)
        verifier = prepare_phase(self.entry("verify"), self.work)
        self.assertNotIn("ops-perf-optimize-workflow", verifier["skills"])
        self.assertFalse((Path(verifier["cwd"]) / skill_dir / "ops-perf-optimize-workflow").exists())

    def test_performance_plugin_is_used_in_place(self):
        """The performance plugin keeps its own installation; phases mount it wherever it is."""
        performance = self.root / "performance"
        dependency = performance / ".cannbot/dependencies/ops-perf-optimize/cannbot-knowledge"
        revision = performance / ".cannbot/dependencies/ops-perf-optimize/.shared/cannbot-knowledge/rev-abc123"
        skill(revision / ".agents/skills/knowledge-query", "knowledge-query")
        (revision / "knowledge").mkdir()
        (revision / "knowledge/card.md").write_text("card\n")
        dependency.parent.mkdir(parents=True, exist_ok=True)
        dependency.symlink_to(".shared/cannbot-knowledge/rev-abc123", target_is_directory=True)
        visible = performance / ".agents/skills/knowledge-query"
        shutil.rmtree(visible)
        visible.symlink_to(revision / ".agents/skills/knowledge-query", target_is_directory=True)
        (performance / ".cannbot/knowledge.env").write_text(f"CANNBOT_KNOWLEDGE_ROOT={revision}\n")
        context = self.freeze()
        # No frozen copy exists anymore: the run records the installed root itself.
        self.assertFalse((self.work / ".context").exists())
        self.assertEqual(Path(context["performance_root"]), performance.resolve())
        self.assertEqual(load_context(self.work), context)
        # A dangling dependency link in the installed root is tolerated at run time;
        # the phase mounts the Skill paths the registry recorded, not the link chain.
        dependency.unlink()
        dependency.symlink_to(".shared/cannbot-knowledge/rev-missing", target_is_directory=True)
        self.work = self.root / "second" / "workflow1"
        first = self.freeze()
        self.assertEqual(Path(first["performance_root"]), performance.resolve())

    def test_refuse_unknown_skills_role_traversal_and_user_file_overwrite(self):
        self.freeze()
        with self.assertRaisesRegex(ValueError, "not available"):
            self.bind(names=["unknown-skill"])
        self.bind()
        entry = self.entry()
        entry["agent"] = "../../identity"
        with self.assertRaisesRegex(ValueError, "invalid role"):
            prepare_phase(entry, self.work)
        cwd = self.work / "agents/example/execute"
        cwd.mkdir(parents=True)
        (cwd / "AGENTS.md").write_text("user content")
        with self.assertRaisesRegex(ValueError, "refusing to replace"):
            prepare_phase(self.entry(), self.work)
        self.assertEqual((cwd / "AGENTS.md").read_text(), "user content")

    def test_dangling_manifest_and_phase_directory_alias_do_not_write_outside(self):
        self.work.mkdir(parents=True)
        victim = self.root / "must-not-be-created"
        (self.work / "context.json").symlink_to(victim)
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.freeze()
        self.assertFalse(victim.exists())
        (self.work / "context.json").unlink()
        self.freeze()
        self.bind()
        outside = self.root / "outside"
        outside.mkdir()
        (self.work / "agents").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "must not traverse a symlink"):
            prepare_phase(self.entry(), self.work)
        self.assertEqual(list(outside.iterdir()), [])

    def test_review_preferences_require_real_approval_gates(self):
        config = json.loads(self.config.read_text())
        config["preferences"]["review_points"] = ["方案完成后给我检视", "delivery"]
        write_json(self.config, config)
        context = self.freeze()
        node = {"id": "design", "task_type": "normal", "executor": "ops-direct-invoke-developer",
                "verifier": "ops-direct-invoke-verifier",
                "context": {"execute": {"skills": []}, "verify": {"skills": []}}}
        graph = {"nodes": [node, {**node, "id": "delivery", "require_approval": True}]}
        workflow = self.work / "workflow.yaml"
        clean, bindings = split_context(graph)
        workflow.write_text(yaml.safe_dump(clean))
        context_path(workflow).write_text(yaml.safe_dump(bindings))
        with self.assertRaisesRegex(ValueError, "not bound to require_approval"):
            validate_graph_context(workflow, self.work, context)
        self.assertFalse((self.work / "run-inputs.json").exists())
        node["require_approval"] = ["方案完成后给我检视"]
        workflow.write_text(yaml.safe_dump(split_context(graph)[0]))
        validate_graph_context(workflow, self.work, context)
        self.assertEqual(json.loads((self.work / "run-inputs.json").read_text())["workflow"], str(workflow))

    def test_dsl_claude_model_is_frozen_for_execution_verification_and_retry(self):
        write_json(self.config, {**json.loads(self.config.read_text()), "tool": "claude"})
        record = self.root / "execution.json"
        (self.config.parent / "claude-session.json").symlink_to(record)
        context = self.freeze(language="dsl", engineering="cannbot-dsl")
        workflow = self.write_harness_graph()
        graph = yaml.safe_load(workflow.read_text())
        graph["workflow"] = "op-dev"
        workflow.write_text(yaml.safe_dump(graph))
        write_json(record, {})
        with self.assertRaisesRegex(ValueError, "claude-session"):
            validate_graph_context(workflow, self.work, context)
        write_json(record, {"model": "main-model"})
        validate_graph_context(workflow, self.work, context)
        write_json(record, {"model": "different-model"})
        for phase in ("execute", "verify", "execute"):
            prepared = prepare_phase(self.entry(phase, "producer"), self.work)
            command = phase_command(PROVIDERS["claude"], prepared)
            self.assertEqual(command.count("--model"), 1)
            self.assertEqual(command[command.index("--model") + 1], "main-model")

    def write_harness_graph(self):
        node = {"id": "producer", "task_type": "normal", "title": "fixture", "goal": ["goal"],
                "approach": ["EXECUTOR_ONLY"], "procedure": ["VERIFIER_ONLY"], "acceptance": ["evidence"],
                "out_of_scope": ["real operator work"], "depends_on": [],
                "executor": "ops-direct-invoke-developer", "verifier": "ops-direct-invoke-verifier",
                "max_retries": 0, "on_exhaust": "exit",
                "context": {"execute": {"skills": ["fixture-executor"]}, "verify": {"skills": ["fixture-verifier"]}}}
        child = {"nodes": [{**node, "id": "child"}]}
        graph = {"workflow": "fixture", "max_parallel": 2, "nodes": [node,
                 {"id": "static", "task_type": "subgraph", "file": "static.yaml", "depends_on": []},
                 {"id": "dynamic", "task_type": "subgraph", "file": "generated.yaml", "depends_on": ["producer"]}]}
        workflow = self.work / "workflow.yaml"
        publish_workflow(graph, workflow)
        publish_workflow({"nodes": [{**node, "id": "child", "context": {
            "execute": {"skills": ["fixture-verifier"]},
            "verify": {"skills": ["fixture-executor"]}}}]}, self.work / "static.yaml")
        (self.work / "child-input.json").write_text(json.dumps(child))
        return workflow

    def install_fixture_cli(self, provider):
        binary = self.root / "bin"
        binary.mkdir(exist_ok=True)
        cli = binary / provider
        cli.write_text(f"#!{sys.executable}\n" + r'''
import json, os, pathlib, subprocess, sys
import yaml
cwd = pathlib.Path.cwd()
phase = json.loads((cwd / 'context.json').read_text())
work = pathlib.Path(os.environ['WORK_DIR'])
assert os.environ['PWD'] == str(cwd)
uses_executor = (phase['phase'] == 'execute') != (phase['task_id'] == 'static/child')
expected = 'fixture-executor' if uses_executor else 'fixture-verifier'
client = pathlib.Path(sys.argv[0]).name
skills = cwd / ('.agents' if client == 'codex' else '.' + client) / 'skills'
assert {p.name for p in skills.iterdir()} == {expected}
prompt = sys.argv[-1]
if client == 'pi':
    assert sys.argv[1:-1] == ['-p', '--mode', 'json', '--no-session', '--no-skills', '--skill', str(skills)]
if client == 'hermes':
    assert sys.argv[1:-1] == ['chat', '-Q', '-q']
    assert os.environ['TERMINAL_CWD'] == str(cwd)
    assert str(skills / expected / 'SKILL.md') in prompt
assert ('EXECUTOR_ONLY' in prompt) == (phase['phase'] == 'execute')
assert ('VERIFIER_ONLY' in prompt) == (phase['phase'] == 'verify')
if phase['task_id'] == 'producer' and phase['phase'] == 'execute':
    sys.path.insert(0, os.environ['OPS_DIRECT_INVOKE_ROOT'] + '/tools')
    from assemble_workflow import publish_workflow
    publish_workflow(json.loads((work / 'child-input.json').read_text()), work / 'generated.yaml')
with (work / 'dispatches.jsonl').open('a') as out:
    out.write(json.dumps({'task':phase['task_id'], 'phase':phase['phase'], 'cwd':str(cwd)}) + '\n')
if phase['phase'] == 'verify':
    subprocess.run([sys.executable, os.environ['HARNESS_SKILL_DIR'] + '/scripts/verdict_pass.py',
                    '--work-dir',str(work),'--task-id',phase['task_id']],check=True)
''')
        cli.chmod(0o755)
        return binary

    def test_opencode_storage_failure_precedes_task_dispatch(self):
        config = json.loads(self.config.read_text())
        write_json(self.config, {**config, "tool": "opencode"})
        self.freeze()
        graph = self.write_harness_graph()
        binary = self.root / "bin"
        binary.mkdir()
        cli = binary / "opencode"
        cli.write_text('#!/bin/sh\n[ "$1 $2" = "session list" ] || exit 3\necho "database is locked" >&2\nexit 1\n')
        cli.chmod(0o755)
        result = subprocess.run(
            [sys.executable, str(PLUGIN / "tools/run_workflow.py"), "--yaml", str(graph),
             "--work-dir", str(self.work), "--provider", "opencode", "--prompt", "fixture", "--foreground"],
            env={**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"]},
            capture_output=True, text=True, timeout=60,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OpenCode session initialization failed: database is locked", result.stderr)
        self.assertFalse((self.work / ".workflow/status.json").exists())

    def test_public_harness_static_and_dynamic_nodes_get_distinct_contexts(self):
        self.check_harness_dispatch("codex")

    def test_pi_and_hermes_dry_run_without_workspace(self):
        for provider, _ in self.stage_clients:
            with self.subTest(provider=provider):
                self.work = self.root / provider
                self.work.mkdir()
                graph = self.write_harness_graph()
                # The simulated producer does not write its dynamic child.
                shutil.copyfile(self.work / "static.yaml", self.work / "generated.yaml")
                result = subprocess.run(
                    [sys.executable, str(PLUGIN / "tools/run_workflow.py"), "--yaml", str(graph),
                     "--work-dir", str(self.work), "--provider", provider, "--prompt", "fixture",
                     "--foreground", "--dry-run", "--harness-skill", str(REPO / "harness/workflow-orchestrator")],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((self.work / ".workflow/status.json").is_file())

    def test_pi_and_hermes_dispatch_and_resume(self):
        for provider, skill_dir in self.stage_clients:
            with self.subTest(provider=provider):
                self.install_client(provider, skill_dir, self.root / ("performance-" + provider))
                self.work = self.root / ("project " + provider) / "workflow1"
                self.check_harness_dispatch(provider)

    def test_missing_pi_or_hermes_does_not_start_a_task(self):
        binary = self.root / "bin"
        binary.mkdir()
        (binary / "env").symlink_to(shutil.which("env"))
        for provider, skill_dir in self.stage_clients:
            with self.subTest(provider=provider):
                self.install_client(provider, skill_dir, self.root / ("performance-" + provider))
                self.work = self.root / provider / "workflow1"
                self.freeze()
                graph = self.write_harness_graph()
                result = subprocess.run(
                    [sys.executable, str(PLUGIN / "tools/run_workflow.py"), "--yaml", str(graph),
                     "--work-dir", str(self.work), "--provider", provider, "--prompt", "fixture", "--foreground"],
                    env={**os.environ, "PATH": str(binary)}, capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"找不到 {provider} 命令", result.stderr)
                self.assertFalse((self.work / ".workflow/status.json").exists())

    def check_harness_dispatch(self, provider):
        context = self.freeze()
        workflow = self.write_harness_graph()
        binary = self.install_fixture_cli(provider)
        command = [sys.executable, str(PLUGIN / "tools/run_workflow.py"), "--yaml", str(workflow),
                   "--work-dir", str(self.work), "--provider", provider, "--foreground"]
        env = {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"]}
        result = subprocess.run(command + ["--prompt", "fixture request"], env=env, text=True,
                                capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        dispatches = [json.loads(line) for line in (self.work / "dispatches.jsonl").read_text().splitlines()]
        self.assertEqual({(d["task"], d["phase"]) for d in dispatches},
                         {(task, phase) for task in ["producer", "static/child", "dynamic/child"]
                          for phase in ["execute", "verify"]})
        self.assertEqual(len({d["cwd"] for d in dispatches}), 6)
        state_before = (self.work / ".workflow/status.json").read_bytes()
        resumed = subprocess.run(command, env=env, text=True, capture_output=True, timeout=60)
        self.assertEqual(resumed.returncode, 0, resumed.stdout + resumed.stderr)
        self.assertEqual((self.work / ".workflow/status.json").read_bytes(), state_before)
        self.assertEqual(load_context(self.work), context)
        # Sidecars join the frozen inputs too: neither changing nor deleting one is a valid resume.
        sidecar = context_path(self.work / "generated.yaml")
        original = sidecar.read_bytes()
        sidecar.write_bytes(original + b"\n# changed binding file\n")
        with self.assertRaisesRegex(ValueError, "frozen workflow changed"):
            validate_graph_context(workflow, self.work, context)
        sidecar.unlink()
        with self.assertRaisesRegex(ValueError, "context file missing"):
            validate_graph_context(workflow, self.work, context)
        sidecar.write_bytes(original)
        # A dynamically created graph joins the frozen inputs at first dispatch.
        changed = yaml.safe_load((self.work / "generated.yaml").read_text())
        changed["nodes"][0]["goal"] = ["changed contract"]
        (self.work / "generated.yaml").write_text(yaml.safe_dump(changed))
        with self.assertRaisesRegex(ValueError, "frozen workflow changed"):
            validate_graph_context(workflow, self.work, context)

    def test_spec_skill_is_selected_by_language(self):
        external = self.root / "external"
        for name in ("ops-spec-gen", "cannbot-dsl-spec-gen"):
            skill(external / name, name)
        cases = [
            ("ascendc", "common", "ops-spec-gen", "cannbot-dsl-spec-gen"),
            ("dsl", "cannbot-dsl", "cannbot-dsl-spec-gen", "ops-spec-gen"),
        ]
        for language, engineering, expected, excluded in cases:
            with self.subTest(language=language):
                self.work = self.root / f"lang-spec-{language}" / "workflow1"
                context = self.freeze(language=language, engineering=engineering)
                self.assertIn(expected, context["skills"])
                self.assertNotIn(excluded, context["skills"])
                self.bind(names=[expected], verify=[expected])
                prepared = prepare_phase(self.entry(), self.work)
                self.assertIn(expected, prepared["skills"])
                with self.assertRaisesRegex(ValueError, excluded):
                    self.bind(names=[excluded], verify=[])

    def test_symlinked_performance_root_mounts_and_relocates_cleanly(self):
        real_perf = self.root / "real-performance"
        shutil.move(str(self.root / "performance"), str(real_perf))
        symlink_perf = self.root / "performance-link"
        symlink_perf.symlink_to(real_perf)
        config = json.loads(self.config.read_text())
        config["performance_root"] = str(symlink_perf)
        config["performance_registry"] = str(symlink_perf / ".codex/cannbot-plugin.json")
        (real_perf / ".cannbot/knowledge.env").write_text(f"KB_ROOT={symlink_perf}/knowledge\n")
        write_json(self.config, config)

        context = self.freeze()
        self.bind(names=["ops-perf-optimize-workflow"], verify=[], role="perf-optimize")
        entry = {**self.entry(), "agent": "perf-optimize"}
        cwd = Path(prepare_phase(entry, self.work)["cwd"])
        env_text = (cwd / ".cannbot/knowledge.env").read_text()
        self.assertEqual(env_text, f"KB_ROOT={cwd}/knowledge\n")
        self.assertEqual((real_perf / ".cannbot/knowledge.env").read_text(), f"KB_ROOT={symlink_perf}/knowledge\n")
        self.assertIn("ops-perf-optimize-workflow", context["performance_skills"])


class TaskDirectoryNameTests(unittest.TestCase):
    def test_task_id_with_slash_is_one_path_safe_directory(self):
        self.assertNotEqual(task_directory_name("a/b"), task_directory_name("a__b"))
        self.assertNotEqual(task_directory_name("a_/b"), task_directory_name("a/_b"))
        self.assertEqual(task_directory_name("solution-design/design"), "solution-design__design")
        for task_id in ("solution-design/design", "a/b/c", "节点/子节点"):
            name = task_directory_name(task_id)
            self.assertNotIn("/", name)
            self.assertNotIn("%", name)
            self.assertNotIn(os.sep, name)



class KirinOptionalApprovalTests(unittest.TestCase):
    def test_kirin_review_points_injects_only_nodes_0_3_4(self):
        basic = PLUGIN / "orchestrations/workflows/kirin/ascendc/kirin_basic.yaml"
        guided = PLUGIN / "orchestrations/workflows/kirin/ascendc/kirin_basic_guided.yaml"
        basic_before = basic.read_bytes()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            # 1) Selecting 0, 3, 4 binds require_approval only on those nodes.
            out_all = tmp_path / "all.yaml"
            write_template(basic, out_all, review_points=["0", "3", "4"], platform="kirin")
            nodes = {n["id"]: n for n in yaml.safe_load(out_all.read_text(encoding="utf-8"))["nodes"]}
            for nid in ("0", "3", "4"):
                self.assertIs(nodes[nid].get("require_approval"), True)
            for nid in ("1", "2", "5", "6", "7", "8", "9", "10"):
                self.assertNotIn("require_approval", nodes[nid])

            # 2) Empty review_points leaves all nodes auto-run.
            out_none = tmp_path / "none.yaml"
            write_template(basic, out_none, review_points=[], platform="kirin")
            nodes_none = {n["id"]: n for n in yaml.safe_load(out_none.read_text(encoding="utf-8"))["nodes"]}
            for nid in ("0", "3", "4"):
                self.assertNotIn("require_approval", nodes_none[nid])

            # 3) Non-whitelisted node (e.g. 5) is not injected.
            out_other = tmp_path / "other.yaml"
            write_template(basic, out_other, review_points=["5"], platform="kirin")
            nodes_other = {n["id"]: n for n in yaml.safe_load(out_other.read_text(encoding="utf-8"))["nodes"]}
            self.assertNotIn("require_approval", nodes_other["5"])

            # 4) Guided template keeps node 9 require_approval while adding node 3.
            out_guided = tmp_path / "guided.yaml"
            write_template(guided, out_guided, review_points=["3"], platform="kirin")
            nodes_guided = {n["id"]: n for n in yaml.safe_load(out_guided.read_text(encoding="utf-8"))["nodes"]}
            self.assertIs(nodes_guided["3"].get("require_approval"), True)
            self.assertIsInstance(nodes_guided["9"].get("require_approval"), list)
            self.assertNotIn("require_approval", nodes_guided["0"])
            self.assertNotIn("require_approval", nodes_guided["4"])

        # Shared template stays untouched.
        self.assertEqual(basic.read_bytes(), basic_before)

if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
