# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
from campaign_foundation.executables import executable_path
from campaign_foundation.research import ResearchConfig, collect
from campaign_foundation.search import EvolutionSearch, SearchConfig
from campaign_foundation.state import Campaign, _digest
from test_foundation import FakeSteps, source_fixture, valid_report


def _write_research_tools(bundle, profile_hash):
    resolver = bundle / "tools/target_resolver.py"
    resolver.parent.mkdir(parents=True)
    resolver.write_text(
        'import json\nprint(json.dumps({"resolved_target": {"soc_version": "Ascend910B4", '
        '"device_track": "ascend910b", "resolution": "exact", '
        f'"profile_sha256": "{profile_hash}"' + "}}))\n"
    )
    scanner = bundle / "tools/invariants/run_all.py"
    scanner.parent.mkdir(parents=True)
    scanner.write_text(
        'import json,sys\nprint(json.dumps({"resolved_target": '
        '{"soc_version": "Ascend910B4"}, "summary": {"pass": 1, "fail": 1, '
        '"indeterminate": 0, "not_applicable": 0, "total": 2}, '
        '"invariants": []}))\nsys.exit(1)\n'
    )
    skill = bundle / "skills/ascendc-reasoning/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("# reasoning\n")
    return skill


def _commit_research_bundle(bundle):
    subprocess.check_call([executable_path("git"), "init", "-q", str(bundle)])
    subprocess.check_call([executable_path("git"), "-C", str(bundle), "add", "."])
    subprocess.check_call(
        [
            executable_path("git"),
            "-C",
            str(bundle),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "bundle",
        ]
    )
    commit = subprocess.check_output(
        [executable_path("git"), "-C", str(bundle), "rev-parse", "HEAD"], text=True
    ).strip()
    return commit


def test_pinned_research_tools_are_advisory_and_feed_roles(tmp_path):
    cfg = source_fixture(tmp_path)
    source = tmp_path / "source"
    op = source / "csrc/ops/bench_exp/op_kernel"
    op.mkdir(parents=True)
    (op / "bench_exp.h").write_text("kernel")
    camp = Campaign(tmp_path / "campaign", cfg)
    cid = camp.submit(source)
    camp.run_next(FakeSteps(valid_report(cfg)))
    assert camp.candidates()[0]["state"] == "succeeded"

    bundle = tmp_path / "bundle"
    profile = bundle / "shared/hardware/intrinsic-support-matrix/Ascend910B4.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{}")
    profile_hash = hashlib.sha256(profile.read_bytes()).hexdigest()
    skill = _write_research_tools(bundle, profile_hash)
    commit = _commit_research_bundle(bundle)
    research = ResearchConfig(
        str(bundle),
        commit,
        "Ascend910B4",
        profile_hash,
        {"performance": ["skills/ascendc-reasoning/SKILL.md"]},
    )
    report_path = collect(camp, cid, research)
    record = json.loads(report_path.read_text())
    assert record["static_exit_code"] == 1
    assert record["static_summary"]["fail"] == 1
    assert record["official_score"] == camp.candidates()[0]["score"]
    assert _digest(Path(camp.candidates()[0]["snapshot"])) == record["source_sha256"]

    settings = SearchConfig(
        str(source),
        _digest(source),
        "prior",
        simulator_required=False,
        research_evidence=str(report_path),
        research_sha256=hashlib.sha256(report_path.read_bytes()).hexdigest(),
    )
    search = EvolutionSearch(camp, settings, object())
    payload = search.prepare_role_payload("performance", {"parent": cid})
    assert payload["research_reference"]["skills"] == [str(skill)]
    assert payload["research_reference"]["static_summary"]["fail"] == 1
    Path(record["static_report"]).write_text("tampered")
    with pytest.raises(ValueError, match="static report is missing or changed"):
        search.research_context()
