# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from copy import deepcopy
from dataclasses import asdict, replace
import json

import pytest

from campaign_foundation.realization import (
    SCHEMA,
    _validate_explicit_buffers,
    _verify_source_manifest,
    source_hashes,
    validate,
)
from campaign_foundation.staged import StagedOptimization, verify_result
from cost_model.plan import Buffer, CasePlan, Phase, WorkGroup
from test_staged import Agent, report_with_first_time
from test_staged import staged_run_inputs as staged_run_inputs
from test_foundation import FakeSteps, valid_report


def test_explicit_buffer_aliases_require_consistent_integer_indices():
    group = WorkGroup((Buffer("x", "float32", 8),), ())
    case = CasePlan("example", (Phase((group, group)),))
    buf = dict(name="x", space="UB", dtype="float32", elements=8, slots=1)
    first = dict(buf, phase_index=0, group_index=0)
    second = dict(buf, phase=0, group_index=1, group=1)
    _validate_explicit_buffers(case, [first, second])
    assert "phase" not in first
    for bad in (
        dict(buf, phase=0), dict(buf, group=0), dict(first, phase=1),
        dict(first, group=True), dict(first, phase_index=False), dict(first, group=2),
    ):
        with pytest.raises(ValueError, match="index"):
            _validate_explicit_buffers(case, [bad, second])
    with pytest.raises(ValueError, match="inventory"):
        _validate_explicit_buffers(case, [first, second, dict(first, phase=0)])


def test_partial_manifest_requires_verified_unchanged_files(tmp_path):
    kernel, header = tmp_path / "kernel.asc", tmp_path / "constants.h"
    kernel.write_text("before")
    header.write_text("unchanged")
    pinned = source_hashes(tmp_path, None)
    kernel.write_text("after")
    actual = source_hashes(tmp_path, None)
    doc = {"files_sha256": {kernel.name: actual[kernel.name]}}
    assert _verify_source_manifest(tmp_path, None, doc, pinned)[2] == actual
    assert pinned[kernel.name] != actual[kernel.name]
    with pytest.raises(ValueError, match="source hashes differ"):
        _verify_source_manifest(tmp_path, None, doc)
    header.write_text("undeclared change")
    with pytest.raises(ValueError, match="constants.h"):
        _verify_source_manifest(tmp_path, None, doc, pinned)
    header.write_text("unchanged")
    (tmp_path / "extra.cpp").write_text("new")
    with pytest.raises(ValueError, match="source hashes differ"):
        _verify_source_manifest(tmp_path, None, doc, pinned)


def _bound_realization_document(host, source, contract, kernel, plan, estimates):
    paths = {"tiling": str(host.relative_to(source))}
    tokens = {
        "graph": "Exp(output, input, count);",
        "allocation": "pipe.InitBuffer(arena, bytes);",
        "synchronization": "PipeBarrier<PIPE_V>();",
        "tiling": "tiling->ubFactor = 64;",
    }
    document = dict(
        schema=SCHEMA,
        selected_contract_sha256="a" * 64,
        plan=contract["plan"],
        files_sha256=source_hashes(source, "Exp"),
        cases=[
            dict(
                name=c.name,
                buffers=[
                    dict(name="arena", dtype="uint8", elements=e.peak_ub_bytes, slots=1)
                ],
                source_checks=[
                    dict(
                        kind=kind,
                        path=paths.get(kind, str(kernel.relative_to(source))),
                        contains=token,
                    )
                    for kind, token in tokens.items()
                ],
            )
            for c, e in zip(plan.cases, estimates)
        ],
    )
    return document


def realization_fixture(run_inputs):
    optimization = StagedOptimization(*run_inputs)
    source = run_inputs[-1]
    kernel = source / "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    host = source / "csrc/ops/exp/op_host/exp.cpp"
    kernel.write_text(
        "Exp(output, input, count);\npipe.InitBuffer(arena, bytes);\nPipeBarrier<PIPE_V>();\n"
    )
    host.write_text("tiling->ubFactor = 64;\n")
    plan = optimization.reference
    contract = json.loads(
        json.dumps(
            {
                "plan": {
                    "schema": "device-execution-plan-v1",
                    "case_ids": list(optimization.identity.case_ids),
                    "variants": [asdict(plan)],
                }
            }
        )
    )
    estimates = optimization.model.evaluate_plans((plan,)).variants[0].cases
    document = _bound_realization_document(
        host, source, contract, kernel, plan, estimates
    )
    return optimization, contract, document


