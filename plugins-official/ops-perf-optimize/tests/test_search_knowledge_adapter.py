# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Use existing analysis knowledge references; no search-owned knowledge store."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

SCRIPTS = (
    Path(__file__).resolve().parents[1] / "skills/ops-perf-optimize-workflow/scripts"
)
sys.path.insert(0, str(SCRIPTS))
# ruff: noqa: E402
import search_kb_space
from search import candidates
from search.policy import ref


def write(path, value):
    path.write_text(json.dumps(value))
    return path


def inputs(tmp_path):
    space = write(
        tmp_path / "axes.json",
        {
            "schema_version": 1,
            "axes": [
                {"name": "tile", "values": [64, 128, 256]},
                {"name": "buffer", "values": [1, 2]},
            ],
            "prior": {"gain": [0.01, 0.1]},
        },
    )
    manifest = write(
        tmp_path / "manifest.json", {"configuration": {"target_socs": ["Ascend950"]}}
    )
    decision = {"target_socs": ["Ascend950"], "kb_cards": [], "evidence": []}
    return space, manifest, decision


@pytest.fixture
def query_inputs(tmp_path):
    space, manifest, decision = inputs(tmp_path)
    card = tmp_path / "knowledge/query-card.md"
    card.parent.mkdir()
    card.write_text("full card already read by analysis")
    fact = tmp_path / "board-fact.md"
    fact.write_text("existing board fact")
    decision["kb_cards"] = [
        {
            "path": "ops/tiling/concept",
            "local_path": str(card),
            "card_sha256": "a" * 64,
            "file_sha256": ref(card)["sha256"],
            "purpose": "direction",
        }
    ]
    entry = decision["kb_cards"][0]
    hit = {k: entry[k] for k in ("path", "local_path", "card_sha256")}
    receipt = write(
        tmp_path / "receipt.json",
        {
            "knowledge_root": str(tmp_path),
            "request": {"platforms": ["950"]},
            "result": {"results": [{**hit, "platforms": ["950"]}]},
        },
    )
    index = tmp_path / "artifacts/indexes/knowledge.sqlite3"
    index.parent.mkdir(parents=True)
    with sqlite3.connect(index) as db:
        db.executescript(
            "CREATE TABLE documents(concept_id, relative_path, card_sha256, metadata_json, profile);"
            "CREATE TABLE manifest(relative_path, file_sha256);"
        )
        db.execute(
            "INSERT INTO documents VALUES(?,?,?,?,?)",
            (
                hit["path"],
                "knowledge/query-card.md",
                hit["card_sha256"],
                json.dumps({"platforms": ["950"]}),
                "concepts",
            ),
        )
        db.execute(
            "INSERT INTO manifest VALUES(?,?)",
            ("knowledge/query-card.md", entry.pop("file_sha256")),
        )
    decision["evidence"] = [ref(fact)]
    decision["receipts"] = [ref(receipt)]
    knowledge = write(tmp_path / "knowledge.json", decision)
    return space, manifest, decision, knowledge


def test_adapts_query_fingerprint_and_raw_evidence_hash(tmp_path, query_inputs):
    space, manifest, decision, knowledge = query_inputs
    entry = decision["kb_cards"][0]
    card = Path(entry["local_path"])
    fact = Path(decision["evidence"][0]["path"])
    receipt = Path(decision["receipts"][0]["path"])
    result = search_kb_space.build(space, knowledge, manifest)
    assert result["provenance"]["kb_cards"][0]["file_sha256"] == ref(card)["sha256"]
    assert result["axes"] == json.loads(space.read_text())["axes"]
    assert result["prior"] == {"gain": [0.01, 0.1]}
    assert result["provenance"]["knowledge_status"] == "adopted"
    pinned = result["provenance"]["kb_cards"][0]["snapshot"]
    assert pinned["sha256"] == ref(card)["sha256"]
    assert ref(card) not in result["trigger"]
    assert all(item in result["trigger"] for item in (pinned, ref(fact), ref(receipt)))
    assert search_kb_space.build(space, knowledge, manifest) == result
    assert len(list(Path(pinned["path"]).parent.iterdir())) == 1
    # The references survive candidate generation, rather than disappearing at handoff.
    adapted = write(tmp_path / "adapted.json", result)
    parent = {"commit": "a" * 40, "tree": "b" * 40}
    f = candidates.build(adapted, parent, receipt, "round1", 100, 3, 0.5, 64)
    assert all(pinned in node["trigger"] for node in f["nodes"])
    card.write_text("changed")
    assert candidates.build(adapted, parent, receipt, "round1", 100, 3, 0.5, 64) == f
    Path(pinned["path"]).write_text("tampered")
    with pytest.raises(ValueError, match="stale evidence"):
        candidates.build(adapted, parent, receipt, "round1", 100, 3, 0.5, 64)


