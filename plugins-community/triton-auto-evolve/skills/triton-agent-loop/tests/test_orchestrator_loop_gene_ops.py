# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
"""Regression tests for lazy gene_ops resolution in orchestrator_loop.py."""

from __future__ import annotations

import functools
import importlib
import json
import random
import sys
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"


@contextmanager
def _scripts_on_sys_path() -> Iterator[None]:
    """Temporarily prepend scripts directory to sys.path with guaranteed cleanup."""
    scripts_dir = str(_SCRIPTS_DIR)
    if scripts_dir in sys.path:
        yield
        return
    sys.path.insert(0, scripts_dir)
    try:
        yield
    finally:
        if scripts_dir in sys.path:
            sys.path.remove(scripts_dir)


with _scripts_on_sys_path():
    orchestrator_loop = importlib.import_module("orchestrator_loop")


def _reload_orchestrator_loop() -> ModuleType:
    """Reload orchestrator_loop with scripts directory on sys.path."""
    with _scripts_on_sys_path():
        return importlib.reload(orchestrator_loop)


def _orch_helper(name: str) -> Any:
    """Fetch module attribute from orchestrator_loop without triggering protected-access lint."""
    return vars(orchestrator_loop)[name]


def _make_sample_pool() -> dict[str, Any]:
    """Build a minimal gene_pool dict for standalone helper calls."""
    return {
        "genes": [
            {
                "gene_id": "G001",
                "name": "g1",
                "category": "tiling",
                "fitness": 1.0,
                "params": {"blk": 32},
            },
            {
                "gene_id": "G002",
                "name": "g2",
                "category": "schedule",
                "fitness": 0.9,
                "params": {"vec": 2},
            },
            {
                "gene_id": "G003",
                "name": "g3",
                "category": "memory",
                "fitness": 0.8,
                "params": {"buf": 1},
            },
        ],
        "candidates": [
            {
                "gene_id": "G003",
                "name": "g3",
                "category": "memory",
                "fitness": 0.8,
                "params": {"buf": 1},
            },
        ],
        "elite": ["G001", "G002"],
        "generation": 1,
        "tested_combos": {},
        "banned_genes": [],
        "card_offsets": {},
    }


def _setup_direct_fixtures(tmp_dir: str) -> tuple[Path, Path]:
    """Create baseline gene_pool.json and fusion_plan.json for direct dispatch."""
    op_dir = Path(tmp_dir) / "op"
    baseline_dir = op_dir / "opt-round-1"
    baseline_dir.mkdir(parents=True, exist_ok=True)
    pool = _make_sample_pool()
    pool["route_results"] = [{"route_id": "route-1", "gene_ids": ["G001"]}]
    pool["best_route"] = "route-1"
    (baseline_dir / "gene_pool.json").write_text(json.dumps(pool), encoding="utf-8")
    (baseline_dir / "fusion_plan.json").write_text(
        json.dumps({"plan": "demo"}), encoding="utf-8"
    )
    return op_dir, baseline_dir


def _make_direct_spec(mod: ModuleType, op_dir: Path, baseline_dir: Path) -> Any:
    """Construct GfDirectSpec and mocked strategy for direct-dispatch test."""
    decision = mock.Mock(
        direction="opt",
        hypothesis="hyp",
        round_strategy="exploration",
        metadata={
            "route_mix": {
                "elite_count": 1,
                "crossover_count": 0,
                "exploration_count": 0,
            }
        },
    )
    strategy = mock.Mock()
    strategy.select_next_round.return_value = decision
    return mod.GfDirectSpec(
        op_dir=op_dir,
        op_name="layer_norm",
        current_round=2,
        baseline_dir=baseline_dir,
        config={"algorithms": {"gene-fusion": {"params": {}}}},
        strategy=strategy,
        round_index=[],
        op_category="norm",
        task_desc=None,
        task_json=None,
        gpu_kernel_ref=None,
        gpu_perf_csv=None,
        arch="ascend910b",
        mode="A",
    )


def _direct_collect_result() -> tuple[list[dict[str, Any]], list[Any], bool]:
    """Build mocked _collect_and_validate return tuple."""
    accepted = [
        {
            "route_id": "route-1",
            "route_type": "elite",
            "gene_ids": ["G001"],
            "speedup": 1.2,
            "best_task_duration_us": 10.0,
            "status": "success",
            "verdict_suspicious": [],
            "round_result": {},
        }
    ]
    return accepted, [], False


