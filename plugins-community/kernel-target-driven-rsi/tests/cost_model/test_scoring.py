# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import pytest

from cost_model.scoring import official_score


def test_official_anchor_example_uses_nanoseconds_and_no_score_clipping():
    assert official_score({"case": 6520}, {"case": (10900, 1090)}) == pytest.approx(
        82.18503937007874
    )
    assert official_score({"case": 1090}, {"case": (10900, 1090)}) == 100
    assert official_score({"case": 1000}, {"case": (10900, 1090)}) > 100


def test_missing_baseline_uses_official_ten_microsecond_floor():
    assert official_score({"case": 6000}, {"case": (0, 1000)}) == pytest.approx(
        50 + 50 * 9 / 14
    )


def test_incomplete_case_cannot_predict_a_complete_official_score():
    assert (
        official_score({"a": 6000, "b": None}, {"a": (10000, 1000), "b": (10000, 1000)})
        is None
    )


def test_official_score_uses_equal_case_weights():
    anchors = {"a": (10000, 1000), "b": (10000, 1000)}
    combined = official_score({"a": 6000, "b": 9000}, anchors)
    assert combined == pytest.approx(
        (
            official_score({"a": 6000}, {"a": anchors["a"]})
            + official_score({"b": 9000}, {"b": anchors["b"]})
        )
        / 2
    )
