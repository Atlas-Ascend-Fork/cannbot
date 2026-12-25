#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Coverage is computed on input views, including in-place outputs."""

import csv

import dsl_shape_coverage as sc
import pytest


def suite(path, *rows):
    with path.open("w", newline="") as stream:
        defaults = dict(api_name="aclnnTrial", output_tensor_indexes="(1,)")
        fields = sorted({"testcase_name", *defaults}.union(*rows))
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for index, row in enumerate(rows):
            writer.writerow({"testcase_name": index, **defaults, **row})
    return path


def view(shape, axis=0):
    return dict(tensor_view_shapes=repr((shape, ())), attributes=repr({"axis": axis}))


def test_shape_variation(tmp_path, run_cli):
    prior = suite(tmp_path / "l0.csv", view((2, 3)))
    probe = suite(tmp_path / "new.csv", view((2, 3)), view((2, 3), 1))
    assert sc.coverage(probe)["largest_group"] == 2
    against = run_cli("dsl_shape_coverage.py", str(probe), "--against", str(prior))
    assert against.returncode == 2
    vary = run_cli("dsl_shape_coverage.py", str(probe), "--require-variation")
    assert vary.returncode == 2
    suite(probe, view((2, 3)), view(()), view(None), view((0,)), view(((2,), (3,))))
    assert sc.coverage(probe, [prior])["new_input_shapes"] == 4
    sc.main([str(probe), "--against", str(prior), "--min-cases", "5"])


def test_split_attributes(tmp_path):
    row = dict(view((2, 3)), attributes="{'data': nan}", attributes9="{'axis': -1}")
    path = suite(tmp_path / "split.csv", row)
    assert sc.reduction_axes([path], "axis", [2]) == {2: [1]}
    with pytest.raises(ValueError, match="duplicate attribute"):
        sc.reduction_axes(
            [suite(path, dict(row, attributes1="{'axis': 0}"))], "axis", [2]
        )


def test_compact_empty_outputs(tmp_path):
    row = dict(
        tensor_view_shapes="((2,3,0,4),(2,3,0,4),(2,0,4,4))",
        output_tensor_indexes="(1,2)",
        tensor_view_offsets="(0,0,0)",
        tensor_view_strides="((0,0,4,1),(12,4,4,1),(16,16,4,1))",
        tensor_storage_shapes="((1,),(1,),(1,))",
    )
    path = suite(tmp_path / "compact.csv", row)
    assert sc.compact_empty_outputs(path, [1, 2]) == {1: ["0"], 2: ["0"]}
    sc.main([str(path), "--compact-empty-outputs", "1", "2"])
    for change in (
        dict(tensor_storage_shapes=""),
        dict(tensor_storage_shapes="((1,),(1,),(2,0,4,4))"),
        dict(tensor_view_offsets="(0,1,0)"),
        dict(tensor_view_strides="((0,0,4,1),(0,0,4,1),(16,16,4,1))"),
    ):
        suite(path, dict(row, **change))
        with pytest.raises(ValueError, match="slot"):
            sc.compact_empty_outputs(path, [1, 2])
    suite(path, dict(tensor_view_shapes="((2,3),(0,3))"))
    assert sc.compact_empty_outputs(path, [1]) == {1: []}
    with pytest.raises(ValueError, match="not an output"):
        sc.compact_empty_outputs(path, [0])


def test_axis_by_rank(tmp_path, run_cli):
    path = suite(
        tmp_path / "axis.csv", view((3, 2), -1), view((1, 2)), view((2, 0)), view((2,))
    )
    assert sc.reduction_axes([path], "axis", [1, 2]) == {1: [0], 2: [1]}
    result = run_cli(
        "dsl_shape_coverage.py", str(path), "--axis-attr", "axis", "--axis-ranks", "2"
    )
    assert result.returncode == 2


@pytest.mark.parametrize("axis", [True, 2, -3, 0.0])
def test_bad_axis(tmp_path, axis):
    with pytest.raises(ValueError, match="invalid scalar"):
        sc.reduction_axes([suite(tmp_path / "a.csv", view((3, 2), axis))], "axis", [2])


@pytest.mark.parametrize("offset,storage,stride", [(0, 9, 3), (1, 6, 3), (1, 9, 4)])
def test_offset_requires_compact_slice(tmp_path, offset, storage, stride, run_cli):
    def row(n, size, step):
        return dict(
            view((2, 3)),
            tensor_view_offsets=f"({n},None)",
            tensor_storage_shapes=f"(({size},),None)",
            tensor_view_strides=f"(({step},1),None)",
        )

    path = suite(tmp_path / "offset.csv", row(offset, storage, stride), row(1, 9, 3))
    assert sc.offset_cases(path, [0]) == {0: ["1"]}
    suite(path, row(offset, storage, stride))
    result = run_cli("dsl_shape_coverage.py", str(path), "--offset-inputs", "0")
    assert result.returncode == 2


@pytest.mark.parametrize(
    "field",
    [
        dict(tensor_view_shapes="((-1,),())"),
        dict(output_tensor_indexes="(2,)"),
        dict(output_inplace_indexes="(0,)"),
        dict(output_tensor_indexes=""),
    ],
)
def test_invalid_view(tmp_path, field):
    path = suite(tmp_path / "bad.csv", dict(view((2,)), **field))
    with pytest.raises(ValueError):
        sc.coverage(path)
