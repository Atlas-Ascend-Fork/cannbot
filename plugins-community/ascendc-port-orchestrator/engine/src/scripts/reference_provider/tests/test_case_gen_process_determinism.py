# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software; you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Reference inputs remain identical across Python processes and hash seeds."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


_PLUGIN = Path(__file__).resolve().parents[5]
_REFERENCE_ROOTS = {
    "plugin": _PLUGIN / "scripts/reference_provider",
    "engine": _PLUGIN / "engine/src/scripts/reference_provider",
}


def _schema_for(kind):
    schema = {
        "op_name": "process_determinism",
        "formula": "identity",
        "tensor_inputs": [{"name": "x"}],
        "scalar_inputs": [],
        "tensor_output": "out",
        "rank": 1,
        "base_shape_filter": lambda shape: shape[0] <= 32768,
    }
    if kind == "tuple_of_int":
        schema["scalar_inputs"] = [
            {
                "name": "padding",
                "dtype": "tuple_of_int",
                "default": [0, 0],
                "length_derive": lambda shape: 8,
                "value_range": [0, 1000000],
            }
        ]
    elif kind == "list_of_tensors":
        schema["tensor_inputs"] = [
            {
                "name": name,
                "kind": "list_of_tensors",
                "list_length_plan": [2, 3],
                "per_item_shape_derive": lambda shape, index, length: [8 + index],
            }
            for name in ("parts", "other_parts")
        ]

    return schema


def _check_tuple(case):
    value = case["inputs"]["padding"]
    assert isinstance(value, tuple)
    assert len(value) == 8
    assert all(isinstance(item, int) and 0 <= item <= 1000000 for item in value)
    return value


def _check_tensor_lists(case, torch):
    lengths = set()
    for name in ("parts", "other_parts"):
        items = case["inputs"][name]
        assert isinstance(items, list)
        assert len(items) == case["meta"][f"list_length_{name}"]
        lengths.add(len(items))
        for index, item in enumerate(items):
            assert item.dtype == torch.float32
            assert list(item.shape) == [8 + index]
    assert not torch.equal(case["inputs"]["parts"][0], case["inputs"]["other_parts"][0])
    return lengths


def _probe(reference_root, kind):
    sys.path.insert(0, reference_root)
    import torch
    from case_gen import case_data_sha256, dataset_data_sha256, generate_cases

    cases = generate_cases(
        _schema_for(kind), coverage_tier="pilot", dtype=torch.float32
    )
    assert cases
    tuples = []
    lengths = set()
    for case in cases:
        if kind == "tuple_of_int":
            tuples.append(_check_tuple(case))
        elif kind == "list_of_tensors":
            lengths.update(_check_tensor_lists(case, torch))
    if kind == "list_of_tensors":
        assert lengths == {2, 3}
    return {
        "dataset_hash": dataset_data_sha256(cases),
        "case_hashes": [case_data_sha256(case) for case in cases],
        "case_shapes": [case["shape"] for case in cases],
        "case_names": [case["name"] for case in cases],
        "tuple_values": tuples,
    }


def _run_probe(reference_root, kind, hash_seed):
    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = "1"
    env["MKL_NUM_THREADS"] = "1"
    if hash_seed is None:
        env.pop("PYTHONHASHSEED", None)
    else:
        env["PYTHONHASHSEED"] = hash_seed
    result = subprocess.run(
        [sys.executable, __file__, str(reference_root), kind],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("source", ["plugin", "engine"])
@pytest.mark.parametrize("kind", ["tuple_of_int", "list_of_tensors", "tensor"])
def test_reference_inputs_reproducible_across_processes(source, kind):
    results = [
        _run_probe(_REFERENCE_ROOTS[source], kind, seed) for seed in ("1", "2", None)
    ]
    assert results[0] == results[1] == results[2]


@pytest.mark.parametrize("source", ["plugin", "engine"])
@pytest.mark.parametrize("kind", ["tuple_of_int", "list_of_tensors", "tensor"])
def test_staged_reference_matches_bundled_provider(source, kind, tmp_path):
    reference_root = _REFERENCE_ROOTS[source]
    if source == "plugin":
        shutil.copy2(reference_root / "case_gen.py", tmp_path)
    else:
        subprocess.run(
            [sys.executable, str(reference_root / "case_shared.py"), str(tmp_path)],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
    assert _run_probe(reference_root, kind, "1") == _run_probe(tmp_path, kind, "2")


if __name__ == "__main__":
    json.dump(_probe(sys.argv[1], sys.argv[2]), sys.stdout)
