# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Checks for per-core CSV provenance, conservative endpoint pairing and previews."""

import json
import os

import pytest
from prof_markers import compact, query, table

HEADER = "打点标识,Cycle,Cycle间隔,PC指针\n"
PAIR = ("65577", "65578")
FIRST = "TIME_STAMP_WRAP_FIRST"


def export(root, rows, core=18):
    target = root / "dump_data" / str(core) / f"time_stamp_core_{core}.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [HEADER]
    previous = 0
    for marker, cycle in rows:
        lines.append(f"{marker},{cycle},{cycle - previous},{2**64 - len(lines)}\n")
        previous = cycle
    target.write_text("".join(lines), encoding="utf-8-sig")
    return target


def test_interleaved_rows_and_exact_cycles(tmp_path):
    start, end = PAIR
    base = 2**63 + 113
    path = export(
        tmp_path, [(FIRST, base), (start, base + 7), (50, base + 9), (end, base + 10)]
    )
    raw = query(path)
    assert raw["status"] == "available"
    assert raw["records"][0]["gap"] == base
    assert [r["kind"] for r in raw["records"]] == [
        "framework",
        "user",
        "framework",
        "user",
    ]
    assert raw["intervals"] == [] and "stats" not in raw
    assert "65578 user" in table(compact(raw))
    data = query(tmp_path, pair=PAIR)
    assert json.loads(json.dumps(data, allow_nan=False)) == data
    assert data["stats"]["n"] == 1 and data["stats"]["median"] == 3
    assert data["intervals"] == [
        {
            "path": str(path),
            "core": 18,
            "execution": 1,
            "iteration": 1,
            "start_line": 3,
            "end_line": 5,
            "start_cycle": base + 7,
            "end_cycle": base + 10,
            "start_pc": str(2**64 - 2),
            "end_pc": str(2**64 - 4),
            "cycles": 3,
        }
    ]
    assert compact(data) is data and "records" not in data
    assert f"3-5 {base + 7}/{base + 10} 3" in table(data)


def test_limits_are_per_preview_after_all_observations(tmp_path):
    for core in range(8):
        export(tmp_path, [(PAIR[0], 100), (50, 101), (PAIR[1], 102 + core)], core)
    data = query(tmp_path, pair=PAIR, limit=1)
    assert data["files"] == 8 and data["status"] == "available"
    assert data["truncated"]
    assert data["counts"] == {
        "records": 24,
        "issues": 0,
        "intervals": 8,
        "marker_counts": 3,
    }
    assert all(len(data[k]) == 1 for k in ("records", "intervals", "marker_counts"))
    assert data["stats"]["n"] == 8 and data["stats"]["median"] == 5.5
    assert data["stats"]["min"] == 2 and data["stats"]["max"] == 9
    assert query(tmp_path, pair=PAIR, core=0)["stats"]["n"] == 1
    missing = query(tmp_path, pair=PAIR, core=8)
    assert missing["status"] == "unavailable" and missing["stats"]["n"] == 0


def test_no_cross_file_core_or_execution_pairing(tmp_path):
    a, b = PAIR
    export(tmp_path / "run1", [(a, 10)])
    export(tmp_path / "run1", [(b, 20)], core=19)
    export(tmp_path / "run2", [(b, 50)])
    export(tmp_path / "run3", [(a, 1), (FIRST, 5), (b, 10), (a, 11), (b, 13)])
    export(tmp_path / "run4", [(50, 20)])
    data = query(tmp_path, pair=PAIR)
    assert data["status"] == "partial"
    assert data["counts"]["issues"] == 6
    assert [i["code"] for i in data["issues"]] == [
        "missing_end",
        "missing_start",
        "missing_start",
        "missing_end",
        "missing_start",
        "missing_pair",
    ]
    assert data["stats"]["n"] == 1
    (interval,) = data["intervals"]
    assert (interval["execution"], interval["iteration"], interval["cycles"]) == (
        2,
        1,
        2,
    )
    limited = query(tmp_path, pair=PAIR, limit=1)
    assert limited["stats"] == data["stats"] and len(limited["issues"]) == 1


def test_ambiguous_groups_excluded_then_pairing_recovers(tmp_path):
    a, b = PAIR
    rows = [a, a, b, a, b, b, a, 50, b, a, b, a]
    data = query(export(tmp_path, zip(rows, range(100, 200))), pair=PAIR)
    assert [i["code"] for i in data["issues"]] == [
        "ambiguous_pair",
        "ambiguous_pair",
        "missing_end",
    ]
    assert [(i["previous_line"], i["line"]) for i in data["issues"][:2]] == [
        (2, 3),
        (6, 7),
    ]
    assert [(r["iteration"], r["cycles"]) for r in data["intervals"]] == [
        (4, 2),
        (5, 1),
    ]
    assert data["stats"]["n"] == 2 and data["status"] == "partial"


