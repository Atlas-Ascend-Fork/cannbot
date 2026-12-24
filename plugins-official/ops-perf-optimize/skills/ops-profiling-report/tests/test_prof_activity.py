# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Check compact PMU views against explicit block and sub-block identities."""

from prof_activity import compact, summarize


def write(path, body, name="PipeUtilization"):
    (path / f"{name}.csv").write_text("block_id,sub_block_id," + body)


def test_counters_are_independent_and_compact_retains_coverage(tmp_path):
    write(
        tmp_path,
        "aiv_simt_instructions,aiv_simd_instructions,aiv_time(us),aiv_mte2_time(us),aiv_mte3_time(us)\n"
        "3,vector0,4,3,2,NA,0\n0,vector1,5,0,NA,NA,0\n0,vector0,6,NA,5,NA,0\n"
        "1,vector0,7,2,6,NA,0\n2,vector0,0,2,8,NA,0\n4,vector0,NA,0,1,NA,NA\n",
    )
    data = summarize(tmp_path)
    assert data["status"] == "available"
    assert data["rows"] == 6
    assert data["stats_order"] == ["n", "min", "mean", "max"]
    assert data["pipe_stats_order"] == ["valid", "positive", "min", "max"]
    assert data["pipe_stats"] == {
        "aiv_mte2_time(us)": [0, 0, None, None],
        "aiv_mte3_time(us)": [5, 0, 0, 0],
    }
    simt = data["activity"]["aiv_simt_instructions"]
    assert (simt["positive"], simt["zero"], simt["missing"]) == (4, 1, 1)
    assert simt["positive_blocks"] == {"vector0": "0-1,3", "vector1": "0"}
    assert simt["columns"] == ["aiv_simt_instructions", "aiv_time(us)"]
    assert simt["positive_stats"] == [[4, 4, 5.5, 7], [3, 2, 4.3333333, 6]]
    assert simt["zero_stats"] == [[1, 0, 0, 0], [1, 8, 8, 8]]
    assert data["activity"]["aiv_simd_instructions"]["positive_blocks"] == {
        "vector0": "1-3"
    }
    compact(data)
    assert "zero_stats" not in simt and simt["zero_time"] == {
        "aiv_time(us)": [1, 8, 8, 8]
    }
    assert data["pipe_stats"]["aiv_mte3_time(us)"][1] == 0


def test_partial_and_missing_pairs_join_by_key(tmp_path):
    write(
        tmp_path,
        "aic_mte2_time(us),aic_time(us)\n10,cube0,0,1\n9,cube0,broken,2\n0,cube0,3,4\n",
    )
    write(tmp_path, "GM_to_L1_datas(KB)\n9,cube0,120\n0,cube0,128\n", "Memory")
    write(
        tmp_path,
        "aic_cube_total_instr_number\n9,cube0,8\n0,cube0,0\n11,cube0,2\n",
        "ArithmeticUtilization",
    )
    data = summarize(tmp_path)
    compact(data)
    assert data["status"] == "partial" and data["issues"]
    assert data["pipe_stats"]["aic_mte2_time(us)"] == [2, 1, 0, 3]
    cube = data["activity"]["aic_cube_total_instr_number"]
    assert cube["missing"] == 1 and cube["positive_blocks"] == {"cube0": "9,11"}
    assert cube["positive_stats"] == [[2, 2, 5, 8], [1, 2, 2, 2], [1, 120, 120, 120]]


def test_invalid_count_distinct_from_zero_and_missing(tmp_path):
    write(tmp_path, "aiv_simt_instructions\n0,0,0\n1,0,NA\n2,0,-5\n3,0,broken\n")
    data = summarize(tmp_path)
    compact(data)
    group = data["activity"]["aiv_simt_instructions"]
    assert data["status"] == "partial" and data["issues"]
    assert (group["positive"], group["zero"], group["missing"], group["invalid"]) == (
        0,
        1,
        1,
        2,
    )
    assert "columns" not in group and "positive_stats" not in group


def test_missing_columns_and_independent_pipe_metrics(tmp_path):
    write(tmp_path, "unused\n0,0,1\n")
    data = summarize(tmp_path)
    compact(data)
    assert data["status"] == "missing_columns" and data["expected"]
    assert not data["activity"] and not data["pipe_stats"]
    write(tmp_path, "aiv_mte3_time(us)\n1,0,2.5\n")
    data = summarize(tmp_path)
    compact(data)
    assert data["status"] == "available" and not data["activity"]
    assert data["pipe_stats"] == {"aiv_mte3_time(us)": [1, 1, 2.5, 2.5]}


def test_compact_multiple_launches_preserves_selection(tmp_path):
    for i in (1, 2):
        path = tmp_path / f"OPPROF_{i}"
        path.mkdir()
        write(path, f"aiv_simt_instructions\n{i},0,9\n")
    data = summarize(tmp_path)
    compact(data)
    assert data["status"] == "ambiguous" and data["candidate_count"] == 2
    assert "activity" not in data
    selected = summarize(tmp_path, member="OPPROF_2")
    assert selected["activity"]["aiv_simt_instructions"]["positive_blocks"] == {
        "0": "2"
    }
