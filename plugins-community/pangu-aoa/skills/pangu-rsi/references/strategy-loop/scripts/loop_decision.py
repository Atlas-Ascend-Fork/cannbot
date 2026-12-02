# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Replay the accepted prefix of an operator ledger against its pinned evidence."""

import argparse
import json
import logging
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

from evidence import AOA_FAST, artifact, checked, comparable, measurement
from rollouts import attempt_ids, version_assessments

MAX_CARDS = 10
MAX_LOW_GAINS = 3
MIN_GAIN = Decimal("0.01")
ASTRA_FRACTION = Decimal("0.90")
NO_PROMOTION_CAUSES = ("incorrect", "no_change", "inapplicable", "unconfirmed_gain")
RESULT_LOG = logging.getLogger("pangu-rsi.loop-decision")


def configure_logging():
    """Send the decision document to stdout, as the CLI contract expects."""
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")


def stamp(text):
    value = datetime.fromisoformat(text)
    if value.utcoffset() is None:
        raise ValueError("expected a timestamp with timezone")
    return value


def deadline_for(ledger):
    stop = stamp(ledger["started_at"]) + timedelta(hours=12)
    if ledger.get("batch_deadline"):
        stop = min(stop, stamp(ledger["batch_deadline"]))
    return stop


def fast_gain_evidence(root, result):
    """Read the same-wheel noise evidence a fast-perf promotion must carry."""
    if "reverse" in result:
        raise ValueError(
            "fast-perf needs same-wheel noise evidence and one forward pair"
        )
    if not result.get("noise"):
        raise ValueError(
            "fast-perf needs same-wheel noise evidence and one forward pair"
        )
    return json.loads(checked(root, result["noise"]).read_text())


def reverse_contradicts_pair(first, second, parent, candidate):
    """Report whether the reverse pair breaks order or wheel identity."""
    if first.timestamp >= second.timestamp:
        return True
    if first.wheel != candidate.wheel:
        return True
    if second.wheel != parent.wheel:
        return True
    return first.score <= second.score


def reverse_contradicts_context(first, parent):
    """Report whether the reverse candidate left the accepted context."""
    if not first.cases <= parent.cases:
        return True
    if first.conditions[0] != parent.conditions[0]:
        return True
    return first.environment != parent.environment


def reverse_gain_evidence(root, op, parent, candidate, result):
    """Read the reverse pair and noise evidence behind a staged promotion."""
    reverse = json.loads(checked(root, result["reverse"]).read_text())
    first = measurement(root, reverse["candidate_first"], op)
    second = measurement(root, reverse["parent_second"], op)
    comparable(first, second)
    if reverse_contradicts_pair(first, second, parent, candidate):
        raise ValueError("reverse comparison does not confirm promotion")
    if reverse_contradicts_context(first, parent):
        raise ValueError("reverse comparison does not confirm promotion")
    noise = json.loads(checked(root, reverse["noise_evidence"]).read_text())
    noise["relative_noise"] = reverse["relative_noise"]
    return noise, (second, first)


def noise_calibration(root, op, parent, noise):
    """Read the declared noise and the incumbent repeat measurement."""
    declared = Decimal(str(noise["relative_noise"]))
    repeated = measurement(root, noise["parent_repeat"], op)
    comparable(parent, repeated)
    if repeated.wheel != parent.wheel:
        raise ValueError(
            "noise calibration requires another run of the incumbent wheel"
        )
    if parent.timestamp == repeated.timestamp:
        raise ValueError(
            "noise calibration requires another run of the incumbent wheel"
        )
    return declared, abs(repeated.score / parent.score - 1)


def confirm_gain(root, op, parent, candidate, result):
    comparable(parent, candidate)
    if parent.timestamp >= candidate.timestamp or parent.wheel == candidate.wheel:
        raise ValueError("expected incumbent first and changed candidate second")

    if parent.protocol == AOA_FAST:
        noise = fast_gain_evidence(root, result)
        reverse_pair = None
    else:
        noise, reverse_pair = reverse_gain_evidence(
            root, op, parent, candidate, result
        )

    declared_noise, measured_noise = noise_calibration(root, op, parent, noise)
    if not declared_noise.is_finite() or declared_noise < 0:
        raise ValueError("candidate gain within measured parent variability")
    if candidate.score <= parent.score * (1 + max(declared_noise, measured_noise)):
        raise ValueError("candidate gain within measured parent variability")
    return reverse_pair


PROMOTION_FIELDS = ("parent_run", "run", "build", "noise", "reverse")


