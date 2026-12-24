# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline msopprof visualizations, including Source-only zero placeholders."""

import io
import json
import struct

import pytest
from prof_archive import Archive
from prof_msop_blocks import iter_blocks
from prof_msop_pc import read_pc

ALL = "Stall Sampling(All Samples)"
WAIT = "Stall Sampling(Not Issue)"
BINARY = "visualize_data.bin"


def block(tag, payload, version=None):
    if version is None:
        version = 0 if tag == 4 else 90
    if not isinstance(payload, bytes):
        payload = json.dumps(payload).encode()
    pad = -len(payload) % 4
    header = struct.pack("<QBBBB", len(payload) + pad, tag, pad, version, 90)
    return header + (bytes(4096) if tag == 1 else b"") + payload + bytes(pad)


def stalls(n):
    return {
        "IBuf_Empty": 0,
        "Nop_Cycles": n,
        "Scoreboard_Not_Ready": 0,
        "Register_bank_conflict": 0,
        "Resource_conflict": 0,
        "Warp_Level_Sync": 0,
        "Divergence_Stack_Spill": 0,
        "Others": 0,
    }


def instruction(addr, n=0, active=0):
    return {
        "Address": addr,
        "Source": "LDG R4",
        "GPR Status": [{"regIndex": "R4"}],
        "Instructions Executed": [16],
        "GPR Count": 2,
        "Process Bytes": -1,
        ALL: {"Details": dict(stalls(n), Active=active), "Percent": 0.5},
        WAIT: {"Details": stalls(n), "Percent": 0.7},
    }


def code(*rows, declared=True):
    fields = {WAIT: 100, ALL: 100} if declared else {"Address": 3}
    return block(
        4,
        {
            "Cores": ["ALL"],
            "Instructions": rows,
            "Instructions Dtype": {"Instructions": fields},
        },
    )


def source(cores=None):
    line = {
        "Address Range": [["0x1000", "0x1008"], ["0x1008", "0x1008"]],
        "Line": 19,
        "Instructions Executed": [32],
    }
    return block(
        3, {"Cores": cores or ["ALL"], "Files": [{"Source": "a.asc", "Lines": [line]}]}
    )


def summary(n):
    return block(15, {"top_stall_reason_table": stalls(n)})


def read(root, data, **kwargs):
    path = root / BINARY
    path.write_bytes(data)
    with Archive(path) as archive:
        return read_pc(archive.leaves[0], BINARY, **kwargs)


def base(root, text="0x1000"):
    path = root / "dump/pc_start_addr.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    return path


def sample_with_store():
    row = instruction("0x1008", 10, 1)
    store = instruction("0x1380")
    store.update(
        {"Source": "STG", "Process Bytes": 16384, "AscendC Inner Code": "a.asc:24"}
    )
    return (
        block(1, b"x")
        + source()
        + code(instruction("0x1000", 2, 9), row, store)
        + summary(12)
    )


def test_address_filter_after_summary_and_limits(tmp_path):
    data = sample_with_store()
    path = base(tmp_path)
    path.with_name("pc_start_pcsampling.txt").write_text("0x100")
    result = read(tmp_path, data, base_file=path, limit=1)
    assert result["status"] == "available" and result["provider"] == "msopprof"
    assert result["instruction_count"] == 3 and result["nonzero_pcs"] == 2
    assert result["coverage"]["positive_line"] == {"pcs": 3, "counts": 12}
    assert result["coverage"]["process_bytes"]["pcs"] == 1
    assert result["coverage"]["complete_samples"]["pcs"] == 3
    assert result["top_stall_reason_table"] == stalls(12)
    assert result["distribution"]["nop_cycles"] == 12
    assert (
        result["counts"] == 12 and result["active"] == 10 and result["all_counts"] == 22
    )
    assert result["pc_kind"] == "relative" and result["code_base"] == "0x1000"
    (first,) = result["instructions"]
    assert first["pc"] == "0x380" and first["raw_pc"] == "0x1380"
    assert first["executions"] == [16] and first["process_bytes"] == 16384
    assert first["counts"] == first["active"] == first["all_counts"] == 0
    assert first["disassembly"] == {"instruction": "STG"}
    assert first["gpr_count"] == 2 and first["gpr_status"] == [{"regIndex": "R4"}]
    assert first["source"] == [{"file": "a.asc", "line": 24}]
    (hot,) = result["hotspots"]
    assert (
        hot["pc"] == "0x8"
        and hot["wait_fraction"] == 0.7
        and hot["all_fraction"] == 0.5
    )
    assert hot["source"] == [{"file": "a.asc", "line": 19}]
    for query in (0x8, 0x1008):
        one = read(tmp_path, data, address=query, base_file=path)
        assert one["counts"] == 12 and one["instruction_count"] == 3
        assert one["selection"] == {"address": hex(query), "matches": 1}
        assert one["instructions"][0]["counts"] == 10
        assert one["instructions"][0]["all_counts"] == 11
        assert one["source_lines"][0]["executions"] == [32]
    missing = read(tmp_path, data, address=0x100, base_file=path)
    assert missing["selection"]["matches"] == 0
    assert (
        not missing["hotspots"]
        and not missing["instructions"]
        and not missing["source_lines"]
    )
    direct = read(tmp_path, data, address=0x1008)
    assert direct["pc_kind"] == "absolute"
    assert direct["instructions"][0]["pc"] == "0x1008"