def check(run_inputs, optimization, contract, document):
    (run_inputs[-1] / "implementation.json").write_text(json.dumps(document))
    return validate(
        run_inputs[-1],
        "Exp",
        contract,
        "a" * 64,
        optimization.model,
        optimization.identity,
    )


def test_realized_plan_and_reserved_buffers_are_checked(run_inputs):
    optimization, contract, document = realization_fixture(run_inputs)
    assert check(run_inputs, optimization, contract, document)["cases"]
    changed = deepcopy(document)
    changed["cases"][0]["buffers"][0]["elements"] += 128
    with pytest.raises(ValueError, match="reserved UB"):
        check(run_inputs, optimization, contract, changed)
    changed = deepcopy(document)
    changed["plan"]["variants"][0]["cases"][0]["slots"] = 2
    with pytest.raises(ValueError, match="realized plan differs"):
        check(run_inputs, optimization, contract, changed)


def test_stale_source_hashes_and_comment_only_evidence_fail(run_inputs):
    optimization, contract, document = realization_fixture(run_inputs)
    kernel = run_inputs[-1] / "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    kernel.write_text(
        "// Exp(output, input, count);\npipe.InitBuffer(arena, bytes);\nPipeBarrier<PIPE_V>();"
    )
    with pytest.raises(ValueError, match="source hashes differ"):
        check(run_inputs, optimization, contract, document)
    document["files_sha256"] = source_hashes(run_inputs[-1], "Exp")
    with pytest.raises(ValueError, match="executable source evidence"):
        check(run_inputs, optimization, contract, document)


def test_shared_helper_hash_is_verified_without_rejecting_extra_coverage(run_inputs):
    from cost_model.profile import file_digest

    optimization, contract, document = realization_fixture(run_inputs)
    helper = run_inputs[-1] / "csrc/ops/_common/aclnn_common.h"
    helper.parent.mkdir()
    helper.write_text("int shared_dispatch = 1;\n")
    document["files_sha256"][helper.relative_to(run_inputs[-1]).as_posix()] = (
        file_digest(helper)
    )
    assert check(run_inputs, optimization, contract, document)["cases"]
    helper.write_text("int shared_dispatch = 2;\n")
    with pytest.raises(ValueError, match="source hashes differ"):
        check(run_inputs, optimization, contract, document)


@pytest.mark.parametrize(
    "repair_limit, token_cap, expected_repairs", [(0, 100, 0), (1, 100, 1), (1, 19, 0)]
)
def test_missing_realization_is_rejected_before_candidate_submission(
    run_inputs, repair_limit, token_cap, expected_repairs
):
    campaign, campaign_file, settings, *rest = run_inputs

    class InvalidAgent(Agent):
        def role(self, name, workspace, extra):
            if extra.startswith("Repair the implementation"):
                return super().role("contract", workspace, "")
            return super().role(name, workspace, extra)

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(
            settings,
            max_cycles=1,
            max_codex_tokens=token_cap,
            require_realization=True,
            max_implementation_repairs=repair_limit,
        ),
        *rest,
        adapter=InvalidAgent(),
        steps_factory=lambda _: FakeSteps(valid_report(campaign.config)),
    )
    result = optimization.run()
    assert len(campaign.candidates()) == 1
    assert (
        len(optimization.state["cycles"][0].get("implementation_repairs", []))
        == expected_repairs
    )
    assert result["codex_tokens"] == 15 + expected_repairs * 3
    assert result["stop_reason"] == (
        "token_budget" if token_cap == 19 else "convergence"
    )
    assert result["official_score"] == 75
    assert (
        "implementation.json" in optimization.state["cycles"][0]["implementation_error"]
    )