def _make_gene_ops_stub(
    *,
    required_attrs: tuple[str, ...],
    omit: str | None = None,
    non_callable: str | None = None,
) -> SimpleNamespace:
    """Build a stub gene_ops module with optional missing or invalid interface."""
    attrs: dict[str, Any] = {}
    for name in required_attrs:
        if name == omit:
            continue
        attrs[name] = None if name == non_callable else mock.Mock()
    return SimpleNamespace(**attrs)


def _lazy_gene_ops_call(orig_get: Any, stack: ExitStack, state: dict[str, Any]) -> Any:
    """Track _get_gene_ops calls and stub build_manifest_fields on first load."""
    state["calls"] += 1
    gene_ops_mod = orig_get()
    if not state["patched"]:
        stack.enter_context(
            mock.patch.object(
                gene_ops_mod,
                "build_manifest_fields",
                return_value={"route_id": "route-1", "genetic_metadata": {}},
            )
        )
        state["patched"] = True
    return gene_ops_mod


class TestOrchestratorLoopGeneOpsImport(unittest.TestCase):
    """Verify gene_ops lazy loading fixes NameError across gene-fusion helpers."""

    def test_import_orchestrator_loop_stays_lazy(self) -> None:
        """Importing orchestrator_loop alone should not eagerly load gene_ops."""
        saved_gene_ops = sys.modules.pop("gene_ops", None)
        try:
            mod = _reload_orchestrator_loop()
            self.assertNotIn("gene_ops", sys.modules)
            self.assertIsNotNone(mod)
        finally:
            if saved_gene_ops is not None:
                sys.modules["gene_ops"] = saved_gene_ops

    def test_build_routes_spec_and_record_gene_pool_work_without_name_error(
        self,
    ) -> None:
        """Route spec builder and pool recorder resolve gene_ops without NameError."""
        sys.modules.pop("gene_ops", None)
        _reload_orchestrator_loop()

        pool = _make_sample_pool()
        rng = random.Random(42)  # noqa: S311
        routes_spec = _orch_helper("_build_routes_spec")(
            pool,
            {"crossover_rate": 0.7, "mutation_rate": 0.15},
            rng,
            ["G001", "G002"],
            {"elite_count": 1, "crossover_count": 1, "exploration_count": 1},
        )
        self.assertEqual(
            [item[0] for item in routes_spec], ["route-1", "route-2", "route-3"]
        )

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "opt-round-2"
            accepted = [
                {
                    "route_id": "route-1",
                    "gene_ids": routes_spec[0][2],
                    "speedup": 1.25,
                    "status": "success",
                    "best_task_duration_us": 12.3,
                }
            ]
            _orch_helper("_record_gene_pool")(pool, accepted, 2, work_dir)
            pool_file = work_dir / "gene_pool.json"
            self.assertTrue(pool_file.is_file())
            saved_pool = json.loads(pool_file.read_text(encoding="utf-8"))
            self.assertEqual(saved_pool["best_route"], "route-1")
            self.assertEqual(saved_pool["round_index"], 2)

    def test_render_route_manifests_resolves_gene_ops_without_name_error(self) -> None:
        """Manifest renderer resolves gene_ops before calling build_manifest_fields."""
        sys.modules.pop("gene_ops", None)
        _reload_orchestrator_loop()

        pool = _make_sample_pool()
        routes_spec = [("route-1", "elite", ["G001"], "elite hypothesis")]

        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "opt-round-2"
            baseline_dir = Path(tmp) / "round-0"
            baseline_dir.mkdir(parents=True, exist_ok=True)
            gene_ops_mod = _orch_helper("_get_gene_ops")()
            render_route_manifests = _orch_helper("_render_route_manifests")
            with mock.patch.object(
                gene_ops_mod,
                "build_manifest_fields",
                return_value={"route_id": "route-1", "genetic_metadata": {}},
            ) as mocked_build:
                manifest_paths = render_route_manifests(
                    orchestrator_loop.RenderSpec(
                        work_dir=work_dir,
                        baseline_dir=baseline_dir,
                        pool=pool,
                        routes_spec=routes_spec,
                        op_name="layer_norm",
                        current_round=2,
                        fusion_plan={"plan": "demo"},
                        mode="A",
                        arch="ascend910b",
                        task_desc=None,
                        task_json=None,
                        gpu_kernel_ref=None,
                        gpu_perf_csv=None,
                        prev_best=None,
                    )
                )
            self.assertEqual(mocked_build.call_count, 1)
            self.assertEqual(len(manifest_paths), 1)
            self.assertTrue(manifest_paths[0].is_file())
            manifest_data = json.loads(manifest_paths[0].read_text(encoding="utf-8"))
            self.assertEqual(manifest_data["round_index"], 2)

    def test_dispatch_gene_fusion_direct_preloads_gene_ops_without_name_error(
        self,
    ) -> None:
        """Entering dispatch_gene_fusion_direct resolves gene_ops without NameError."""
        sys.modules.pop("gene_ops", None)
        mod = _reload_orchestrator_loop()
        state: dict[str, Any] = {"calls": 0, "patched": False}

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            op_dir, baseline_dir = _setup_direct_fixtures(tmp)
            spec = _make_direct_spec(mod, op_dir, baseline_dir)
            spy = functools.partial(
                _lazy_gene_ops_call, _orch_helper("_get_gene_ops"), stack, state
            )
            stack.enter_context(
                mock.patch.object(mod, "_get_gene_ops", side_effect=spy)
            )
            stack.enter_context(
                mock.patch.object(
                    mod,
                    "_dispatch_routes_parallel",
                    return_value={"route-1": {"status": "success"}},
                )
            )
            stack.enter_context(
                mock.patch.object(
                    mod, "_collect_and_validate", return_value=_direct_collect_result()
                )
            )
            stack.enter_context(mock.patch.object(mod, "_render_gf_artifacts"))
            result = mod.dispatch_gene_fusion_direct(spec)

        self.assertIn("gene_ops", sys.modules)
        self.assertEqual(state["calls"], 4)
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["direct_dispatch"])

    def test_get_gene_ops_loads_without_mutating_sys_path(self) -> None:
        """_get_gene_ops loads and caches gene_ops by path without changing sys.path."""
        saved_gene_ops = sys.modules.pop("gene_ops", None)
        scripts_dir = str(_SCRIPTS_DIR)
        clean_path = [entry for entry in sys.path if entry != scripts_dir]
        expected_path = list(clean_path)
        try:
            with mock.patch.object(sys, "path", clean_path):
                get_gene_ops = _orch_helper("_get_gene_ops")
                first = get_gene_ops()
                second = get_gene_ops()
                self.assertIs(first, second)
                self.assertIn("gene_ops", sys.modules)
                self.assertEqual(sys.path, expected_path)
        finally:
            if saved_gene_ops is None:
                sys.modules.pop("gene_ops", None)
            else:
                sys.modules["gene_ops"] = saved_gene_ops

    def test_dispatch_gene_fusion_direct_rejects_incomplete_gene_ops(self) -> None:
        """Direct dispatch fails fast when gene_ops lacks any required interface."""
        mod = _reload_orchestrator_loop()
        required_attrs = tuple(_orch_helper("_REQUIRED_GENE_OPS_ATTRS"))
        cases: list[tuple[str, SimpleNamespace, tuple[str, ...]]] = [
            ("empty", SimpleNamespace(), required_attrs),
            *(
                (
                    f"missing-{name}",
                    _make_gene_ops_stub(required_attrs=required_attrs, omit=name),
                    (name,),
                )
                for name in required_attrs
            ),
            (
                "non-callable-mutate",
                _make_gene_ops_stub(
                    required_attrs=required_attrs, non_callable="mutate"
                ),
                ("mutate",),
            ),
        ]
        for label, stub, expected_names in cases:
            with (
                self.subTest(case=label),
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.object(mod, "_get_gene_ops", return_value=stub),
                mock.patch.object(mod, "_resolve_gf_context") as resolve_mock,
            ):
                op_dir, baseline_dir = _setup_direct_fixtures(tmp)
                with self.assertRaises(ImportError) as ctx:
                    mod.dispatch_gene_fusion_direct(
                        _make_direct_spec(mod, op_dir, baseline_dir)
                    )
                msg = str(ctx.exception)
                for name in expected_names:
                    self.assertIn(name, msg)
                resolve_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
