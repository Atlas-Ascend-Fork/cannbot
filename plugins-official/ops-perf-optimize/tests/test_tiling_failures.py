# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: CANN-2.0
"""Unchanged host rejections do not have a kernel duration."""

import csv
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "skills/ops-perf-optimize-workflow/scripts"
    ),
)
import validate_postprocess_performance as gate
from validate_execution_identity import file_identity
from validate_postprocess_performance import checked_gate_dependencies


def table(path, *rows):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    return path


def example(tmp_path, *, change=None):
    empty = dict(
        testcase_name="empty",
        op_name="example",
        input_shapes="((4,),)",
        input_dtypes="('int32',)",
        output_shapes="((4, 0),)",
        output_dtypes="('float16',)",
        input_data_ranges="((0, 3),)",
        attributes="{'axis': 1}",
    )
    real = dict(empty, testcase_name="real", output_shapes="((4, 3),)")
    perf = table(tmp_path / "perf.csv", real)
    func = table(tmp_path / "func.csv", real, empty)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "configuration": {
                    "target_socs": ["Test"],
                    "performance_standard": {"mode": "strict"},
                    "experience_policy": {"id": "disabled", "version": 1},
                },
                "collections": {
                    "functional_full": gate.identity(func),
                    "performance_full": gate.identity(perf),
                },
            }
        )
    )
    durs = (
        table(tmp_path / "a.csv", dict(case_id="row-2", total_us=5)),
        table(tmp_path / "b.csv", dict(case_id="row-2", total_us=4)),
    )
    reports = []
    for i in range(2):
        result = dict(
            empty,
            bin_tiling_time_us="OPTILING_FAILURE",
            bin_block_dim="INVALID_TILING",
            bin_perf_us="INVALID_TILING",
            bin_precision="INVALID_TILING",
            precision_status="FAIL",
            memory_oob_status="PASS",
            soc="Test",
        )
        pid = 12 + i
        text = (
            f"[{pid} empty OnBinCompilation] start\n"
            f"[OPS_BASE][Infer][{pid}] Output shape [4, 0]. Reason: expected positive dimension.\n"
            f"[{pid} empty OnBinOpTiling] [dynamic.py:251]: OPTILING_FAILURE\n"
        )
        row = dict(
            case_id="row-3",
            status="known_baseline_failure" if i else "FAIL",
            failure_kind="OPTILING_FAILURE",
        )
        if i and change:
            text = change(result, row, text)
        log = tmp_path / f"st-{i}.log"
        log.write_text(text)
        raw = table(tmp_path / f"st-{i}.csv", result)
        row["raw_evidence"] = [file_identity(raw), file_identity(log)]
        path = tmp_path / f"side-{i}.json"
        path.write_text(json.dumps({"results": [row]}))
        reports.append(path)
    return manifest, {"functional": durs, "performance": durs}, reports


def test_regression_gate_keeps_untimed_failure_and_rechecks_raw_dependencies(tmp_path):
    m, pairs, reports = example(tmp_path)
    result = gate.validate(m, "Test", pairs, functional_baseline_failures=reports)
    assert result["decision"] == "pass"
    func = result["collections"]["functional"]
    assert func["summary"]["total_case_count"] == 1
    assert func["baseline_failures"]["candidate"]["known_baseline_failures"] == [
        "row-3"
    ]
    assert str(tmp_path / "st-1.log") in checked_gate_dependencies(result, m)
    (tmp_path / "st-1.log").write_text("changed")
    with pytest.raises(ValueError, match="raw evidence changed"):
        checked_gate_dependencies(result, m)


@pytest.mark.parametrize(
    "change",
    [
        lambda r, item, text: text.replace(
            "expected positive dimension", "missing parameter"
        ),
        lambda r, item, text: text.replace(
            "[OPS_BASE]",
            "[OPS_BASE][Infer][13] Failure. Reason: unrelated.\n[OPS_BASE]",
        ),
        lambda r, item, text: text.replace("13", "12"),  # duplicate log
        lambda r, item, text: text.replace(
            "[Infer][13]", "[Infer][15]"
        ),  # unrelated worker
        lambda r, item, text: text.replace(
            "empty OnBinOpTiling", "another OnBinOpTiling"
        ),
        lambda r, item, text: "",
        lambda r, item, text: r.update(bin_perf_us="1.1") or text,
        lambda r, item, text: r.update(memory_oob_status="FAIL") or text,
        lambda r, item, text: r.update(soc="Other") or text,
        lambda r, item, text: r.update(attributes="{'axis': 0}") or text,
        lambda r, item, text: item.update(status="FAIL") or text,
        lambda r, item, text: item.update(failure_kind="VEC_ERROR") or text,
        lambda r, item, text: item.update(case_id="row-2") or text,
    ],
)
def test_renewing_hashes_cannot_hide_a_changed_failure(tmp_path, change):
    m, pairs, reports = example(tmp_path, change=change)
    with pytest.raises(ValueError):
        gate.validate(m, "Test", pairs, functional_baseline_failures=reports)