def test_undeclared_placeholders_are_not_measured_zeros(tmp_path):
    row = instruction("0x0")
    missing = read(tmp_path, code({"Address": 0}))
    assert missing["sampling_status"] == "missing" and missing["counts"] is None
    placeholders = read(tmp_path, code(row, declared=False))
    assert placeholders["sampling_status"] == "not_declared"
    assert placeholders["counts"] is placeholders["active"] is None
    assert (
        placeholders["instructions"][0]["raw_sampling"][ALL]["Details"]["Active"] == 0
    )
    zeros = read(tmp_path, code(row))
    assert zeros["sampling_status"] == "available" and zeros["all_counts"] == 0
    assert zeros["instructions"][0]["process_bytes"] == -1 and not zeros["hotspots"]
    issued = read(tmp_path, code(instruction("0x0", 0, 3)))
    assert issued["counts"] == 0 and issued["active"] == issued["all_counts"] == 3
    assert issued["sampling_status"] == "available" and not issued["hotspots"]


def test_unavailable_fields_and_conflicting_summaries(tmp_path):
    row = instruction("0x1", 2, "NA")
    row[WAIT]["Details"]["Others"] = -1
    row[ALL]["Details"]["Others"] = -1
    row.update(
        {"Process Bytes": 0, "GPR Count": "NA", "Instructions Executed": [-1, 0, "NA"]}
    )
    other = instruction("0x2", 4)
    other[WAIT]["Details"]["Nop_Cycles"] = 1
    result = read(tmp_path, code(row, other) + summary(10))
    assert result["status"] == "partial" and result["sampling_status"] == "partial"
    assert (
        result["counts"] == 2 and result["active"] == 0 and result["all_counts"] is None
    )
    assert result["failures"] == {
        "incomplete_samples": 2,
        "conflicting_stall_counters": 1,
        "block15_mismatch": 1,
    }
    one = result["instructions"][0]
    assert (
        "others" not in one["distribution"]
        and one["raw_sampling"][WAIT]["Details"]["Others"] == -1
    )
    assert (
        one["active"] is None and one["gpr_count"] == "NA" and one["process_bytes"] == 0
    )
    assert one["executions"] == [-1, 0, "NA"]


@pytest.mark.parametrize("text", ["0x1000 0x2000", "-1", "0x2000", "0" * 80, ""])
def test_invalid_base_remains_absolute(tmp_path, text):
    result = read(tmp_path, code(instruction("0x1000")), base_file=base(tmp_path, text))
    assert result["pc_kind"] == "absolute" and result["annotation_issues"]
    assert result["instructions"][0]["pc"] == "0x1000"


def test_wrong_report_and_address_collisions(tmp_path):
    path = base(tmp_path)
    data = code(instruction("0x1000"), instruction("0x2000"))
    another = tmp_path / "other"
    another.mkdir()
    result = read(another, data, base_file=path, address=0x1000)
    assert result["pc_kind"] == "absolute" and result["selection"]["matches"] == 1
    result = read(tmp_path, data, base_file=path, address=0x1000)
    assert result["selection"]["matches"] == 2
    assert {r["pc"] for r in result["instructions"]} == {"0x0", "0x1000"}


def test_duplicate_address_and_unusable_rows(tmp_path):
    data = code(
        None,
        {"Address": True},
        instruction("0xFF", 2),
        instruction("ff", 4),
        instruction("0", 3),
    )
    result = read(tmp_path, data)
    assert result["instruction_count"] == 5 and result["counts"] == 3
    assert result["failures"] == {"invalid_pc": 2, "duplicate_pc": 1}
    assert result["coverage"]["missing_positive_line"]["pcs"] == 1


@pytest.mark.parametrize(
    ("data", "status"),
    [
        (block(5, {}), "missing_block"),
        (block(4, {}, version=1), "unavailable"),
        (block(4, b"[]"), "unavailable"),
        (block(4, b"{"), "unavailable"),
        (block(4, b'{"Instructions":[NaN]}'), "unavailable"),
        (code() + code(), "multiple_blocks"),
        (code(), "empty"),
        (code("bad"), "no_valid_rows"),
        (block(4, {}), "missing_columns"),
    ],
)
def test_invalid_or_missing_code(tmp_path, data, status):
    result = read(tmp_path, data)
    assert result["status"] == status and "counts" not in result