def full_pair(root, op, incumbent, row):
    parent = measurement(root, row["parent_run"], op)
    candidate = measurement(root, row["run"], op)
    comparable(incumbent, parent, paired=False)
    comparable(parent, candidate)
    if (
        parent.wheel != incumbent.wheel
        or parent.wheel == candidate.wheel
        or parent.timestamp >= candidate.timestamp
    ):
        raise ValueError("expected an ordered full pair against the incumbent wheel")
    return parent, candidate


def promotion(root, op, incumbent, row):
    parent, candidate = full_pair(root, op, incumbent, row)
    if candidate.score <= incumbent.score:
        raise ValueError("promotion needs improvement over the accepted score")
    reverse_pair = confirm_gain(root, op, parent, candidate, row)
    archive = artifact(root, row["build"], candidate.wheel)
    return parent, candidate, reverse_pair, archive


def round_assessments(row):
    return [
        assessment
        for version in (*row.get("revisions", []), row)
        for assessment in version_assessments(version)
    ]


class Freeze(NamedTuple):
    """The validated, immutable header of one ledger."""

    started: datetime
    deadline: datetime
    operator: str
    expected: frozenset


class Accepted(NamedTuple):
    """The accepted checkpoint together with the run and archive behind it."""

    best: object
    checkpoint: object
    archive: object


class Round(NamedTuple):
    """The accounting one replayed application prefix produced."""

    accepted: Accepted
    used: int
    streak: int
    history: list
    pending: object
    pending_attempt: object
    pending_row: object


class OpenRound(NamedTuple):
    """The strategy status of the attempt the ledger left open."""

    accepted: Accepted
    status: object
    gaps: list
    diagnoses: list
    checkpoint: object
    attempt: object


def freeze_ledger(ledger, now):
    """Validate the ledger header and the frozen official case IDs."""
    started = stamp(ledger["started_at"])
    deadline = deadline_for(ledger)
    if now < started:
        raise ValueError("start time is in the future")
    operator = ledger["operator"]
    expected = frozenset(ledger["case_ids"])
    if not expected or len(expected) != len(ledger["case_ids"]):
        raise ValueError("freeze the official case IDs first")
    return Freeze(started, deadline, operator, expected)


def load_baselines(root, ledger, freeze):
    """Measure the accepted baseline and the Astra reference, if recorded."""
    best = checkpoint = archive = None
    base = ledger.get("baseline")
    if base:
        best = measurement(root, base["run"], freeze.operator)
        if best.cases != freeze.expected:
            raise ValueError("baseline is not the official full suite")
        archive = artifact(root, base["build"], best.wheel)
        checkpoint = "baseline"
    ref = None
    if ledger.get("astra"):
        ref = measurement(root, ledger["astra"], freeze.operator)
        if ref.cases != freeze.expected:
            raise ValueError("Astra is not the official full suite")
        if best:
            comparable(best, ref, paired=False)
    return Accepted(best, checkpoint, archive), ref


def round_is_spent(target, best, streak, used):
    """Report whether the round already reached one of its stopping rules."""
    if streak >= MAX_LOW_GAINS:
        return True
    if used == MAX_CARDS:
        return True
    return target is not None and bool(best) and best.score >= target


def next_streak(streak, parent, candidate):
    """Count the consecutive promotions that stayed within the minimum gain."""
    if candidate.score < parent.score * (1 + MIN_GAIN):
        return streak + 1
    return 0


def frozen_cards(row):
    """Return the card list of one application, rejecting a missing freeze."""
    cards = row["cards"]
    if not isinstance(cards, list):
        raise ValueError("missing frozen cards")
    if not cards:
        raise ValueError("missing frozen cards")
    if not all(isinstance(card, str) and card.strip() for card in cards):
        raise ValueError("missing frozen cards")
    return cards


def sequence_is_valid(row, ids, pending, best, ref):
    """Report whether the application continues the accepted prefix."""
    if pending:
        return False
    if row["id"] in ids:
        return False
    if not row["id"]:
        return False
    if not best:
        return False
    return bool(ref)


def record_budget(cards, strategies):
    """Add one application's strategy cards to the round budget."""
    strategies.update(card.rsplit("@", 1)[0] for card in cards)
    used = len(strategies)
    if used > MAX_CARDS:
        raise ValueError("application exceeds remaining budget")
    return used


def attempt_name(row):
    """Return the attempt ID of one application, revision suffix included."""
    revision = len(row.get("revisions", [])) + 1
    if revision > 1:
        return f"{row['id']}.r{revision}"
    return row["id"]


def promoted_state(root, freeze, accepted, streak, row):
    """Confirm a promoted application and report the new accepted state."""
    if row["incumbent"] != accepted.checkpoint:
        raise ValueError("stale incumbent checkpoint")
    parent, candidate, _, archive = promotion(
        root, freeze.operator, accepted.best, row
    )
    return (
        Accepted(candidate, row["id"], archive),
        next_streak(streak, parent, candidate),
    )


