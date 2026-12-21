#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Attach adopted knowledge evidence to an analysis-authored candidate space.

Discovery, retrieval, scope review and governance remain with ops-perf-analysis
and knowledge-query. This adapter only translates
kb_cards references and retains their receipts; it neither searches a second
store nor infers axes or gains from prose.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from tempfile import NamedTemporaryFile
from contextlib import closing
from pathlib import Path

from sdk_products import sdk_product_names
from search.candidates import load_space
from search.policy import load, ref, require, verify_ref


# Query registry IDs use product families; A2 and A3 share an architecture.
QUERY_FAMILIES = {
    "ascend910b": "a2",
    "ascend910_93": "a3",
    "ascend910": "910",
    "ascend310p": "310p",
    "ascend310b": "310b",
    "ascend950": "950",
    "ascend950pr": "950",
    "ascend950dt": "950",
    "kirinx90": "kirin_x90",
    "kirin9030": "kirin_9030",
}


def query_platforms(configuration, manifest_path):
    targets = configuration["target_socs"]
    frozen = configuration.get("target_short_socs", {})
    products = {}
    if not all(target in frozen for target in targets):
        products, _ = sdk_product_names(
            Path(manifest_path).parent / "baseline/preflight-report.json"
        )
    platforms = set()
    for target in targets:
        name = target.casefold()
        if target in frozen:
            name = frozen[target].casefold()
        elif name in products:
            _, name = products[name]
        elif name == "ascend910b":
            name = ""  # Ambiguous without the task SDK's full SKU identity.
        platforms.add(QUERY_FAMILIES.get(name, name))
    return platforms


def receipt_hits(receipts, platforms):
    hits = {}
    for item in receipts:
        receipt = load(item["path"])
        result = receipt.get("result")
        if not isinstance(result, dict):
            continue
        requested = set(receipt.get("request", {}).get("platforms", []))
        for hit in result.get("results", []):
            shared = hit.get("profile") == "glossaries" or "agnostic" in (
                hit.get("platforms") or []
            )
            if not shared and (not requested or not requested <= platforms):
                continue
            key = (hit["path"], hit["local_path"], hit["card_sha256"])
            hits[key] = Path(receipt["knowledge_root"])
    return hits


def adopted_card(card, hits, platforms, dependencies, archive):
    key = (card.get("path"), card.get("local_path"), card.get("card_sha256"))
    require(
        key in hits,
        "adopted card must match a query receipt hit for the frozen target platform",
    )
    concept, local_path, fingerprint = key
    root = hits[key]
    relative = Path(local_path).relative_to(root)
    index = root / "artifacts/indexes/knowledge.sqlite3"
    # Query's documents and manifest bind the normalized and byte hashes to one file.
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT file_sha256, metadata_json, profile FROM documents JOIN manifest USING (relative_path) "
            "WHERE concept_id=? AND relative_path=? AND card_sha256=?",
            (concept, relative.as_posix(), fingerprint),
        ).fetchone()
    require(row is not None, "query receipt no longer matches the indexed card")
    digest, metadata, profile = row
    applicable = set(json.loads(metadata).get("platforms") or [])
    require(
        profile == "glossaries" or "agnostic" in applicable or platforms <= applicable,
        "card does not cover frozen target platforms",
    )
    require(
        card.get("file_sha256", digest) == digest,
        "stale evidence: card byte hash differs from index",
    )
    original = {"path": local_path, "sha256": digest}
    verify_ref(original, [])
    archive.mkdir(parents=True, exist_ok=True)
    target = archive / f"{digest}.md"
    # Publish only verified bytes, even when two rounds adopt the same revision.
    with NamedTemporaryFile(dir=archive) as tmp:
        tmp.write(Path(local_path).read_bytes())
        tmp.flush()
        verify_ref({"path": tmp.name, "sha256": digest}, [])
        try:
            target.hardlink_to(tmp.name)
        except FileExistsError:
            pass
    pinned = {"path": str(target), "sha256": digest}
    require(not target.is_symlink(), "invalid knowledge archive link")
    verify_ref(pinned, dependencies)
    if original in dependencies:
        dependencies.remove(original)
    return {**card, "file_sha256": digest, "snapshot": pinned}


def knowledge_evidence(knowledge, configuration, manifest_path):
    dependencies = []
    for item in knowledge.get("evidence", []):
        verify_ref(item, dependencies)
    cards = []
    for card in knowledge.get("kb_cards", []):
        require(isinstance(card, dict), "kb_cards entries must be objects")
        if card.get("decision", "adopted") == "adopted":
            cards.append(card)
    adopted = bool(cards or dependencies)
    receipts = knowledge.get("receipts", [])
    for receipt in receipts:
        verify_ref(receipt, dependencies)
    if cards:
        require(receipts, "adopted cards need query receipt evidence references")
        platforms = query_platforms(configuration, manifest_path)
        hits = receipt_hits(receipts, platforms)
        archive = Path(manifest_path).resolve().parent / "knowledge-evidence"
        cards = [
            adopted_card(card, hits, platforms, dependencies, archive) for card in cards
        ]
    return cards, dependencies, adopted


def build(space_path, knowledge_path, manifest_path):
    space, *_ = load_space(space_path)
    knowledge = load(knowledge_path)
    manifest = load(manifest_path)
    targets = manifest["configuration"]["target_socs"]
    require(
        knowledge.get("target_socs") == targets,
        "knowledge decision targets differ from frozen manifest",
    )
    cards, dependencies, adopted = knowledge_evidence(
        knowledge, manifest["configuration"], manifest_path
    )
    result = dict(space)
    triggers = list(space.get("trigger", []))
    for item in triggers:
        verify_ref(item, [])
    for item in [
        ref(space_path),
        ref(knowledge_path),
        ref(manifest_path),
        *dependencies,
    ]:
        if item not in triggers:
            triggers.append(item)
    result["trigger"] = triggers
    result["provenance"] = {
        **space.get("provenance", {}),
        "target_socs": targets,
        "knowledge_status": "adopted"
        if adopted
        else ("kb_unavailable" if knowledge.get("kb_unavailable") else "gap"),
        "kb_cards": cards,
        "knowledge_evidence": dependencies,
        "knowledge_decision": ref(knowledge_path),
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--space",
        type=Path,
        required=True,
        help="candidate axes/bindings already chosen by analysis",
    )
    parser.add_argument(
        "--knowledge",
        type=Path,
        required=True,
        help="analysis decision: target_socs, kb_cards, evidence, receipts",
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        inputs = (args.space, args.knowledge, args.manifest)
        require(
            args.out.resolve() not in {p.resolve() for p in inputs},
            "adapter output must not overwrite its inputs",
        )
        result = build(*inputs)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
        print(
            json.dumps(
                {
                    "status": "adapted",
                    "out": str(args.out.resolve()),
                    "knowledge_status": result["provenance"]["knowledge_status"],
                }
            )
        )
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