def _write_implementation(workspace, extra, contract, malformed_first):
    handoff = json.loads(extra.split("Implementation handoff:\n", 1)[1])
    kernel_rel = "csrc/ops/exp/op_kernel/exp_kernel.cpp"
    host_rel = "csrc/ops/exp/op_host/exp.cpp"
    (workspace / kernel_rel).write_text(
        "Exp(output, input, count);\npipe.InitBuffer(arena, bytes);\nPipeBarrier<PIPE_V>();\n"
    )
    (workspace / host_rel).write_text("tiling->ubFactor = selectedTile;\n")
    tokens = {
        "graph": "Exp(output, input, count);",
        "allocation": "pipe.InitBuffer(arena, bytes);",
        "synchronization": "PipeBarrier<PIPE_V>();",
        "tiling": "tiling->ubFactor = selectedTile;",
    }
    document = dict(
        schema=SCHEMA,
        selected_contract_sha256=handoff["selected_contract_sha256"],
        plan=contract["plan"],
        files_sha256=source_hashes(workspace, "Exp"),
        cases=[
            dict(
                name=c["name"],
                buffers=[
                    dict(
                        name="arena",
                        dtype="uint8",
                        elements=c["peak_ub_bytes"],
                        slots=1,
                    )
                ],
                source_checks=[
                    dict(
                        kind=kind,
                        path=host_rel if kind == "tiling" else kernel_rel,
                        contains=token,
                    )
                    for kind, token in tokens.items()
                ],
            )
            for c in contract["selection"]["predictions"]
        ],
    )
    if malformed_first:
        # Send only the two edited files. Other hashes come from the reference.
        document["files_sha256"] = {
            path: document["files_sha256"][path] for path in (host_rel, kernel_rel)
        }
        for row in document["cases"]:
            row["source_checks"][0]["contains"] += "\nPipeBarrier<PIPE_V>();"
    (workspace / "implementation.json").write_text(json.dumps(document))


@pytest.mark.parametrize(
    "malformed_first, interrupt_repair", [(False, False), (True, False), (True, True)]
)
def test_valid_source_bound_realization_is_published_and_verified(
    run_inputs, malformed_first, interrupt_repair, monkeypatch
):
    class RealizingAgent(Agent):
        def role(self, name, workspace, extra):
            if extra.startswith("Repair the implementation"):
                source = workspace
                path = source / "implementation.json"
                document = json.loads(path.read_text())
                for row in document["cases"]:
                    row["source_checks"] = [
                        {**check, "contains": line.strip()}
                        for check in row["source_checks"]
                        for line in check["contains"].splitlines()
                    ]
                path.write_text(json.dumps(document))
                return super().role("contract", workspace, "")
            log = super().role(name, workspace, extra)
            if name == "implement":
                _write_implementation(workspace, extra, self.contract, malformed_first)
            return log

    campaign, campaign_file, settings, *rest = run_inputs

    if malformed_first:
        reference = json.loads(run_inputs.reference.read_text())
        reference["source"] = {"files_sha256": source_hashes(run_inputs.baseline, "Exp")}
        run_inputs.reference.write_text(json.dumps(reference))

    def factory(candidate_id):
        row = next(r for r in campaign.candidates() if r["id"] == candidate_id)
        return FakeSteps(
            report_with_first_time(campaign.config, 100 if row["seq"] == 1 else 75)
        )

    optimization = StagedOptimization(
        campaign,
        campaign_file,
        replace(settings, max_cycles=1, require_realization=True),
        *rest,
        adapter=RealizingAgent(),
        steps_factory=factory,
    )
    if interrupt_repair:
        import campaign_foundation.staged as staged

        real_validate = staged.validate_realization
        calls = 0

        def interrupted(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt
            return real_validate(*args, **kwargs)

        monkeypatch.setattr(staged, "validate_realization", interrupted)
        with pytest.raises(KeyboardInterrupt):
            optimization.run()
    result = optimization.run()
    assert len(
        [role for role in optimization.state["roles"] if "repair-" in role["workspace"]]
    ) == int(malformed_first)
    assert len(
        optimization.state["cycles"][0].get("implementation_repairs", [])
    ) == int(malformed_first)
    assert result["realization"]["sha256"]
    assert result["realization"]["source_files"] == source_hashes(result["source"], "Exp")
    assert result["realization"]["path"].startswith(result["source"])
    assert verify_result(campaign, optimization.result_path) == result
