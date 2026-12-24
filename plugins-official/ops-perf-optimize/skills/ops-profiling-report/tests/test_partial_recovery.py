# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read interrupted 950 BIU captures without fabricating intervals across gaps."""

import json
import struct

import pytest
from pipeline_metrics import analyze, main, verify_ms_pipeline


def block(*records):
    data = b"".join(struct.pack("<HH", delta, ctrl) for delta, ctrl in records)
    return struct.pack("<HHI", 3, 1, len(data)) + data.ljust(2**21, b"\0")


# VECTOR closes at 17 cycles, SCALAR remains open until another record.
FIRST = block((5, 0xF003), (17, 0xF001))
END = block((2, 0xF000))


@pytest.mark.parametrize(
    "tail,reason", [(2, "truncated_header"), (128, "truncated_block")]
)
def test_partial_torn_block_is_diagnostic_only(tmp_path, tail, reason, capsys):
    path = tmp_path / "timeline.bin.0"
    original = FIRST + END[:tail]
    path.write_bytes(original)
    with pytest.raises(ValueError, match="BIU"):
        analyze(path, "msopprof")
    cmd = ["--kind", "msopprof", "--input", str(path), "--partial"]
    assert main(cmd) == 2
    diag = json.loads(capsys.readouterr().out)
    assert diag["recovery"] == {
        "reason": reason,
        "fragment": path.name,
        "offset": len(FIRST),
        "bytes_used": len(FIRST),
        "bytes_excluded": tail,
    }
    assert diag["status"] == "incomplete" and diag["clock_scope"] == "subcore"
    assert [(row["pipeline"], row["busy_time"]) for row in diag["pipelines"]] == [
        ("VECTOR", 17)
    ]
    report = tmp_path / "report"
    assert main(cmd + ["--case-id", "case", "--report-dir", str(report)]) == 2
    child = json.loads((report / "profile-report.json").read_text())
    assert child["status"] == "incomplete" and child["diagnostics"] == diag
    assert child["diagnostic_only"] and child["measurements"] == []
    assert not child["performance_eligible"]
    verify_ms_pipeline(child, "msopprof")
    assert path.read_bytes() == original
    path.write_bytes(FIRST + END[: tail - 1] + b"\xff")
    with pytest.raises(ValueError, match="pipeline analysis"):
        verify_ms_pipeline(child, "msopprof")


@pytest.mark.parametrize(
    "second,reason",
    [
        (None, "missing_fragment"),
        (b"", "empty_fragment"),
        (END[:2], "truncated_header"),
    ],
)
def test_no_intervals_across_gaps(tmp_path, second, reason):
    first = tmp_path / "timeline.bin.0"
    first.write_bytes(FIRST)
    if second is not None:
        (tmp_path / "timeline.bin.1").write_bytes(second)
    (tmp_path / "timeline.bin.2").write_bytes(END)
    with pytest.raises(ValueError, match="BIU"):
        analyze(first, "msopprof")
    diag = analyze(first, "msopprof", partial=True)
    assert diag["event_count"] == 1
    assert diag["recovery"]["reason"] == reason
    assert diag["recovery"]["fragment"] == "timeline.bin.1"
    assert diag["recovery"]["bytes_excluded"] == len(END) + len(second or b"")
    # Filling the gap links the SCALAR endpoints, which must not happen above.
    (tmp_path / "timeline.bin.1").write_bytes(block((3, 0xF001)))
    full = analyze(first, "msopprof", partial=True)
    assert full == analyze(first, "msopprof")
    assert full["event_count"] == 2 and "recovery" not in full


def test_partial_does_not_accept_unknown_data(tmp_path):
    path = tmp_path / "timeline.bin.0"
    path.write_bytes(FIRST[:128])
    with pytest.raises(ValueError, match="no complete"):
        analyze(path, "msopprof", partial=True)
    path.write_bytes(FIRST + block((3, 0x6000)) + b"\x01")
    with pytest.raises(ValueError, match="unknown BIU control"):
        analyze(path, "msopprof", partial=True)
    path.write_bytes(FIRST + b"\xff" * len(END))
    with pytest.raises(ValueError, match="invalid 950 BIU"):
        analyze(path, "msopprof", partial=True)
    with pytest.raises(ValueError, match="partial recovery requires"):
        analyze(path, "msprof", partial=True)
