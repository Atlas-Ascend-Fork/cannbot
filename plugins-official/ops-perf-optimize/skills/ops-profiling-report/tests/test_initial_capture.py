# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""First-task capture, launch-level alignment and failure recovery."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import initial_capture as init


def task(name, line, kind="KERNEL_AIVEC"):
    return dict(runtime=name, stream=61, source="timeline.csv", line=line, type=kind)


def record(name, source):
    return dict(
        op_name=name,
        source={"path": str(source)},
        line=2,
        device_id=4,
        pid=42,
        duration_us=3,
    )


def test_reversed_analysis_order_and_repeated_symbol():
    tasks = [
        task("cast1", 2),
        task("Qr", 3, "KERNEL_AICPU"),
        task("cast2", 4),
        task("cast2", 5),
    ]
    records = [
        record("B", "cast2/1/op.csv"),
        record("B", "cast2/0/op.csv"),
        record("A", "cast1/0/op.csv"),
    ]
    rows = init.align(tasks, records, [])
    assert [r["msopprof"] and r["msopprof"]["source"] for r in rows] == [
        "cast1/0/op.csv",
        None,
        "cast2/0/op.csv",
        "cast2/1/op.csv",
    ]


def test_ambiguous_launches_can_be_reviewed_without_losing_evidence(tmp_path):
    tasks = [task("mul", 2), task("mul", 3)]
    rows = init.align(tasks, [record("Mul", "raw/OpBasicInfo.csv")], [])
    assert len(rows) == 3
    review = [
        dict(msprof=tasks[0], msopprof=None, scope="setup", basis="runner setup"),
        dict(
            msprof=tasks[1],
            msopprof=rows[2]["msopprof"],
            scope="target",
            basis="isolated target",
        ),
    ]
    path = tmp_path / "analysis.json"
    init.save(path, {"kernel_alignment": review})
    assert init.apply_review(rows, path) == review
    init.save(path, {"kernel_alignment": review[1:]})
    with pytest.raises(ValueError, match="omitted"):
        init.apply_review(rows, path)


def test_resume_and_expand_without_recollecting_inventory(tmp_path, monkeypatch):
    calls = []
    fail = True
    tasks = [task("a", 2), task("b", 3)]
    for row in tasks:
        row.update(source=str(tmp_path / "timeline.csv"), reference_us="3")
    Path(tasks[0]["source"]).write_text("timeline")

    def launch(argv, cwd, stdout, stderr):
        nonlocal fail
        calls.append(argv[0])
        raw = Path(argv[1])
        raw.mkdir()
        (raw / "detail.csv").write_text("capture")
        if argv[0] == "op" and fail:
            fail = False
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=0)

    parse_failed = False

    def parse(raw):
        nonlocal parse_failed
        if not parse_failed:
            parse_failed = True
            raise ValueError("export unavailable during parse")
        names = ["a", "b"] if raw.parent.name == "msopprof-4" else ["a", "other"]
        records = [record(name, raw / "detail.csv") for name in names]
        for line, row in enumerate(records, 2):
            row["line"] = line
        return {"records": records}

    prof = SimpleNamespace(
        find_tool=lambda: "prof",
        launch_inventory=lambda *args: tasks,
        build_command=lambda tool, runner, raw: [tool, str(raw)],
    )
    op = SimpleNamespace(
        find_tool=lambda: "op",
        build_command=lambda tool, runner, raw, **opts: [tool, str(raw)],
        inspect_collection=parse,
        analysis_blocks=lambda log: [],
    )
    monkeypatch.setattr(init.subprocess, "run", launch)
    from contextlib import nullcontext

    monkeypatch.setattr(init.device_lease, "lease", lambda *args: nullcontext())
    monkeypatch.setattr(init.device_context, "probe", lambda *a: {"physical_device": 4})
    root = tmp_path / "result"
    ctx = dict(
        cwd=str(tmp_path), case_id="case", application_device=0, runner=["/bin/true"]
    )

    def invoke():
        return init.initialize(
            ctx,
            root,
            lambda key: SimpleNamespace(
                tools={"msprof": prof, "msopprof": op}[key["provider"]]
            ),
        )

    with pytest.raises(ValueError, match="msopprof-2 failed"):
        invoke()
    with pytest.raises(ValueError, match="unavailable during parse"):
        invoke()
    assert invoke()["status"] == "ready"
    assert invoke()["status"] == "ready"
    assert calls == ["prof", "op", "op", "op"]
    assert json.loads((root / "profile-report.json").read_text())["launch_count"] == 4
    (root / "msopprof-4/raw/detail.csv").write_text("modified")
    with pytest.raises(ValueError):
        invoke()


