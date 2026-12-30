#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Check which op-develop tasks can run while a prerequisite is still busy."""

from graphlib import TopologicalSorter
from pathlib import Path

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "op-develop.yaml"


def _runnable_without(blocked):
    """Finish every ready task except the one still in progress."""
    nodes = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["nodes"]
    dependencies = {node["id"]: node.get("depends_on", []) for node in nodes}
    assert blocked in dependencies
    graph = TopologicalSorter(dependencies)
    graph.prepare()
    finished = set()
    while ready := graph.get_ready():
        for task in ready:
            if task != blocked:
                graph.done(task)
                finished.add(task)
    return finished


@pytest.mark.parametrize("blocked", ["write-tiling-ut", "implement-tiling"])
def test_graph_generation_can_overlap_tiling_but_kernel_execution_waits(blocked):
    finished = _runnable_without(blocked)
    assert "generate-kernel-subgraph" in finished
    assert "kernel-impl" not in finished


@pytest.mark.parametrize("blocked", ["design-branches", "gen-golden"])
def test_graph_generation_keeps_input_dependencies(blocked):
    finished = _runnable_without(blocked)
    assert "generate-kernel-subgraph" not in finished
    assert "kernel-impl" not in finished


@pytest.mark.parametrize("blocked", ["generate-kernel-subgraph", "setup-xpu-server"])
def test_kernel_execution_still_requires_graph_and_server(blocked):
    assert "kernel-impl" not in _runnable_without(blocked)