def test_wrong_platform_or_changed_card_is_rejected(tmp_path, query_inputs):
    space, manifest, decision, knowledge = query_inputs
    entry = decision["kb_cards"][0]
    card = Path(entry["local_path"])
    fact = Path(decision["evidence"][0]["path"])
    for key, wrong in (
        ("path", "other/card"),
        ("local_path", str(fact)),
        ("card_sha256", "b" * 64),
    ):
        altered = {**decision, "kb_cards": [{**entry, key: wrong}]}
        with pytest.raises(ValueError, match="receipt hit"):
            search_kb_space.build(space, write(knowledge, altered), manifest)
    other = ["a2"]
    with pytest.raises(ValueError, match="receipt hit"):
        search_kb_space.build(
            space,
            write(knowledge, {**decision, "target_socs": other}),
            write(tmp_path / "other.json", {"configuration": {"target_socs": other}}),
        )
    card.write_text("changed")
    with pytest.raises(ValueError, match="stale evidence"):
        search_kb_space.build(space, write(knowledge, decision), manifest)
    entry["file_sha256"] = ref(card)["sha256"]
    with pytest.raises(ValueError, match="stale evidence"):
        search_kb_space.build(space, write(knowledge, decision), manifest)


def test_glossary_is_shared_and_may_appear_alongside_adopted_hits(query_inputs):
    space, manifest, decision, knowledge = query_inputs
    entry = decision["kb_cards"][0]
    card = Path(entry["local_path"])
    receipt = Path(decision["receipts"][0]["path"])
    data = json.loads(receipt.read_text())
    hit = data["result"]["results"][0]
    data["result"]["results"].append(
        {**hit, "path": "common/glossary", "profile": "glossaries", "platforms": None}
    )
    write(receipt, data)
    decision["receipts"] = [ref(receipt)]
    assert search_kb_space.build(space, write(knowledge, decision), manifest)[
        "provenance"
    ]["kb_cards"]
    hit.update(profile="glossaries", platforms=None)
    write(receipt, data)
    decision["receipts"] = [ref(receipt)]
    with sqlite3.connect(card.parents[1] / "artifacts/indexes/knowledge.sqlite3") as db:
        db.execute("UPDATE documents SET profile='glossaries', metadata_json='{}'")
    assert search_kb_space.build(space, write(knowledge, decision), manifest)[
        "provenance"
    ]["kb_cards"]


@pytest.mark.parametrize("unavailable", [False, True])
def test_missing_knowledge_is_nonblocking_and_does_not_invent_axes(
    tmp_path, unavailable
):
    space, manifest, decision = inputs(tmp_path)
    decision["kb_unavailable"] = unavailable
    knowledge = write(tmp_path / "knowledge.json", decision)
    result = search_kb_space.build(space, knowledge, manifest)
    assert result["axes"] == json.loads(space.read_text())["axes"]
    assert result["provenance"]["knowledge_status"] == (
        "kb_unavailable" if unavailable else "gap"
    )
    assert result["provenance"]["knowledge_evidence"] == []


def test_rejects_other_target_and_stale_card_and_missing_receipt(tmp_path):
    space, manifest, decision = inputs(tmp_path)
    knowledge = write(
        tmp_path / "knowledge.json", {**decision, "target_socs": ["Ascend950PR"]}
    )
    with pytest.raises(ValueError, match="targets differ"):
        search_kb_space.build(space, knowledge, manifest)
    card = tmp_path / "card.md"
    card.write_text("old")
    decision["kb_cards"] = [
        {"local_path": str(card), "card_sha256": ref(card)["sha256"]}
    ]
    write(knowledge, decision)
    with pytest.raises(ValueError, match="evidence references"):
        search_kb_space.build(space, knowledge, manifest)


def test_refuted_card_does_not_become_a_trigger(tmp_path):
    space, manifest, decision = inputs(tmp_path)
    decision["kb_cards"] = [{"decision": "refuted", "local_path": "/absent"}]
    knowledge = write(tmp_path / "knowledge.json", decision)
    assert (
        search_kb_space.build(space, knowledge, manifest)["provenance"][
            "knowledge_status"
        ]
        == "gap"
    )


def test_zero_hit_receipt_remains_a_knowledge_gap(tmp_path):
    space, manifest, decision = inputs(tmp_path)
    receipt = write(tmp_path / "zero-hits.json", {"results": []})
    decision["receipts"] = [ref(receipt)]
    knowledge = write(tmp_path / "knowledge.json", decision)
    result = search_kb_space.build(space, knowledge, manifest)
    assert result["provenance"]["knowledge_status"] == "gap"
    assert ref(receipt) in result["trigger"]