def test_import_only_repaired_stage(tmp_path):
    stage = tmp_path / "msopprof-4"
    recovered = stage / "recovered"
    (recovered / "raw").mkdir(parents=True)
    (recovered / "raw/OpBasicInfo.csv").write_text("Op Name,Task Duration(us)\nA,3\n")
    (recovered / "run.log").write_text("saved stdout")
    argv = ["msopprof", "--output=" + str(stage / "raw"), "--warm-up=3", "/app"]
    actual = [
        "msopprof",
        "--output=" + str(recovered / "raw"),
        "--warm-up=3",
        "/equivalent-app",
    ]
    command = dict(
        argv=actual,
        cwd=str(tmp_path),
        returncode=0,
        basis="identical runner as a script",
    )
    init.save(recovered / "command.json", command)
    assert init.capture(stage, argv, tmp_path, ["/app"]) == recovered
    actual[2] = "--warm-up=0"
    init.save(recovered / "command.json", command)
    with pytest.raises(ValueError, match="invalid recovered stage"):
        init.capture(stage, argv, tmp_path, ["/app"])


@pytest.mark.parametrize(
    ("raw", "family"),
    [
        ("KERNEL_AIVEC", "AI_CORE"),
        ("cube", "AI_CORE"),
        ("KERNEL_AICORE", "AI_CORE"),
        ("vector", "AI_CORE"),
        ("KERNEL_MIX_AIC", "AI_CORE"),
        ("mix", "AI_CORE"),
        ("mix-aiv", "AI_CORE"),
        ("KERNEL_SIMT", "AI_CORE"),
        ("AI_VECTOR_CORE", "AI_CORE"),
        ("AICUBE", "AI_CORE"),
        ("KERNEL_AICPU", "AI_CPU"),
        ("AI CPU", "AI_CPU"),
        ("AICPU_D", "AI_CPU"),
        ("HOST_CPU", "unknown"),
        ("KERNEL_UNKNOWN", "unknown"),
        ("FlashAttentionScore_mix_aic", "unknown"),
        ("EVENT WAIT", "unknown"),
        (None, "unknown"),
    ],
)
def test_kernel_type_aliases(raw, family):
    assert init.kernel_family(raw) == family


@pytest.mark.parametrize("targets", [1, 2])
def test_task_inventory_one_scan_then_offline_role_review(
    tmp_path, monkeypatch, targets
):
    from contextlib import nullcontext
    from report_common import operation

    calls = []
    root = tmp_path / "inventory"

    def launch(cmd, cwd, stdout, stderr):
        raw = Path(cmd[1])
        raw.mkdir()
        (raw / "task_time.csv").write_text("recorded")
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    def inventory(raw, device):
        return [
            dict(task(name, i), source=str(raw / "task_time.csv"))
            for i, name in enumerate(["setup", "hot", "hot"], start=2)
        ]

    def backend(q):
        assert q == {"provider": "msprof"}
        return SimpleNamespace(
            tools=SimpleNamespace(
                find_tool=lambda: "prof",
                launch_inventory=inventory,
                build_command=lambda tool, runner, raw: [tool, str(raw)],
            )
        )

    monkeypatch.setattr(init.subprocess, "run", launch)
    monkeypatch.setattr(
        init.device_context, "probe", lambda *args: {"physical_device": 4}
    )
    monkeypatch.setattr(init.device_lease, "lease", lambda *a: nullcontext())
    ctx = dict(
        cwd=str(tmp_path), case_id="rep", application_device=0, runner=["/bin/true"]
    )
    with operation() as timing:
        doc = init.initialize(ctx, root, backend, inventory_only=True)
    assert not doc["reviewed"] and doc["measurement"] is None
    assert timing["capture_count"] == 1 and not doc["performance_eligible"]
    rows = doc["kernel_alignment"]
    for i, row in enumerate(rows):
        row.update(
            scope=("target" if 1 <= i <= targets else "setup"),
            basis="identified in runner",
        )
    review = tmp_path / "roles.json"
    init.save(review, {"kernel_alignment": list(reversed(rows))})
    monkeypatch.setattr(
        init.device_context, "probe", lambda *a: pytest.fail("offline device probe")
    )
    with operation() as costs:
        result = init.initialize(ctx, root, backend, review, inventory_only=True)
    assert result["reviewed"] and result["target_count"] == targets
    assert result["target_layout"] == (
        "one_of_many" if targets == 1 else "multi_kernel"
    )
    assert result["measurement"] == (
        "kernel_timing" if targets == 1 else "invocation_timing"
    )
    assert [r["msprof"]["line"] for r in result["kernel_alignment"]] == [2, 3, 4]
    assert (
        len(calls) == 1 and costs["reused_count"] == 1 and costs["capture_count"] == 0
    )
    assert costs["tool_elapsed_seconds"] == 0
    (root / "msprof/raw/task_time.csv").write_text("changed")
    with pytest.raises(ValueError):
        init.initialize(ctx, root, backend, inventory_only=True)


def test_unique_mix_alias_does_not_swallow_exact_match():
    mixed = task("foo", 2, "KERNEL_MIX_AIV")
    detail = dict(record("foo_mix_aiv", "foo.csv"), op_type="vector")
    assert init.align([mixed], [detail], [])[0]["msopprof"]["name"] == "foo_mix_aiv"
    assert init.align([task("foo", 2)], [detail], [])[0]["msopprof"] is None
    a, b = init.align([mixed, task("foo_mix_aiv", 3)], [detail], [])
    assert a["msopprof"] is None and b["msopprof"]["name"] == "foo_mix_aiv"
