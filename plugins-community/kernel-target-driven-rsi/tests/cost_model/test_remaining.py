# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

import json
from dataclasses import asdict, replace

import pytest

import cost_model
from cost_model import Step, WorkGroup, trace_audit
from cost_model.evaluate import schedule_runs
from cost_model.graph import specialize
from cost_model.initialize import can_simulate
from cost_model.lowering import Action, InvalidPlan, Tile, lower
from cost_model.profile import Cost
from cost_model.selection import candidate_id
from cost_model.transfer import calibrate, export_profile
from examples.fake_exp import FAKE_DEVICE


def test_conditioned_signatures_preserve_legacy_documents_and_require_exact_calibration():
    key = cost_model.Primitive.tile("GM->UB", "float32", "float32", 128, 32)
    hot = replace(key, cache_regime="hot")
    assert "cache_regime" not in key.document()
    profile = cost_model.Profile(
        FAKE_DEVICE,
        [cost_model.Record(key, 9, "base"), cost_model.Record(hot, 5, "measured")],
    )
    assert profile.lookup(hot).ns == 5
    assert profile.lookup(replace(key, cache_regime="streaming")).ns is None
    assert not can_simulate(hot)
    k = cost_model.Primitive(
        "VGATHER",
        "uint32",
        "uint32",
        "UB->UB/offset-table/1024x256",
        32,
        1024,
        ub_stride_bytes=32,
    )
    assert cost_model.Primitive(**k.document()) == k and not can_simulate(k)
    assert (
        cost_model.Profile(FAKE_DEVICE, [cost_model.Record(k, 20, "hw")])
        .lookup(replace(k, ub_stride_bytes=4))
        .ns
        is None
    )
    with pytest.raises(ValueError):
        replace(key, ub_stride_bytes=32)
    with pytest.raises(ValueError):
        replace(k, ub_offset_bytes=4096)


def test_scalar_full_fence_waits_for_inflight_work_across_slots():
    vector = cost_model.Primitive.tile("Abs", "float32", "float32", 32, 32)
    fence = cost_model.Primitive("ScalarControl", path="barrier_all", elements=1)
    scalar = cost_model.Primitive("ScalarControl", path="loop/counter", elements=32)
    tile = Tile(
        (
            Action(vector, "Vector", ()),
            Action(scalar, "Scalar", ()),
            Action(fence, "Scalar", ()),
        ),
        0,
    )
    costs = {
        vector: Cost(100, "exact", issue_interval_ns=1),
        scalar: Cost(15, "exact"),
        fence: Cost(3, "exact"),
    }
    assert schedule_runs([(tile, 10)], 2, costs).time_ns == 1030
    first = Tile((Action(vector, "Vector", ()),), 0)
    second = Tile((Action(fence, "Scalar", ()), Action(scalar, "Scalar", ())), 0)
    assert schedule_runs([(first, 1), (second, 1)], 2, costs).time_ns == 118


def test_individual_storage_decisions_affect_lowering_and_search():
    t = cost_model.TensorType((128,), "float32")
    graph = cost_model.MathGraph(
        {"x": t},
        (
            cost_model.Node("a", "Abs", ("x",), t),
            cost_model.Node("b", "Muls", ("a",), t, attrs={"scalar": 2}),
            cost_model.Node("y", "Add", ("a", "b"), t),
        ),
        ("y",),
    )
    case = specialize(graph, cost_model.Case("one"))

    def tile(storage):
        return lower(graph, case, FAKE_DEVICE, 128, False, storage=storage)

    def count(tile, op):
        return sum(a.key.op == op for a in tile.actions)

    keep = tile({})
    assert count(tile({"a": "spill"}), "GM->UB") == count(keep, "GM->UB") + 2
    assert count(tile({"a": "recompute"}), "Abs") == 2
    assert count(tile({"a": "recompute"}), "UB->GM") == 1
    assert tile({"a": "reuse:x", "y": "reuse:b"}).ub_bytes < keep.ub_bytes
    with pytest.raises(InvalidPlan, match="last use"):
        tile({"b": "reuse:a"})
    choices = (
        cost_model.CostModel(
            cost_model.Profile(FAKE_DEVICE, []), (128,), core_limits=(1,)
        )
        .evaluate(graph, [cost_model.Case("one")])
        .variants
    )
    assert {v.storage.get("a") for v in choices} >= {"spill", "recompute", "reuse:x"}
    assert len({candidate_id(v) for v in choices}) == len(choices)