def declined_streak(root, freeze, accepted, streak, row):
    """Validate a declined application and report its low-gain streak."""
    if row["cause"] not in NO_PROMOTION_CAUSES:
        raise ValueError("unknown no-promotion reason")
    checked(root, row["evidence"])
    if row["cause"] != "unconfirmed_gain":
        return streak
    if not row.get("parent_run"):
        return streak
    if not row.get("run"):
        return streak
    if row["incumbent"] != accepted.checkpoint:
        raise ValueError("stale incumbent checkpoint")
    parent, candidate = full_pair(root, freeze.operator, accepted.best, row)
    return next_streak(streak, parent, candidate)


def apply_outcome(root, freeze, accepted, streak, row):
    """Apply one finished application to the accepted state."""
    outcome = row["outcome"]
    if outcome == "promoted":
        return promoted_state(root, freeze, accepted, streak, row)
    if outcome == "no_promotion":
        return accepted, declined_streak(root, freeze, accepted, streak, row)
    if outcome == "infrastructure":
        checked(root, row["evidence"])
        return accepted, streak
    raise ValueError("unknown application outcome")


def replay_round(ledger, root, now, freeze, ref, accepted, target):
    """Replay the accepted prefix and report the accounting it produced."""
    used = streak = 0
    strategies = set()
    history = []
    ids = {"baseline"}
    pending = pending_attempt = None
    pending_row = None
    last_time = freeze.started
    for row in ledger["applications"]:
        if round_is_spent(target, accepted.best, streak, used):
            break
        issued = stamp(row["issued_at"])
        if issued < last_time or issued > now:
            raise ValueError("application chronology mismatch")
        if issued >= freeze.deadline:
            break
        if not sequence_is_valid(row, ids, pending, accepted.best, ref):
            raise ValueError("invalid application sequence")
        ids.add(row["id"])
        used = record_budget(frozen_cards(row), strategies)
        last_time = issued
        pending = row["id"]
        pending_attempt = attempt_name(row)
        if row["outcome"] == "pending":
            pending_row = row
            continue
        finished = stamp(row["finished_at"])
        if finished < issued or finished > now:
            raise ValueError("invalid completion time")
        if finished >= freeze.deadline:
            break
        pending = pending_attempt = None
        last_time = finished
        accepted, streak = apply_outcome(root, freeze, accepted, streak, row)
        history.append(row["id"])
    return Round(
        accepted, used, streak, history, pending, pending_attempt, pending_row
    )


def review_exhausted(root, details):
    """Report whether a review excluded every remaining hypothesis."""
    excluded = details["excluded"]
    if not excluded:
        return False
    evidence_ok = all(
        item.get("mechanism") and checked(root, item["result"]) for item in excluded
    )
    if not evidence_ok:
        return False
    return details["remaining"] == []


def review_reasons(ledger, root, round_state, ref):
    """Report the plateau reason that a matching review supports."""
    assessment = ledger.get("review")
    if not assessment:
        return []
    if round_state.pending:
        return []
    if assessment["after"] != round_state.history:
        return []
    if assessment["incumbent"] != round_state.accepted.checkpoint:
        return []
    details = json.loads(checked(root, assessment["evidence"]).read_text())
    if not review_exhausted(root, details):
        return []
    best = round_state.accepted.best
    if ref and best and best.score >= ref.score * ASTRA_FRACTION:
        return ["near_astra_plateau"]
    if details.get("exhausted") is True:
        return ["no_remaining_hypothesis"]
    return []


def stop_reasons(ledger, root, now, freeze, round_state, ref):
    """Collect the reasons that close the round, in ledger order."""
    reasons = []
    if now >= freeze.deadline:
        reasons.append("deadline")
    if round_state.streak >= MAX_LOW_GAINS:
        reasons.append("three_low_gains")
    if round_state.used == MAX_CARDS and not round_state.pending:
        reasons.append("application_limit")
    reasons.extend(review_reasons(ledger, root, round_state, ref))
    if ledger.get("abort"):
        reasons.append("infrastructure_blocked")
    return reasons


def should_accept_pending(ledger, reasons, target, winner):
    """Report whether a historical single-attempt ledger exports the winner."""
    if "student_parallelism" in ledger:
        return False
    if reasons:
        return True
    return target is not None and Decimal(winner["score"]) >= target


def accept_pending(root, freeze, accepted, pending_id, winner):
    """Adopt a historical winner and the open application as checkpoint."""
    _, candidate, _, archive = promotion(
        root, freeze.operator, accepted.best, winner
    )
    return Accepted(candidate, pending_id, archive)


