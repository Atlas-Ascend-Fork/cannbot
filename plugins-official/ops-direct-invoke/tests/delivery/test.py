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
"""Delivery selection, frozen assembly and source identity regressions."""
import itertools
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'helpers'))
from support import SCRIPTS, run_tests
sys.path.insert(0, str(SCRIPTS))
from assemble_workflow import assemble_template, configure_delivery, load_yaml, write_workflow
from delivery_version import capture, check
from run_workflow import prepare_workflow, validate_dsl_delivery

ROOT = SCRIPTS.parent
TEMPLATE = ROOT / 'orchestrations/workflows/ascend/cannbot-dsl/op-dev.yaml'


class DeliveryTests(unittest.TestCase):
    def assemble(self, folder, selection):
        template = load_yaml(TEMPLATE)
        # External reference copies retain absolute task paths, as required by the PM contract.
        for node in template['nodes']:
            node['yaml'] = str((TEMPLATE.parent / node['yaml']).resolve())
        template['delivery'] = selection
        source = folder / 'input.yaml'
        source.write_text(yaml.safe_dump(template, allow_unicode=True))
        children = {}
        graph = assemble_template(source, children)
        write_workflow(graph, folder / 'workflow.yaml', children)
        return graph, children

    def test_all_extension_combinations_bind_the_actual_final_version(self):
        for review, documentation, performance in itertools.product((False, True), repeat=3):
            with (
                self.subTest(review=review, documentation=documentation, performance=performance),
                tempfile.TemporaryDirectory() as tmp,
            ):
                graph, children = self.assemble(Path(tmp), dict(mode='quick', review=review,
                                                              documentation=documentation, performance=performance))
                validate_dsl_delivery(graph)
                nodes = {node['id']: node for node in graph['nodes']}
                tail = 'local-tuning'
                if performance:
                    self.assertEqual(nodes['performance-optimize']['depends_on'], [tail])
                    tail = 'performance-optimize'
                    self.assertIn(Path('perf-optimize/workflow.yaml'), children)
                if review or documentation:
                    baseline = nodes['delivery-baseline']
                    self.assertEqual(baseline['depends_on'], [tail])
                    expected = 'perf-optimize/HANDOFF.md' if performance else 'impl/DELIVERY.md'
                    self.assertIn(expected, '\n'.join(baseline['approach']))
                    tail = 'delivery-baseline'
                if review:
                    self.assertEqual(nodes['delivery-review']['depends_on'], [tail])
                    self.assertEqual(nodes['delivery-fix']['depends_on'], ['delivery-review'])
                    tail = 'delivery-fix'
                if documentation:
                    self.assertEqual(nodes['documentation']['depends_on'], [tail])
                    expected = 'reviewed.json' if review else 'baseline.json'
                    self.assertIn(expected, '\n'.join(nodes['documentation']['approach']))
                self.assertNotIn('delivery', graph)
                self.assertEqual('delivery-review' in nodes, review)
                self.assertEqual('documentation' in nodes, documentation)
                self.assertEqual('performance-optimize' in nodes, performance)

    def test_mode_presets_and_explicit_overrides(self):
        for selection, review, documentation in [({}, False, False), ({'mode': 'complete'}, True, True),
                ({'mode': 'complete', 'review': False}, False, True)]:
            with tempfile.TemporaryDirectory() as tmp:
                graph, _ = self.assemble(Path(tmp), selection)
                ids = {node['id'] for node in graph['nodes']}
                self.assertEqual('delivery-review' in ids, review)
                self.assertEqual('documentation' in ids, documentation)
                self.assertNotIn('performance-optimize', ids)

    def test_invalid_selection_is_rejected(self):
        for selection in [
            None, [], {'mode': 'stable'}, {'mode': []}, {'review': 'false'},
            {'review': 0}, {'review': 1}, {'unknown': True},
        ]:
            graph = load_yaml(TEMPLATE)
            graph['delivery'] = selection
            with self.subTest(selection=selection), self.assertRaises(ValueError):
                configure_delivery(graph)

    def test_identity_detects_source_test_input_and_evidence_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, tests = root / 'impl', root / 'test'
            source.mkdir()
            tests.mkdir()
            files = [source / 'op.py', tests / 'runner.py', root / 'spec.yaml', root / 'execution.log']
            for file in files:
                file.write_text('original')
            description = dict(source_root=str(source), test_root=str(tests), import_root=str(root),
                results_root=str(root), module='impl.op', entry='run', device='npu:0', status='validated',
                limitations='none', inputs=[str(files[2])], evidence=[str(files[3])])
            manifest = capture(description)
            self.assertEqual(check(manifest), manifest)
            for file in files:
                file.write_text('changed')
                with self.assertRaises(ValueError):
                    check(manifest)
                file.write_text('original')
            (source / 'new.py').write_text('new source')
            with self.assertRaises(ValueError):
                check(manifest)
            (source / 'new.py').unlink()
            (source / 'linked.py').symlink_to(files[2])
            with self.assertRaises(ValueError):
                capture(description)
            (source / 'linked.py').unlink()
            linked_source = root / 'linked-source'
            linked_source.symlink_to(source, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'does not follow symlinks'):
                capture({**description, 'source_root': str(linked_source)})

    def test_complete_delivery_uses_public_harness_and_pinned_tools(self):
        import support
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assemble(folder, {"mode": "complete", "performance": True})
            before = (folder / "workflow.yaml").read_bytes()
            result = subprocess.run([
                sys.executable, str(SCRIPTS / "run_workflow.py"), "--yaml", str(folder / "workflow.yaml"),
                "--work-dir", str(folder), "--provider", "codex", "--prompt", "delivery integration simulation",
                "--harness-skill", str(support.HARNESS_SKILL), "--foreground", "--dry-run",
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual((folder / "workflow.yaml").read_bytes(), before)
            self.assertEqual((folder / "scripts/delivery_version.py").read_bytes(),
                             (SCRIPTS / "delivery_version.py").read_bytes())


def delivery_graph_fixture():
    ids = [
        "design-implementation", "local-tuning", "performance-optimize", "delivery-baseline",
        "delivery-review", "delivery-fix", "documentation",
    ]
    return {"workflow": "op-dev", "nodes": [
        {"id": key, "task_type": "subgraph" if key == "performance-optimize" else "normal",
         "depends_on": [] if index == 0 else [ids[index - 1]]}
        for index, key in enumerate(ids)]}


class LaunchValidationTests(unittest.TestCase):

    def test_each_broken_delivery_dependency_is_rejected(self):
        for index in range(1, len(delivery_graph_fixture()["nodes"])):
            data = delivery_graph_fixture()
            data["nodes"][index]["depends_on"] = ["unrelated"]
            with self.subTest(index=index), self.assertRaises(ValueError):
                validate_dsl_delivery(data)

    def test_missing_nodes_and_mixed_legacy_are_rejected(self):
        for missing in (
            "design-implementation", "local-tuning", "delivery-baseline", "delivery-review", "delivery-fix",
        ):
            data = delivery_graph_fixture()
            data["nodes"] = [n for n in data["nodes"] if n["id"] != missing]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                validate_dsl_delivery(data)
        data = delivery_graph_fixture()
        data["nodes"].append({"id": "review-fix"})
        with self.assertRaises(ValueError):
            validate_dsl_delivery(data)
        with self.assertRaises(ValueError):
            validate_dsl_delivery({
                "workflow": "op-dev",
                "nodes": [
                    delivery_graph_fixture()["nodes"][0],
                    delivery_graph_fixture()["nodes"][-1],
                ],
            })

    def test_legacy_tail_still_rejects_unsafe_documentation(self):
        data = {"workflow": "op-dev", "nodes": [
            {"id": "perf-opt", "task_type": "subgraph"},
            {"id": "documentation", "depends_on": ["implementation"]}]}
        with self.assertRaises(ValueError):
            validate_dsl_delivery(data)
        data["nodes"][1]["depends_on"] = ["perf-opt"]
        validate_dsl_delivery(data)

    def test_first_launch_rejects_without_rewriting_and_recovery_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            path = work / "workflow.yaml"
            data = delivery_graph_fixture()
            data["nodes"][-1]["depends_on"] = ["local-tuning"]
            path.write_text(yaml.safe_dump(data))
            before = path.read_bytes()
            args = SimpleNamespace(template=None)
            with self.assertRaises(ValueError):
                prepare_workflow(args, path, work)
            self.assertEqual(path.read_bytes(), before)
            (work / ".workflow").mkdir()
            (work / ".workflow/status.json").write_text("{}")
            self.assertEqual(prepare_workflow(args, path, work), path)
            self.assertEqual(path.read_bytes(), before)



if __name__ == '__main__':
    run_tests()