def test_unreported_failure_still_requires_full_coverage(tmp_path):
    m, pairs, _ = example(tmp_path)
    with pytest.raises(ValueError, match="coverage mismatch"):
        gate.validate(m, "Test", pairs)


def test_interleaved_workers_keep_their_own_error(tmp_path):
    def interleave(result, row, text):
        return text.replace(
            "[13 empty OnBinOpTiling]",
            "[14 other OnBinCompilation] start\n"
            "[OPS_BASE][Infer][14] Failure. Reason: unrelated.\n"
            "[13 empty OnBinOpTiling]",
        )

    m, pairs, reports = example(tmp_path, change=interleave)
    assert (
        gate.validate(m, "Test", pairs, functional_baseline_failures=reports)[
            "decision"
        ]
        == "pass"
    )


def test_duplicate_id_across_inventory_kinds(tmp_path):
    row = dict(case_id="shared", execution_kind="device", host_assertion="")
    host = dict(row, execution_kind="host_only", host_assertion="host_test")
    path = table(tmp_path / "mixed.csv", row, host)
    with pytest.raises(ValueError, match="duplicate case IDs"):
        gate.functional_case_kinds(gate.identity(path))


@pytest.mark.parametrize(
    "before, after, passed",
    [
        (1, 1.05, True),
        (1, 1.05001, False),
        (1000, 1050, True),
        (1000, 1050.001, False),
    ],
)
def test_explicit_limit_is_inclusive_and_does_not_adjust_samples(before, after, passed):
    summary = {
        "cases": [dict(case_id="a", baseline_total_us=before, candidate_total_us=after)]
    }
    from summarize_performance_effects import evaluate, effective_standard

    standard = effective_standard(
        {
            "performance_standard": {
                "mode": "tolerant",
                "tolerance": "custom",
                "max_regression_percent": 5,
            }
        }
    )
    assert (evaluate(summary, standard)["decision"] == "pass") == passed
    assert (
        evaluate(summary, effective_standard({}))["decision"] == "confirmation_required"
    )
    assert summary["cases"][0]["candidate_total_us"] == after


def test_gate_replays_decision_from_matching_state(tmp_path):
    m, pairs, reports = example(tmp_path)
    state = tmp_path / "workflow-state.json"
    decision = dict(
        manifest=gate.identity(m),
        operator={
            "performance_overrides": {
                "mode": "tolerant",
                "tolerance": "custom",
                "max_regression_percent": 5.0,
            }
        },
    )
    state.write_text(json.dumps(decision))
    result = gate.validate(m, "Test", pairs, functional_baseline_failures=reports)
    assert (
        result["collections"]["performance"]["summary"]["standard"][
            "max_regression_percent"
        ]
        == 5
    )
    checked_gate_dependencies(result, m)
    decision["operator"]["performance_overrides"]["max_regression_percent"] = 7
    state.write_text(json.dumps(decision))
    with pytest.raises(ValueError, match="stale"):
        checked_gate_dependencies(result, m)


def test_frozen_ttk_name_survives_filtered_inventory_and_duplicate_rejected(tmp_path):
    from prepare_case_sets import collection, case_ids_from_collection
    from search.policy import case_ids

    rows = [{"testcase_name": "host"}, {"testcase_name": "launched"}]
    full = collection(table(tmp_path / "full.csv", *rows), rows)
    perf = collection(table(tmp_path / "real.csv", rows[1]), rows[1:])
    assert case_ids_from_collection(full) == {"host", "launched"}
    assert case_ids_from_collection(perf) == {"launched"}
    assert case_ids_from_collection(gate.identity(Path(full["path"]))) == {
        "row-2",
        "row-3",
    }
    assert case_ids(perf["path"]) == ["launched"]
    with pytest.raises(ValueError, match="duplicate case IDs"):
        collection(Path(full["path"]), [rows[0], rows[0]])


def test_identical_timing_pair_is_compared_once(tmp_path, monkeypatch):
    from unittest.mock import Mock

    manifest, pairs, reports = example(tmp_path)
    summarize = Mock(wraps=gate.summarize)
    monkeypatch.setattr(gate, "summarize", summarize)
    result = gate.validate(
        manifest, "Test", pairs, functional_baseline_failures=reports
    )
    assert summarize.call_count == 1
    assert set(result["collections"]) == {"functional", "performance"}