@pytest.mark.parametrize(
    "bad,code",
    [
        ("50,9,-1,1", "cycle_regression"),
        ("50,11,2,1", "gap_mismatch"),
        ("50,11.0,1,1", "invalid_row"),
        ("50,11,1", "invalid_row"),
        ("50,NaN,1,1", "invalid_row"),
        ("50,11,1,Inf", "invalid_row"),
        (f"50,{2**64},1,0", "invalid_row"),
        ("50,11,1,-1", "invalid_row"),
        (",11,1,2", "invalid_row"),
    ],
)
def test_corruption_breaks_pending_pair(tmp_path, bad, code):
    path = tmp_path / "time_stamp_core_2.csv"
    path.write_text(
        HEADER + f"65577,10,10,0x10\n{bad}\n65578,12,1,0x11\n"
        "65577,13,1,0x12\n\n65578,14,1,0x13\n",
        encoding="utf-8",
    )
    data = query(path, pair=PAIR)
    assert data["status"] == "partial"
    assert (data["issues"][0]["code"], data["issues"][0]["line"]) == (code, 3)
    (interval,) = data["intervals"]
    assert (interval["cycles"], interval["start_line"], interval["end_line"]) == (
        1,
        5,
        7,
    )
    assert interval["start_pc"] == "0x12"


def test_empty_invalid_and_inconsistent_files(tmp_path):
    assert query(tmp_path)["status"] == "unavailable"
    (tmp_path / "time_stamp_core_1.csv").write_bytes(b"\xff")
    (tmp_path / "time_stamp_core_2.csv").write_text(HEADER + '"bad', encoding="utf-8")
    (tmp_path / "time_stamp_core_3.csv").write_text(
        HEADER.replace("PC指针", "Cycle"), encoding="utf-8"
    )
    (tmp_path / "time_stamp_core_unknown.csv").write_text(HEADER, encoding="utf-8")
    invalid = export(tmp_path, [(50, 50)], 5)
    invalid.rename(invalid.with_name("time_stamp_core_6.csv"))
    export(tmp_path, [], 7)
    bad = query(tmp_path, pair=PAIR)
    assert bad["status"] == "unavailable" and bad["stats"]["n"] == 0
    assert {i["code"] for i in bad["issues"]} == {
        "conflicting_core",
        "no_valid_rows",
        "read_error",
        "invalid_header",
        "unknown_core",
    }
    good = query(export(tmp_path / "quoted\nname", [(FIRST, 1)]))
    text = table({"runs": [bad, good, {"status": "failed", "reason": "bad\tpath"}]})
    assert "available" in text and "failed" in text and "quoted\\nname" in text
    assert "bad\\tpath" in text and "read_error" in text


@pytest.mark.parametrize("pair", [("a", "a"), ("", "b"), ("a", 1), ["a"], "ab"])
def test_bad_pair(tmp_path, pair):
    with pytest.raises(ValueError, match="distinct"):
        query(tmp_path, pair=pair)


def test_bad_tail_does_not_erase_complete_intervals(tmp_path):
    path = export(tmp_path, [(PAIR[0], 3), (PAIR[1], 7)])
    with path.open("a", encoding="utf-8") as stream:
        stream.write('"unfinished')
    data = query(path, pair=PAIR)
    assert data["status"] == "partial" and data["stats"]["median"] == 4
    assert data["issues"][0]["code"] == "read_error"


def test_repeated_rows_keep_issues_bounded(tmp_path):
    path = export(tmp_path, [(PAIR[0], 0)] + [(PAIR[1], i) for i in range(100)])
    data = query(path, pair=PAIR, limit=1)
    assert data["truncated"] and data["counts"]["issues"] == 99
    assert len(data["issues"]) == 1 and data["issues"][0]["code"] == "ambiguous_pair"
    assert data["stats"]["n"] == 0


def test_aliases_cannot_fabricate_a_core(tmp_path):
    source = export(tmp_path, [(PAIR[0], 8), (PAIR[1], 13)], core=1)
    alias = tmp_path / "time_stamp_core_2.csv"
    alias.symlink_to(source)
    data = query(tmp_path, pair=PAIR)
    assert data["status"] == "partial" and data["stats"]["n"] == 1
    assert data["intervals"][0]["core"] == 1
    assert data["issues"] == [{"code": "symlink_skipped", "path": str(alias)}]
    assert query(tmp_path, pair=PAIR, core=2)["stats"]["n"] == 0
    assert query(alias, pair=PAIR)["intervals"] == data["intervals"]


def test_hard_links_are_ambiguous_even_with_core_filter(tmp_path):
    source = export(tmp_path, [(PAIR[0], 8), (PAIR[1], 13)], core=1)
    alias = tmp_path / "time_stamp_core_2.csv"
    os.link(source, alias)
    for core in (1, 2, None):
        data = query(tmp_path, pair=PAIR, core=core)
        assert data["status"] == "unavailable" and data["stats"]["n"] == 0
        assert [i["code"] for i in data["issues"]] == ["duplicate_source"] * 2


@pytest.mark.parametrize("gap", [-1, 0, 8])
def test_bad_first_gap_is_visible_but_never_used_as_start(tmp_path, gap):
    path = tmp_path / "time_stamp_core_0.csv"
    path.write_text(
        HEADER + f"65577,10,{gap},1\n65578,15,5,2\n"
        "TIME_STAMP_WRAP_FIRST,20,5,0\n65577,21,1,3\n65578,24,3,4\n",
        encoding="utf-8",
    )
    data = query(path, pair=PAIR)
    assert data["status"] == "partial"
    (issue,) = data["issues"]
    assert issue["code"] == "gap_mismatch" and issue["line"] == 2
    assert issue["gap"] == gap and issue["previous_cycle"] == 0
    assert [(r["execution"], r["cycles"]) for r in data["intervals"]] == [
        (1, 5),
        (2, 3),
    ]