def pending_round(root, ledger, freeze, round_state, reasons, target):
    """Describe the open attempt and the checkpoint its assessments support."""
    pending_row = round_state.pending_row
    if not pending_row:
        return OpenRound(round_state.accepted, None, [], [], None, None)
    current = attempt_ids(ledger, round_state.pending_attempt)
    diagnoses = [
        entry
        for entry in pending_row.get("diagnoses", [])
        if entry["attempt"] in current
    ]
    assessments = round_assessments(pending_row)
    status = "awaiting_result"
    if pending_row.get("revisions"):
        status = "retesting"
    gaps = []
    current_checks = version_assessments(pending_row)
    if current_checks:
        status = "needs_revision"
        best_current = max(current_checks, key=lambda check: Decimal(check["score"]))
        gaps = best_current["misses"]
    if any(not check["misses"] for check in assessments):
        status = "verified"
    accepted = round_state.accepted
    checkpoint = attempt = None
    if assessments:
        winner = max(assessments, key=lambda check: Decimal(check["score"]))
        checkpoint = {"attempt": winner["attempt"], "score": winner["score"]}
        # Historical single-attempt ledgers retain their original export rules.
        if should_accept_pending(ledger, reasons, target, winner):
            accepted = accept_pending(
                root, freeze, accepted, round_state.pending, winner
            )
            attempt = winner["attempt"]
    return OpenRound(accepted, status, gaps, diagnoses, checkpoint, attempt)


def reached(target, best):
    """Report whether the accepted score met the round target."""
    if target is None:
        return False
    return bool(best) and best.score >= target


def near_astra(ref, best):
    """Report whether the accepted score reached the Astra fraction."""
    if not ref:
        return False
    if not best:
        return False
    return best.score >= ref.score * ASTRA_FRACTION


def round_action(ledger, round_state, reasons, ref):
    """Choose the next controller action from the replayed round."""
    if reasons:
        return "close_and_report"
    if ledger.get("status") == "paused":
        return "paused"
    if round_state.pending:
        return "resume_current"
    if round_state.accepted.best is None or ref is None:
        return "measure_baselines"
    return "select_strategy"


def decision(ledger, root, now):
    if ledger.get("closed"):
        return ledger["closed"]
    freeze = freeze_ledger(ledger, now)
    accepted, ref = load_baselines(root, ledger, freeze)
    baseline_score = str(accepted.best.score) if accepted.best else None
    target = (
        Decimal(str(ledger["target"])) if ledger.get("target") is not None else None
    )
    round_state = replay_round(ledger, root, now, freeze, ref, accepted, target)
    reasons = stop_reasons(ledger, root, now, freeze, round_state, ref)
    open_state = pending_round(root, ledger, freeze, round_state, reasons, target)
    best = open_state.accepted.best
    target_reached = reached(target, best)
    if target_reached:
        reasons.append("target_reached")
    near = near_astra(ref, best)
    action = round_action(ledger, round_state, reasons, ref)
    archive = open_state.accepted.archive
    return {
        "action": action,
        "baseline_score": baseline_score,
        "at_or_above_astra_90_percent": near,
        "target_reached": target_reached,
        "astra_score": str(ref.score) if ref else None,
        "elapsed_seconds": max(
            0, int((min(now, freeze.deadline) - freeze.started).total_seconds())
        ),
        "reasons": reasons,
        "deadline": freeze.deadline.isoformat(),
        "seconds_left": max(0, int((freeze.deadline - now).total_seconds())),
        "applications_used": round_state.used,
        "remaining_slots": MAX_CARDS - round_state.used,
        "low_gain_streak": round_state.streak,
        "pending": round_state.pending,
        "pending_attempt": round_state.pending_attempt,
        "pending_attempts": attempt_ids(ledger, round_state.pending_attempt),
        "strategy_status": open_state.status,
        "strategy_misses": open_state.gaps,
        "pending_diagnoses": open_state.diagnoses,
        "pending_checkpoint": open_state.checkpoint,
        "accepted_attempt": open_state.attempt,
        "accepted_checkpoint": open_state.accepted.checkpoint,
        "accepted_score": str(best.score) if best else None,
        "source_archive": str(archive) if archive else None,
    }


def evaluate(ledger, now, root=Path(".")):
    return decision(ledger, root, now)


if __name__ == "__main__":
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    args = parser.parse_args()
    RESULT_LOG.info(
        json.dumps(
            decision(
                json.loads(args.ledger.read_text()),
                args.ledger.resolve().parent,
                datetime.now(UTC),
            ),
            ensure_ascii=False,
        )
    )
