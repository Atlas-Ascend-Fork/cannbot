# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Check SVG output against the raw view values without a plotting library."""

import xml.etree.ElementTree as ET

import pytest
from prof_svg import write


def blocks(values):
    return {
        "path": "/reports/<input & data>/PipeUtilization.csv",
        "rows": [
            {
                "block_id": i,
                "sub_block_id": "vector0",
                "values": {"time": val},
                "group": {"numerical": i % 2 == 0},
                "sources": {"PipeUtilization": i + 2},
            }
            for i, val in enumerate(values)
        ],
        "units": {"time": "us"},
        "selected_columns": ["time"],
    }


def intervals():
    return {
        "path": "/report/trace.json",
        "time_unit": "us",
        "pipelines": [
            {
                "clock": ch,
                "channel": ch,
                "pipeline": "VECTOR",
                "intervals": [[start, start + 3]],
            }
            for ch, start in (("pid0", 4), ("pid1", 10**15))
        ],
    }


def test_standalone_unicode_and_original_protected(tmp_path):
    target = tmp_path / "plot.svg"
    label = '中文 & <script>"hello"</script>\x01'
    panels = [{"label": label, "blocks": blocks([0])}]
    assert write(target, panels, title=label) == str(target)
    saved = target.read_bytes()
    doc = ET.fromstring(saved)
    assert doc.tag == "{http://www.w3.org/2000/svg}svg"
    assert doc.find(".//{*}script") is None
    assert "中文 & <script>" in doc.find("{*}title").text
    assert doc.find(".//{*}rect[@data-value='0']") is not None
    assert (
        doc.find(".//{*}g[@data-source]").get("data-source")
        == panels[0]["blocks"]["path"]
    )
    with pytest.raises(FileExistsError):
        write(target, panels)
    assert target.read_bytes() == saved


def test_comparable_axis_separate_clocks_and_missing_rows(tmp_path):
    target = tmp_path / "mixed.svg"
    write(
        target,
        [
            {
                "label": "比较 · 右侧流水",
                "blocks": blocks([2, 1, None]),
                "intervals": intervals(),
            },
            {
                "label": "Second",
                "blocks": blocks([4, -1]) | {"truncated": True, "matched": 200},
            },
        ],
    )
    tree = ET.parse(target)
    bars = tree.findall(".//{*}rect[@data-block]")
    assert [b.get("data-value") for b in bars] == ["2", "1", "NA", "4", "-1"]
    assert {b.get("data-unit") for b in bars} == {"us"}
    assert bars[0].get("fill") != bars[1].get("fill")
    assert bars[0].get("fill") == bars[3].get("fill")
    assert float(bars[0].get("height")) * 2 == pytest.approx(
        float(bars[3].get("height"))
    )
    assert any("截断" in node.text for node in tree.findall(".//{*}text"))
    segments = tree.findall(".//{*}rect[@data-start]")
    assert [s.get("data-clock") for s in segments] == ["pid0", "pid1"]
    assert [s.get("data-start") for s in segments] == ["4", str(10**15)]
    assert len({s.get("x") for s in segments}) == 1
    assert len({s.get("y") for s in segments}) == 2


def test_large_partial_clock_and_extreme_ranges(tmp_path):
    temp = tmp_path / "extreme.svg"
    write(
        temp,
        [{"blocks": blocks([1e308, -1e308] + [0] * 1200)}, {"intervals": intervals()}],
    )
    root = ET.parse(temp)
    assert len(root.findall(".//{*}rect[@data-block]")) == 1202
    assert len(root.findall(".//{*}rect[@data-clock]")) == 2
    for rect in root.findall(".//{*}rect"):
        for name in ["x", "y", "width", "height"]:
            assert 0 <= float(rect.get(name)) < float("inf")


@pytest.mark.parametrize(
    "panels", [[], [{"blocks": blocks([None])}], [{"intervals": {"pipelines": []}}]]
)
def test_missing_data_no_empty_file(tmp_path, panels):
    target = tmp_path / "out.svg"
    with pytest.raises(ValueError):
        write(target, panels)
    assert not target.exists()


def test_partial_panels_and_timing_origin(tmp_path):
    target = tmp_path / "status.svg"
    rows = blocks([0, 12])
    for row in rows["rows"]:
        row["sub_block_id"] = 0
    failed = {"path": "missing.csv", "status": "failed", "issues": ["missing path"]}
    write(
        target,
        [
            {"label": "Broken", "blocks": failed},
            {
                "label": "One view failed",
                "blocks": rows,
                "intervals": {"status": "failed", "reason": "missing trace"},
            },
            {
                "label": "Aligned",
                "intervals": intervals() | {"time_origin": "987654321.123"},
            },
        ],
    )
    doc = ET.parse(target)
    assert len(doc.findall(".//{*}g[@data-panel]")) == 3
    assert len(doc.findall('.//{*}rect[@data-sub-block="0"]')) == 2
    full = " ".join(doc.getroot().itertext())
    assert all(
        x in full
        for x in ["Broken", "failed", "missing path", "missing trace", "987654321.123"]
    )
