# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline discovery uses the selected skill's local files without running its code."""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

import prof_tools
import pytest
import report_contract

SKILL = Path(__file__).resolve().parents[1]
PROVIDER = "npu-compute"


def query(*args):
    parser = argparse.ArgumentParser()
    prof_tools.add_parser(parser.add_subparsers())
    options = parser.parse_args(["tools", *args])
    return options.handler(options)


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    # Override only path resolution so the source checkout can have any gitlink state.
    backend = report_contract.report_adapter(PROVIDER)
    import npu_compute_tools

    monkeypatch.setattr(
        npu_compute_tools, "ROOT", tmp_path / "tools" / "tool-npu-compute"
    )
    monkeypatch.setattr(
        npu_compute_tools,
        "tool_dir",
        lambda: tmp_path / "skills" / "prof" / "tools" / "tool-npu-compute",
    )
    full = tmp_path / "skills" / "tool-npu-compute"
    (full / "assets").mkdir(parents=True)
    (full / "SKILL.md").write_text("full shared skill")
    (full / "scripts").mkdir()
    for name in ("inspect_collection.py", "lookup_metric.py"):
        (full / "scripts" / name).write_text(
            "raise RuntimeError('unexpected upstream execution')"
        )
    field = {
        "name": "aic_mte2_ratio",
        "unit": "比值",
        "formula": "MTE2 / C",
        "dependencies": ["MTE2", "C"],
        "na_conditions": ["C=0"],
    }
    pipe = {
        "output_file": "PipeUtilization.csv",
        "fields": [
            field,
            {
                "name": "aiv_mte2_active_bw(GB/s)",
                "formula": "ActiveBW(bytes, cycles, F_AIV)",
            },
        ],
    }
    data = {
        "schema_version": 2,
        "sections": {
            "PipeUtilization": pipe,
            "Memory": {"fields": [field]},
            "ArithmeticUtilization": {
                "fields": [{"name": "aiv_simt_vf_ratio"}],
                "legacy_field_names": {"aiv_simt_vf_ratio": "aiv_vec_simt_vf_ratio"},
            },
        },
    }
    (full / "assets/metric-catalog.json").write_text(json.dumps(data))
    assert backend.upstream_skill() == full / "SKILL.md"
    return full


def test_targeted_lookup_and_binding(upstream, monkeypatch):
    def unexpected(*a, **k):
        pytest.fail("offline discovery ran an external command")

    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(shutil, "which", unexpected)
    item = query(PROVIDER)["tools"][PROVIDER]
    assert item["guide"].endswith("/TOOL.md")
    assert item["upstream_skill"] == str(upstream / "SKILL.md")
    assert "tool-npu-compute" in item["upstream_hint"]
    assert "scripts/lookup_metric.py" in item["upstream_resources"]
    assert "references/advanced-sections.md" not in item["upstream_resources"]
    context = report_contract.prepare({"tools": [PROVIDER]})["report_context"]
    assert context["upstream_skill"] == item["upstream_skill"]
    assert context["upstream_hint"] == item["upstream_hint"]


def test_catalogue_shows_guide_without_loading_details(upstream, monkeypatch):
    def unexpected(*a, **kw):
        pytest.fail("catalogue read during unrelated discovery")

    monkeypatch.setattr(Path, "read_bytes", unexpected)
    item = query()["tools"][PROVIDER]
    assert "upstream_hint" in item and "upstream_resources" not in item
    assert "metric" not in item
    assert PROVIDER not in query("msopprof")["tools"]
    other = query("msopprof", "--metric", "aic_mte2_ratio")["tools"]["msopprof"]
    assert other["metric"]["status"] == "unsupported"
    assert other["guide"] and "upstream_skill" not in other


def test_metric_is_qualified_and_non_executing(upstream):
    def metric(field):
        return query(PROVIDER, "--metric", field)["tools"][PROVIDER]["metric"]

    result = metric("aic_mte2_ratio")
    assert {m["section"] for m in result["matches"]} == {"Memory", "PipeUtilization"}
    assert result["notation"]["C"] and result["provider"] == PROVIDER
    assert Path(result["source"]).parent == upstream / "assets"
    (one,) = metric("PipeUtilization.aic_mte2_ratio")["matches"]
    assert one["formula"] == "MTE2 / C" and one["na_conditions"] == ["C=0"]
    assert (
        metric("aiv_vec_simt_vf_ratio")["matches"][0]["legacy_name"]
        == "aiv_vec_simt_vf_ratio"
    )
    bw = metric("aiv_mte2_active_bw(GB/s)")
    assert bw["notation"].keys() == {"ActiveBW", "F_AIV"}
    partial = metric("mte2")
    assert (
        partial["status"] == "no_match"
        and partial["candidates"]
        and not partial["matches"]
    )


def test_missing_or_incomplete_skill_does_not_hide_local_tools(upstream):
    (upstream / "scripts/inspect_collection.py").unlink()
    info = query(PROVIDER, "--metric", "aic_mte2_ratio")["tools"][PROVIDER]
    assert info["upstream_skill"] and info["metric"]["matches"]
    assert "inspect_collection" in info["dependency_error"]
    (upstream / "SKILL.md").unlink()
    info = query(PROVIDER, "--metric", "aic_mte2_ratio")["tools"][PROVIDER]
    assert info["metric"]["status"] == "unavailable" and "upstream_skill" not in info
    assert info["capture"] and info["guide"] and "dependency_error" in info
    assert query("msprof")["status"] == "ok"


@pytest.mark.parametrize("content", ["broken", '{"sections":{"Memory":{}}}', None])
def test_catalogue_unavailable(upstream, content):
    p = upstream / "assets/metric-catalog.json"
    if content is None:
        p.unlink()
    else:
        p.write_text(content)
    info = query(PROVIDER, "--metric", "aic_mte2_ratio")
    assert info["status"] == "partial"
    assert info["tools"][PROVIDER]["metric"]["status"] == "unavailable"


def test_linked_install_prefers_local_guide(tmp_path):
    parent = tmp_path / "project/.agents/skills"
    parent.mkdir(parents=True)
    prof = parent / SKILL.name
    prof.symlink_to(SKILL)
    shared = parent / "tool-npu-compute"
    (shared / "scripts").mkdir(parents=True)
    (shared / "SKILL.md").write_text("test")
    (shared / "scripts/inspect_collection.py").write_text("raise AssertionError()")
    out = subprocess.check_output(
        [sys.executable, "-IB", prof / "scripts/prof.py", "tools", PROVIDER],
        cwd=tmp_path,
        env={"PATH": str(tmp_path)},
        text=True,
    )
    assert json.loads(out)["tools"][PROVIDER]["upstream_skill"] == str(
        shared / "SKILL.md"
    )
