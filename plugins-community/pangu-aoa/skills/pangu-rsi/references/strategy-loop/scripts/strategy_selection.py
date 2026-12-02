# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Record a search of the public strategy cards and validate the selection."""

import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

GROUPS = {"data-movement", "pipeline", "addressing", "arithmetic"}
CARD_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]*\Z")


def text_field(obj, key):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"strategy selection needs {key}")
    return value.strip()


def search_library(library, *queries):
    script = r"""
import { catalog, searchKnowledge } from './scripts/knowledge.mjs';

const root = process.cwd();
const queries = process.argv.slice(1);
const [docs, ...hits] = await Promise.all([
    catalog(root),
    ...queries.map(query =>
        searchKnowledge(root, query, {limit: 3, filters: {kind: 'strategy-card'}})),
]);
const cards = Object.fromEntries(docs.filter(doc => doc.kind === 'strategy-card')
    .map(doc => [doc.id, doc.sha256]));
const matches = hits.map(result => result.matches.map(({id, read_id, sha256}) =>
    ({id, read_id, sha256})));
console.log(JSON.stringify({cards, matches}));
"""
    try:
        result = subprocess.run(
            ["node", "--input-type=module", "-e", script, "--", *queries],
            cwd=library,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip().splitlines()
        raise ValueError(
            f"strategy library search failed: {detail[-1] if detail else error}"
        ) from error
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise ValueError(
            f"could not run the public strategy query in {library}: {error}"
        ) from error
    return json.loads(result.stdout)


def library_path(value=None):
    default = Path(__file__).resolve().parents[4] / "ascendc-op-develop"
    library = Path(default if value is None else value)
    if not library.is_absolute():
        raise ValueError("strategy library must be an absolute control-side path")
    return library.resolve()


def pin_library(value):
    library = library_path(value)
    if not (library / "scripts/knowledge.mjs").is_file():
        raise ValueError("strategy library is missing the public knowledge catalog")
    cards = search_library(library)["cards"]
    if not cards:
        raise ValueError("strategy library has no active cards")
    return {"path": str(library), "cards": cards}


def strategy_lookup(payload, incumbent, applications, library):
    if not isinstance(payload, dict):
        raise ValueError("lookup needs a strategy query")
    group = text_field(payload, "group")
    if group not in GROUPS:
        raise ValueError("unknown strategy group")
    symptom = text_field(payload, "symptom")
    execution_change = text_field(payload, "execution_change")
    if max(len(symptom), len(execution_change)) > 500:
        raise ValueError("strategy search terms must fit the public query limit")

    search = search_library(library["path"], symptom, execution_change)
    if search["cards"] != library["cards"]:
        raise ValueError("restore the strategy library pinned at task start")
    earlier = {}
    same_group = set()
    for row in applications:
        for card in row["cards"]:
            card_id, sha = card.rsplit("@", 1)
            earlier[card_id] = sha
            if row.get("strategy_selection", {}).get("group") == group:
                same_group.add(card_id)

    return {
        "incumbent": incumbent,
        "group": group,
        "library": library["path"],
        "symptom": symptom,
        "execution_change": execution_change,
        "matches": search["matches"],
        "cards": search["cards"] | earlier,
        "previous_group_cards": sorted(same_group),
    }


def comparison_map(comparisons, prior):
    """Map every compared card onto the difference that separates it."""
    if not isinstance(comparisons, list):
        raise ValueError("new strategy needs comparisons with existing cards")
    if not all(isinstance(row, dict) for row in comparisons):
        raise ValueError("new strategy needs comparisons with existing cards")
    compared = {}
    for row in comparisons:
        other = text_field(row, "id")
        if other not in prior or other in compared:
            raise ValueError("strategy comparison must identify a distinct known card")
        if row.get("relation") != "different":
            raise ValueError("same mechanism must reuse or revise its existing ID")
        compared[other] = text_field(row, "difference")
    return compared


def plan_choice(item, prior, planned, compare_with):
    """Validate one planned strategy card and report its ledger entry."""
    card_id = text_field(item, "id")
    if not CARD_ID.fullmatch(card_id):
        raise ValueError("plan needs distinct valid strategy card IDs")
    if card_id in planned:
        raise ValueError("plan needs distinct valid strategy card IDs")
    action = item.get("action")
    reason = text_field(item, "reason")
    source_sha = prior.get(card_id)
    if action in ("reuse", "revise"):
        if not source_sha:
            raise ValueError("reuse or revise must keep a known strategy ID")
        return {card_id: {"action": action, "reason": reason, "source_sha": source_sha}}
    if action != "new":
        raise ValueError("strategy action must be reuse, revise or new")
    if source_sha:
        raise ValueError("use reuse or revise for a known strategy ID")
    comparisons = comparison_map(item.get("comparisons", []), prior)
    if compare_with - comparisons.keys():
        raise ValueError(
            "new strategy must compare the closest matches and earlier cards in its group"
        )
    return {card_id: {"action": action, "reason": reason, "comparisons": comparisons}}


def plan_choices(lookup, payload):
    """Validate every planned choice and report the entries keyed by card ID."""
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if not isinstance(choices, list):
        raise ValueError("plan needs at least one strategy choice")
    if not choices:
        raise ValueError("plan needs at least one strategy choice")
    if not all(isinstance(item, dict) for item in choices):
        raise ValueError("plan needs at least one strategy choice")
    prior = lookup["cards"]
    nearest = {row[0]["id"] for row in lookup["matches"] if row}
    compare_with = nearest | set(lookup["previous_group_cards"])
    planned = {}
    for item in choices:
        planned.update(plan_choice(item, prior, planned, compare_with))
    return planned


def strategy_plan(lookup, incumbent, payload, now):
    if not lookup or lookup["incumbent"] != incumbent:
        raise ValueError("plan needs a strategy lookup for the current parent")
    planned = plan_choices(lookup, payload)

    return {key: value for key, value in lookup.items() if key != "cards"} | {
        "planned_at": now.isoformat(),
        "choices": planned,
    }


def validate_strategy_plan(plan, incumbent, cards, teacher_timestamp):
    if not plan or plan["incumbent"] != incumbent:
        raise ValueError("issue needs an approved strategy plan for the current parent")
    delivered = dict(card.rsplit("@", 1) for card in cards)
    if delivered.keys() != plan["choices"].keys():
        raise ValueError("the planned and delivered strategy IDs must match")
    for card_id, choice in plan["choices"].items():
        action = choice["action"]
        sha = delivered[card_id]
        if action == "reuse" and sha != choice["source_sha"]:
            raise ValueError("reuse must keep the known card SHA")
        if action == "revise" and sha == choice["source_sha"]:
            raise ValueError("a revised card must have a new SHA")
        if action == "new" and teacher_timestamp <= datetime.fromisoformat(
            plan["planned_at"]
        ):
            raise ValueError(
                "record a plan for a new strategy before its teacher benchmark"
            )