@pytest.mark.parametrize(
    "extra",
    [
        source() + source(),
        source(["other"]),
        block(3, {}, version=1),
        block(3, b"{"),
        summary(3) + summary(4),
    ],
)
def test_optional_blocks_are_independent(tmp_path, extra):
    result = read(tmp_path, extra + code(instruction("0x1000", 2)))
    assert result["status"] == "partial" and result["annotation_issues"]
    assert result["counts"] == 2 and result["instructions"][0]["source"] == []
    assert "top_stall_reason_table" not in result


@pytest.mark.parametrize(
    "data", [b"x", block(4, {})[:-1], block(1, b"abcd")[:-1], block(4, {})[:-1] + b"x"]
)
def test_invalid_headers_padding_and_truncation(data):
    with pytest.raises(ValueError, match="visualize_data.bin"):
        list(iter_blocks(io.BytesIO(data)))


def test_source_and_summary_without_instruction_block(tmp_path):
    result = read(tmp_path, source() + summary(19))
    assert result["status"] == "missing_block" and "counts" not in result
    assert result["top_stall_reason_table"]["Nop_Cycles"] == 19
    assert result["source_line_count"] == 1
    assert result["source_lines"][0]["executions"] == [32]
    assert result["source_lines"][0]["raw_address_ranges"][0] == ["0x1000", "0x1008"]


def test_only_one_sampling_projection(tmp_path):
    row = instruction("0x8", 2, 3)
    del row[WAIT]
    result = read(tmp_path, code(row))
    assert result["counts"] == 2 and result["active"] == 3 and result["all_counts"] == 5
    row = instruction("0x8", 2, 3)
    del row[ALL]
    result = read(tmp_path, code(row))
    assert result["counts"] == 2 and result["active"] is result["all_counts"] is None
    assert result["sampling_status"] == "partial"


def test_malformed_source_ranges_leave_instruction_sampling_intact(tmp_path):
    lines = [{"Line": 12, "Address Range": [["0xff", "0x20"], [], [10, 20]]}]
    data = block(3, {"Files": [{"Source": "x", "Lines": lines}]})
    result = read(tmp_path, data + code(instruction(20, 2, 3)))
    assert result["status"] == "partial" and result["failures"] == {"invalid_range": 2}
    assert result["all_counts"] == 5 and result["sampling_status"] == "available"
    assert result["instructions"][0]["source"] == [{"file": "x", "line": 12}]


def test_multiple_core_groups_are_preserved(tmp_path):
    row = instruction("0x8")
    row["Instructions Executed"] = [2, 6]
    row["Process Bytes"] = [-1, 128]
    result = read(
        tmp_path, block(4, {"Cores": ["aic0", "aic1"], "Instructions": [row]})
    )
    assert result["cores"] == ["aic0", "aic1"]
    assert (
        result["coverage"]["executions"]["pcs"]
        == result["coverage"]["process_bytes"]["pcs"]
        == 1
    )
    assert result["instructions"][0]["executions"] == [2, 6]
    assert result["instructions"][0]["process_bytes"] == [-1, 128]


def test_missing_dtype_cannot_confirm_zero_samples(tmp_path):
    data = block(4, {"Instructions": [instruction("0x10")]})
    for extra in (
        b"",
        summary("NA"),
        block(15, {"top_stall_reason_table": {"Other": 0}}),
    ):
        result = read(tmp_path, data + extra)
        assert result["sampling_status"] == "not_declared"
        assert result["counts"] is result["active"] is result["all_counts"] is None
        assert result["instructions"][0]["raw_sampling"][ALL]["Details"]["Active"] == 0
    assert read(tmp_path, data + summary(0))["all_counts"] == 0
    active = read(tmp_path, block(4, {"Instructions": [instruction("0x10", 0, 1)]}))
    assert active["sampling_status"] == "available" and active["active"] == 1
    empty = read(tmp_path, code())
    assert empty["sampling_status"] == empty["status"] == "empty"


def test_address_limit_keeps_matching_range(tmp_path):
    rows = [{"Line": 19, "Address Range": [["0x1000", "0x1004"], ["0x1008", "0x1010"]]}]
    data = block(3, {"Files": [{"Source": "a.asc", "Lines": rows}]}) + code(
        instruction("0x1010")
    )
    for pc in (0x10, 0x1010):
        result = read(tmp_path, data, base_file=base(tmp_path), address=pc, limit=1)
        (line,) = result["source_lines"]
        assert line["range_count"] == 2
        assert line["raw_address_ranges"] == [["0x1008", "0x1010"]]


def test_standalone_source_samples_stay_at_line_granularity(tmp_path):
    row = {
        "Line": 24,
        "Address Range": [["0x0", "0x4"]],
        ALL: {"Details": dict(stalls(3), Active=1)},
    }
    data = block(3, {"Files": [{"Source": "b.asc", "Lines": [row]}]})
    result = read(tmp_path, data)
    assert result["source_sampling_status"] == "available"
    assert "counts" not in result and "instructions" not in result
    assert result["source_lines"][0]["counts"] == 3
    assert result["source_lines"][0]["active"] == 1