def _transfer_profile_fixture(tmp_path):
    from cost_model.profile import CSV_SCHEMA, SCHEMA, digest, write_manifest

    records = [
        cost_model.Record(
            cost_model.Primitive.tile("Abs", "float32", "float32", size, 32),
            size,
            "sim",
            modeled_soc="source",
        )
        for size in (32, 64, 128, 256, 512)
    ]
    records.append(
        cost_model.Record(
            cost_model.Primitive.tile("Add", "float32", "float32", 128, 32),
            42,
            "target hw",
        )
    )
    identity = dict(
        schema=SCHEMA,
        csv_schema=CSV_SCHEMA,
        device=asdict(FAKE_DEVICE),
        grid=[r.key.document() for r in records],
        overheads=[],
    )
    root = tmp_path / digest(identity)
    root.mkdir()
    path = root / "profile.json"
    write_manifest(path, identity, records, modeled_soc="source")
    base = cost_model.Profile.load(path)
    return base, path, records


def test_transfer_holdout_and_profile_roundtrip(tmp_path):
    base, path, records = _transfer_profile_fixture(tmp_path)
    obs = dict(
        source_soc="source",
        soc=FAKE_DEVICE.soc,
        profile_fingerprint=base.fingerprint,
        unit="ns",
        records=[
            dict(key=r.key.document(), ns=2 * r.ns, source="device")
            for r in records[:4]
        ],
    )
    changed, info = calibrate(base, obs)
    assert info["adjusted_records"] == 4 and changed[-2:] == records[-2:]
    noisy = {**obs, "records": [*obs["records"][:-1], {**obs["records"][-1], "ns": 1}]}
    assert calibrate(base, noisy)[1]["adjusted_records"] == 0
    assert not calibrate(base, {**obs, "records": obs["records"][:3]})[1]["classes"][
        "Vector"
    ]["accepted"]
    data = tmp_path / "target.json"
    data.write_text(json.dumps(obs))
    actual = cost_model.Profile.load(
        export_profile(path, data, tmp_path / "new")["profile"]
    )
    assert (
        actual.lookup(records[1].key).ns == 128 and base.lookup(records[1].key).ns == 64
    )


def test_trace_audit_distinguishes_tail_extent_barrier_and_incomplete_capture(
    monkeypatch,
):
    load = cost_model.Primitive.tile("GM->UB", "float32", "float32", 32, 32)
    barrier = cost_model.Primitive("ScalarControl", path="barrier_all", elements=1)
    g = WorkGroup(
        (),
        (Step("read", load), Step("wait", barrier)),
        tail_steps=(Step("tail", replace(load, elements=16)),),
    )
    words = [
        ("MTE2", "MOV_OUT_TO_UB", "XM:X3=0x40010"),
        ("ALL", "BAR", "PIPE:ALL"),
        ("MTE2", "MOV_OUT_TO_UB", "XM:X3=0x20010"),
        ("FC", "END", ""),
    ]
    code = b"".join((i + 1).to_bytes(4, "little") for i in range(len(words)))
    monkeypatch.setattr(trace_audit, "device_text", lambda binary, symbol: (code, 0))
    text = "\n".join(
        f"[info] [0000{i}] (PC: {i * 4:#x}) {p} : (Binary: {i + 1:#x}) {op} {args}"
        for i, (p, op, args) in enumerate(words)
    )
    assert trace_audit.audit(g, text, b"", "core", 0)["status"] == "matched"
    assert (
        trace_audit.audit(replace(g, tail_steps=g.steps[:1]), text, b"", "core", 0)[
            "status"
        ]
        == "mismatch"
    )
    assert (
        trace_audit.audit(replace(g, steps=g.steps[::-1]), text, b"", "core", 0)[
            "status"
        ]
        == "mismatch"
    )
    with pytest.raises(ValueError, match="completion"):
        trace_audit.audit(g, text.splitlines()[0], b"", "core", 0)
    with pytest.raises(ValueError, match="machine word"):
        trace_audit.audit(g, text.replace("Binary: 0x1", "Binary: 0x7"), b"", "core", 0)
