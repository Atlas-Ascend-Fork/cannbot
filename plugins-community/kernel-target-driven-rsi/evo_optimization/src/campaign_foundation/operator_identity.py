# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Resolve operator names and source paths from the active campaign."""

from pathlib import Path
import re
import ast
import hashlib


def operator_symbol(name):
    """Convert a CANN Bench operator name to its Python entry point."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
        raise ValueError(f"invalid operator name: {name!r}")
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    # The dimension is one word in the CANN Bench schema:
    # Conv2D -> conv_2d, AdaptiveAvgPool3D -> adaptive_avg_pool_3d.
    words = re.sub(r"([a-z])([A-Z])", r"\1_\2", words)
    words = re.sub(r"([a-z])([0-9])", r"\1_\2", words)
    return words.lower()


def pinned_operator_symbol(config):
    """Resolve the Python entry point from the pinned task schema and golden."""
    task = Path(config.bench_checkout) / "tasks" / config.rel_path
    proto, golden = task / "proto.yaml", task / "golden.py"
    hashes = config.task_hashes
    if "proto.yaml" not in hashes:
        return operator_symbol(config.operator)
    for path in (proto, golden):
        if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[path.name]:
            raise ValueError(f"pinned operator {path.name} changed")
    import yaml

    definition = yaml.safe_load(proto.read_bytes())["operator"]
    if definition["name"] != config.operator:
        raise ValueError("operator name differs from pinned proto")
    schema = definition.get("schema", "")
    match = re.match(r"^([A-Za-z][A-Za-z0-9_]*)\(", schema)
    if not match:
        raise ValueError("pinned proto has no callable schema")
    symbol = match.group(1)
    functions = {
        node.name
        for node in ast.parse(golden.read_bytes()).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    if symbol not in functions:
        raise ValueError(f"pinned golden lacks {symbol} from proto schema")
    return symbol


def registered_callable(package, torch, symbol):
    """Match CANN Bench's lookup for extension-registered and Python operators."""
    operation = getattr(torch.ops.cann_bench, symbol, None)
    if not callable(operation):
        operation = getattr(package, symbol, None)
    if not callable(operation):
        raise AttributeError(
            f"operator {symbol!r} is missing from torch.ops.cann_bench and cann_bench"
        )
    return operation


def operator_source_dir(source, name):
    root = Path(source) / "csrc" / "ops"
    symbol = operator_symbol(name)
    candidates = (root / f"bench_{symbol}", root / symbol)
    return next(
        (path for path in candidates if (path / "op_kernel").is_dir()),
        next((path for path in candidates if path.is_dir()), candidates[0]),
    )
