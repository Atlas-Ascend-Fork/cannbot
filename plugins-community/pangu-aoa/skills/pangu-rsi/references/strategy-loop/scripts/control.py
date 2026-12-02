# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Transactional Linux controller for one operator in a pinned skill checkout."""

import argparse
import fcntl
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

from evidence import (
    aoa_benchmark,
    checked,
    comparable,
    device_assignment,
    digest,
    measurement,
    report_data,
)
from control_report import accepted_row, finalize, utc, write
from loop_decision import (
    PROMOTION_FIELDS,
    confirm_gain,
    deadline_for,
    full_pair,
    decision,
    promotion,
    round_assessments,
)
from owned_process import start_ticks
from rollouts import attempt_assessment, attempt_lock_path, current_attempt_ids, held
from student_evidence import (
    attempt_receipt,
    launch_record,
    marker_path,
    observed_cards,
    open_events,
    read_ref,
    reference,
    session_ids,
    trace_chain,
)
from student_slots import student_slots
from strategy_selection import (
    library_path,
    pin_library,
    strategy_lookup,
    strategy_plan,
    validate_strategy_plan,
)

RESULT_LOG = logging.getLogger("pangu-rsi.control")
PROGRESS_LOG = logging.getLogger("pangu-rsi.control.progress")
UNHANDLED = object()


def configure_logging():
    """Send results to stdout and long waits to stderr, as the CLI contract expects."""
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    PROGRESS_LOG.setLevel(logging.INFO)
    PROGRESS_LOG.propagate = False
    if not PROGRESS_LOG.handlers:
        PROGRESS_LOG.addHandler(logging.StreamHandler(stream=sys.stderr))


def student_seconds(state):
    remaining = (datetime.fromisoformat(state["deadline"]) - utc()).total_seconds()
    if remaining <= 0:
        raise TimeoutError("deadline reached before launch")
    return remaining


def skill_hash():
    skill = Path(__file__).resolve().parents[1]
    h = hashlib.sha256()
    for p in sorted(skill.rglob("*")):
        if p.is_file() and p.suffix in {".py", ".md"}:
            h.update(
                str(p.relative_to(skill)).encode() + b"\0" + bytes.fromhex(digest(p))
            )
    return h.hexdigest()


@contextmanager
def lock(path, block=True):
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        yield f


def status(root, ledger):
    if ledger["skill_hash"] != skill_hash():
        raise ValueError("restore the pinned skill checkout")
    if ledger.get("closed"):
        return ledger["closed"]
    d = decision(ledger, root, utc())
    if d["action"] == "close_and_report":
        ledger["closed"] = dict(d, closed_at=utc().isoformat())
        write(root / "loop-ledger.json", json.dumps(ledger, indent=2))
        return ledger["closed"]
    return d


def card_ids(cards):
    return tuple(card.rsplit("@", 1)[0] for card in cards)


def incumbent_run(root, ledger, state):
    row = accepted_row(ledger, state["accepted_checkpoint"])
    return measurement(root, row["run"], ledger["operator"])


def _case_miss(case, direction, before, after, floor):
    if case not in before.cases:
        return f"用例 {case} 缺少{direction}计时"
    gain = before.case_times[case] / after.case_times[case]
    if gain < floor:
        return f"用例 {case} {direction} {gain:.4f}× 低于 {floor}×"
    return None


def strategy_misses(checks, parent, candidate, reverse_pair):
    misses = []
    suite_gain = candidate.score / parent.score
    suite_floor = Decimal(str(checks["min_suite_speedup"]))
    if suite_gain < suite_floor:
        misses.append(f"全量 {suite_gain:.4f}× 低于 {suite_floor}×")
    for item in checks["cases"]:
        case = item["case_id"]
        floor = Decimal(str(item["min_speedup"]))
        comparisons = [("正序", parent, candidate)]
        if reverse_pair:
            comparisons.append(("反序", *reverse_pair))
        for direction, before, after in comparisons:
            miss = _case_miss(case, direction, before, after, floor)
            if miss is not None:
                misses.append(miss)
    return misses


def validate_strategy_checks(checks):
    if not isinstance(checks.get("mechanism"), str) or not checks["mechanism"].strip():
        raise ValueError("strategy checks need an observable mechanism")
    cases = checks.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("strategy checks need at least one required case")
    ids = [item["case_id"] for item in cases]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate required strategy case")
    for raw in [checks["min_suite_speedup"], *(item["min_speedup"] for item in cases)]:
        value = Decimal(str(raw))
        if not value.is_finite() or value <= 1:
            raise ValueError("strategy speedup floors must be greater than 1")


REDO_GAIN_FRACTION = Decimal("0.60")
PASS_GAIN_FRACTION = Decimal("0.80")


def teacher_gain_comparison(root, op, row, parent, candidate):
    trial = read_ref(root, row["preflight"])
    teacher_parent = measurement(root, trial["parent_run"], op)
    teacher = measurement(root, trial["teacher_run"], op)
    comparable(parent, teacher_parent)
    comparable(teacher_parent, teacher)
    if parent.wheel != teacher_parent.wheel or teacher.score <= teacher_parent.score:
        raise ValueError(
            "compare student and teacher gains against the same parent wheel"
        )
    teacher_gain = teacher.score / teacher_parent.score - 1
    student_gain = candidate.score / parent.score - 1
    # Compare the unrounded ratios, including the exact band boundaries.
    student_delta = (candidate.score - parent.score) * teacher_parent.score
    teacher_delta = (teacher.score - teacher_parent.score) * parent.score
    grade = "pass"
    if student_delta < REDO_GAIN_FRACTION * teacher_delta:
        grade = "redo"
    elif student_delta < PASS_GAIN_FRACTION * teacher_delta:
        grade = "review"
    return {
        "student_gain": str(student_gain),
        "teacher_gain": str(teacher_gain),
        "teacher_gain_fraction": str(student_gain / teacher_gain),
        "grade": grade,
    }


def bound_student_build(root, ledger, row, attempt, build_ref, wheel):
    student_ref, record = attempt_receipt(root, attempt)
    ensure_receipt_matches(row, ledger, record)
    source_manifest = record.get("source_manifest")
    build = read_ref(root, build_ref)
    ensure_build_matches(build, source_manifest, wheel)
    checked(root, source_manifest)
    return student_ref, record


def ensure_receipt_matches(row, ledger, record):
    """The student receipt must describe this application and model."""
    if record["application"] != row["id"]:
        raise ValueError("student attempt does not match the ledger")
    if record["cards"] != row["cards"]:
        raise ValueError("student attempt does not match the ledger")
    if record["incumbent"] != row["incumbent"]:
        raise ValueError("student attempt does not match the ledger")
    if record["model"] != ledger.get("model"):
        raise ValueError("student attempt does not match the ledger")


def ensure_build_matches(build, source_manifest, wheel):
    """The measured build must come from this student's captured sources."""
    message = (
        "the evaluated build must use the source manifest captured from this student"
    )
    if not source_manifest:
        raise ValueError(message)
    if build.get("manifest_sha256") != source_manifest["sha256"]:
        raise ValueError(message)
    if build.get("wheel_sha256") != wheel:
        raise ValueError(message)


DIAGNOSIS_FIELDS = ("attempt", "kind", "breakpoint", "next_action", "evidence")
NO_RESULT_STAGES = {
    "launch",
    "read",
    "source",
    "build",
    "correctness",
    "performance",
}
ATTRIBUTIONS = {"ability", "strategy", "unclear"}


def diagnose_attempt(root, ledger, state, row, payload):
    """Record one failed attempt with its earliest breakpoint."""
    if payload["attempt"] not in state["pending_attempts"]:
        raise ValueError("diagnose must identify a current attempt")
    ensure_breakpoint_recorded(payload)
    checked(root, payload["evidence"])
    entry = {key: payload[key] for key in DIAGNOSIS_FIELDS}
    if entry["kind"] == "no_result":
        describe_no_result(row, payload, entry)
    elif entry["kind"] == "performance":
        describe_performance(root, ledger, state, row, payload, entry)
    else:
        raise ValueError("diagnosis kind must be no_result or performance")
    return entry


def ensure_breakpoint_recorded(payload):
    if not payload["breakpoint"].strip() or not payload["next_action"].strip():
        raise ValueError(
            "record the earliest failure and the next same-strategy action"
        )


def describe_no_result(row, payload, entry):
    """Reject a no-result diagnosis that has measured evidence behind it."""
    message = "use measured performance evidence for a completed full pair"
    if attempt_assessment(row, payload["attempt"]):
        raise ValueError(message)
    if payload.get("parent_run") or payload.get("run"):
        raise ValueError(message)
    if payload.get("stage") not in NO_RESULT_STAGES:
        raise ValueError("no-result diagnosis needs the stage where evidence stopped")
    entry["stage"] = payload["stage"]


def describe_performance(root, ledger, state, row, payload, entry):
    """Record the measured full pair behind a performance miss."""
    op = ledger["operator"]
    parent, candidate = full_pair(root, op, incumbent_run(root, ledger, state), payload)
    student_ref, _ = bound_student_build(
        root, ledger, row, payload["attempt"], payload["build"], candidate.wheel
    )
    gain = teacher_gain_comparison(root, op, row, parent, candidate)
    ensure_gain_failure(row, parent, candidate, gain)
    entry.update(
        gain,
        parent_run=payload["parent_run"],
        run=payload["run"],
        build=payload["build"],
        student=student_ref,
    )
    if gain["grade"] == "review":
        entry.update(attribution_fields(payload))


def ensure_gain_failure(row, parent, candidate, gain):
    """A performance diagnosis needs a real miss on the full pair."""
    if gain["grade"] != "pass":
        return
    if strategy_misses(row["strategy_checks"], parent, candidate, None):
        return
    raise ValueError("the full measurement does not show a performance failure")


def attribution_fields(payload):
    """Require an evidence-backed attribution for the 60%–80% band."""
    message = "60%–80% needs an evidence-backed attribution"
    attribution = payload.get("attribution")
    basis = payload.get("attribution_basis")
    if attribution not in ATTRIBUTIONS:
        raise ValueError(message)
    if not isinstance(basis, str):
        raise ValueError(message)
    if not basis.strip():
        raise ValueError(message)
    return {"attribution": attribution, "attribution_basis": basis}


WITNESS_ERROR = "strategy evidence must identify the assessed student launch and run"
MEASURED_CASES_ERROR = "strategy evidence must list actual measured case IDs"


def assess_candidate(root, ledger, state, row, payload):
    """Assess one completed attempt against the frozen strategy checks."""
    receipts = {key: payload[key] for key in PROMOTION_FIELDS if key in payload}
    op = ledger["operator"]
    parent, candidate, reverse_pair, _ = promotion(
        root, op, incumbent_run(root, ledger, state), receipts
    )
    evidence = payload["strategy_evidence"]
    witness = strategy_witness(root, evidence)
    attempt = payload["attempt"]
    student_ref, record = bound_student_build(
        root, ledger, row, attempt, payload["build"], candidate.wheel
    )
    validate_witness(witness, student_ref, payload, candidate)
    checks = row["strategy_checks"]
    performance = teacher_gain_comparison(root, op, row, parent, candidate)
    misses = strategy_misses(checks, parent, candidate, reverse_pair)
    misses += performance_misses(performance)
    misses += mechanism_misses(witness, checks)
    misses += independence_misses(root, row, record)
    return dict(
        receipts,
        attempt=attempt,
        score=str(candidate.score),
        strategy_evidence=evidence,
        student=student_ref,
        performance=performance,
        misses=misses,
    )


def validate_witness(witness, student_ref, payload, candidate):
    """Check that the witness binds this launch, run and measured case set."""
    if witness.get("student") != student_ref:
        raise ValueError(WITNESS_ERROR)
    if witness["run"] != payload["run"]:
        raise ValueError(WITNESS_ERROR)
    if not isinstance(witness["mechanism_passed"], bool):
        raise ValueError("strategy evidence needs a boolean mechanism verdict")
    if not witness["observation"].strip():
        raise ValueError("record the observed mechanism or first breakpoint")
    hits = witness["hit_cases"]
    if not isinstance(hits, list):
        raise ValueError(MEASURED_CASES_ERROR)
    if not set(hits) <= candidate.cases:
        raise ValueError(MEASURED_CASES_ERROR)


def performance_misses(performance):
    """Translate the teacher-gain grade into the recorded strategy misses."""
    captured = Decimal(performance["teacher_gain_fraction"]) * 100
    if performance["grade"] == "redo":
        return [f"性能不合格，增幅达成率 {captured:.2f}% 低于 60%。同策略重做。"]
    if performance["grade"] == "review":
        return [f"增幅达成率 {captured:.2f}% 处于 60% 至不足 80%，需归因后决定复验。"]
    return []


def mechanism_misses(witness, checks):
    """Require every frozen case to be hit and the mechanism to hold."""
    hits = witness["hit_cases"]
    misses = [
        f"用例 {item['case_id']} 未证实命中"
        for item in checks["cases"]
        if item["case_id"] not in hits
    ]
    if not witness["mechanism_passed"]:
        misses.append(f"机制未验证。{witness['observation']}")
    return misses


def independence_misses(root, row, record):
    """Reject guided sessions and traces that skip frozen cards."""
    misses = []
    if not record["independent"]:
        misses.append("本次有定向反馈，需在干净会话独立复验策略")
    frozen = read_ref(root, row["preflight"])["frozen_files"]
    for card in observed_cards(root, record, frozen):
        misses.append(f"学生轨迹未证明完整读取冻结卡 {card}")
    return misses


def strategy_witness(root, evidence):
    witness = json.loads(checked(root, evidence).read_text())
    checked(root, witness["trace"])
    return witness


def previous_student_attempts(root, row, record):
    previous = record.get("previous")
    while previous:
        earlier = read_ref(root, previous)
        yield earlier
        previous = earlier.get("previous")
    for revision in row.get("revisions", []):
        for attempt in revision.get("attempts", [revision["attempt"]]):
            marker = marker_path(root, attempt)
            if marker.exists():
                yield json.loads(marker.read_text())


def same_strategy_retested(root, row, record):
    """Say whether a later trace retried this exact strategy."""
    for prior in previous_student_attempts(root, row, record):
        if same_strategy_seed(prior, row, record) and later_trace(root, prior, record):
            return True
    return False


def same_strategy_seed(prior, row, record):
    """The earlier attempt must share application, model, cards and parent."""
    if prior.get("application") != row["id"]:
        return False
    if prior.get("incumbent") != record["incumbent"]:
        return False
    if prior.get("model") != record["model"]:
        return False
    if card_ids(prior.get("cards", [])) != card_ids(record["cards"]):
        return False
    return (
        prior.get("parent_archive", {}).get("sha256")
        == record["parent_archive"]["sha256"]
    )


def later_trace(root, prior, record):
    """The earlier attempt must have produced a different, non-empty trace."""
    if prior["cards"] == record["cards"]:
        if record.get("kind") != "guided":
            return False
        if prior.get("prompt", {}).get("sha256") == record["prompt"]["sha256"]:
            return False
    if not prior.get("trace"):
        return False
    if prior["trace"] == record["trace"]:
        return False
    return any(
        event.get("type") in {"tool_use", "text"}
        for _, event in open_events(checked(root, prior["trace"]))
    )


STRATEGY_RESOLUTION_ERROR = "strategy checks remain unmet; revise or record an evidence-backed strategy resolution"
RESOLUTION_EVIDENCE_ERROR = (
    "strategy resolution evidence must identify this attempt and its breakpoint"
)
UNRULED_REPAIRS_ERROR = "record evidence ruling out the remaining same-strategy repairs"
DECISION_EVENT_ERROR = (
    "strategy resolution must point to an actual decision event in this attempt"
)
RESOLUTION_DECISIONS = {"switch", "exhausted", "ability_limited"}


def settle_strategy(root, ledger, state, row, payload):
    """Return the verified attempt or the recorded strategy resolution."""
    verified = next(
        (item for item in reversed(round_assessments(row)) if not item["misses"]),
        None,
    )
    if verified:
        return verify_strategy(root, verified)
    resolution = strategy_resolution(payload)
    evidence = read_ref(root, resolution["evidence"])
    attempt = payload.get("attempt", row["id"])
    student_ref, record = attempt_receipt(root, attempt)
    ensure_resolution_identity(row, evidence, attempt, record)
    ensure_resolution_choice(resolution, evidence, student_ref)
    check = attempt_assessment(row, attempt) or {}
    tested_run = check.get("run") or payload.get("run")
    review = attribution_review(row, student_ref, tested_run)
    performance = settle_performance(root, ledger, state, row, payload, check)
    ensure_attributed(performance, review)
    if resolution["decision"] == "ability_limited":
        ensure_ability_limited(root, review)
    else:
        ensure_strategy_exhausted(root, row, record, evidence)
    ensure_decision_event(root, evidence, record)
    return resolution


def verify_strategy(root, assessment):
    """Confirm the witness and the student traces behind a passing assessment."""
    strategy_witness(root, assessment["strategy_evidence"])
    record = read_ref(root, assessment["student"])
    for trace in trace_chain(root, record):
        checked(root, trace)
    return {"decision": "verified", "attempt": assessment["attempt"]}


def strategy_resolution(payload):
    """Check the recorded reason for closing without a verified strategy."""
    resolution = payload.get("strategy_resolution", {})
    if resolution.get("decision") not in RESOLUTION_DECISIONS:
        raise ValueError(STRATEGY_RESOLUTION_ERROR)
    if not isinstance(resolution.get("breakpoint"), str):
        raise ValueError(STRATEGY_RESOLUTION_ERROR)
    if not resolution["breakpoint"].strip():
        raise ValueError(STRATEGY_RESOLUTION_ERROR)
    if not isinstance(resolution.get("reason"), str):
        raise ValueError(STRATEGY_RESOLUTION_ERROR)
    if not resolution["reason"].strip():
        raise ValueError(STRATEGY_RESOLUTION_ERROR)
    return resolution


def ensure_resolution_identity(row, evidence, attempt, record):
    """The evidence and the attempt receipt must describe this application."""
    if not isinstance(evidence, dict):
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if evidence.get("id") != row["id"]:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if evidence.get("attempt") != attempt:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if record["application"] != row["id"]:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if record["cards"] != row["cards"]:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)


def ensure_resolution_choice(resolution, evidence, student_ref):
    """The evidence must repeat the recorded decision, breakpoint and reason."""
    if evidence.get("student") != student_ref:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if evidence.get("decision") != resolution["decision"]:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if evidence.get("breakpoint") != resolution["breakpoint"]:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)
    if evidence.get("reason") != resolution["reason"]:
        raise ValueError(RESOLUTION_EVIDENCE_ERROR)


def attribution_review(row, student_ref, tested_run):
    """Find the 60%–80% diagnosis that explains this attempt."""
    for item in reversed(row.get("diagnoses", [])):
        if item.get("grade") != "review":
            continue
        if item.get("student") != student_ref:
            continue
        if item["run"] != tested_run:
            continue
        return item
    return None


def settle_performance(root, ledger, state, row, payload, check):
    """Reuse the recorded assessment or measure an unconfirmed gain now."""
    if check:
        return check.get("performance", {})
    if payload.get("cause") != "unconfirmed_gain":
        return {}
    if not payload.get("parent_run"):
        return {}
    if not payload.get("run"):
        return {}
    op = ledger["operator"]
    parent, candidate = full_pair(root, op, incumbent_run(root, ledger, state), payload)
    return teacher_gain_comparison(root, op, row, parent, candidate)


def ensure_attributed(performance, review):
    """Force an attribution for a 60%–80% result before closing."""
    if performance.get("grade") == "review" and review is None:
        raise ValueError("attribute the 60%–80% performance result before closing")
    if not review:
        return
    if review["attribution"] == "strategy":
        raise ValueError(
            "revise the card and redo the strategy-dominant performance miss"
        )
    if review["attribution"] == "unclear":
        raise ValueError("resolve the performance attribution before closing")


def ensure_ability_limited(root, review):
    """Ability-limited closure needs a measured 60%–80% result and its evidence."""
    message = (
        "ability-limited closure needs a measured 60%–80% result and ability evidence"
    )
    if not review:
        raise ValueError(message)
    if review["attribution"] != "ability":
        raise ValueError(message)
    checked(root, review["evidence"])


def ensure_strategy_exhausted(root, row, record, evidence):
    """Require a same-strategy retest and evidence ruling out remaining repairs."""
    if not same_strategy_retested(root, row, record):
        raise ValueError(
            "retry or revise the same strategy and run the retest before closing"
        )
    excluded = evidence.get("excluded")
    if evidence.get("remaining") != []:
        raise ValueError(UNRULED_REPAIRS_ERROR)
    if not isinstance(excluded, list) or not excluded:
        raise ValueError(UNRULED_REPAIRS_ERROR)
    for item in excluded:
        if not isinstance(item, dict):
            raise ValueError(UNRULED_REPAIRS_ERROR)
        if not isinstance(item.get("change"), str):
            raise ValueError(UNRULED_REPAIRS_ERROR)
        if not item["change"].strip():
            raise ValueError(UNRULED_REPAIRS_ERROR)
        checked(root, item["result"])


def ensure_decision_event(root, evidence, record):
    """The resolution must cite a decision event inside this attempt's traces."""
    line = evidence.get("event_line")
    trace = evidence.get("trace")
    if trace not in trace_chain(root, record):
        raise ValueError(DECISION_EVENT_ERROR)
    if type(line) is not int:
        raise ValueError(DECISION_EVENT_ERROR)
    if not cites_decision_event(root, trace, record, line):
        raise ValueError(DECISION_EVENT_ERROR)


def cites_decision_event(root, trace, record, line):
    """Look for the cited line among this session's completed events."""
    for number, event in open_events(checked(root, trace)):
        if number != line:
            continue
        if event["sessionID"] != record["session_id"]:
            continue
        if event.get("type") in {"tool_use", "text"}:
            return True
    return False


FRONT_EVIDENCE_ERROR = (
    "record the bottleneck, scored cases, suite impact and alternative mechanisms"
)


def validate_main_front(root, ledger, payload, before, after, checks):
    """Check the main-front evidence that justifies a new application."""
    if not payload.get("main_front"):
        raise ValueError("issue needs current bottleneck and main-front evidence")
    front = read_ref(root, payload["main_front"])
    if front.get("parent_wheel") != before.wheel:
        raise ValueError("main-front evidence must identify the current parent wheel")
    validate_front_cases(front, ledger, checks)
    checked(root, front["evidence"])
    require_small_gain_reason(front, before, after)


def validate_front_cases(front, ledger, checks):
    """Require scored cases that intersect the frozen strategy cases."""
    cases = front.get("case_ids")
    if not isinstance(cases, list):
        raise ValueError(FRONT_EVIDENCE_ERROR)
    if not cases:
        raise ValueError(FRONT_EVIDENCE_ERROR)
    if not all(isinstance(case, str) for case in cases):
        raise ValueError(FRONT_EVIDENCE_ERROR)
    if not set(cases) <= set(ledger["case_ids"]):
        raise ValueError(FRONT_EVIDENCE_ERROR)
    if not set(cases) & {item["case_id"] for item in checks["cases"]}:
        raise ValueError(FRONT_EVIDENCE_ERROR)
    for key in ("bottleneck", "suite_impact", "alternatives"):
        if not isinstance(front.get(key), str):
            raise ValueError(FRONT_EVIDENCE_ERROR)
        if not front[key].strip():
            raise ValueError(FRONT_EVIDENCE_ERROR)


def require_small_gain_reason(front, before, after):
    """A strategy slot at 5% gain or less needs a recorded reason."""
    if after.score > before.score * Decimal("1.05"):
        return
    message = (
        "paired gain of at most 5% needs a documented reason to use a strategy slot"
    )
    reason = front.get("small_gain_reason")
    if not isinstance(reason, str):
        raise ValueError(message)
    if not reason.strip():
        raise ValueError(message)


PREFLIGHT_ERROR = "teacher preflight does not support this delivery"
FROZEN_CARDS_ERROR = "delivered card IDs and hashes must match the frozen files"


def validate_preflight(root, ledger, state, payload, *, new_issue=False):
    """Check the teacher's private preflight before accepting a delivery."""
    trial, before, after = preflight_pair(root, ledger, payload)
    incumbent = incumbent_run(root, ledger, state)
    comparable(incumbent, before, paired=False)
    ensure_preflight_supports_delivery(incumbent, before, after, trial, payload)
    reverse_pair = confirm_gain(root, ledger["operator"], before, after, trial)
    checks = trial.get("strategy_checks", {})
    validate_strategy_checks(checks)
    ensure_strategy_gain(checks, before, after, reverse_pair)
    checked(root, trial["boundary_evidence"])
    cards = frozen_card_refs(root, trial)
    ensure_frozen_cards(cards, payload)
    ensure_preflight_incumbent(state, payload)
    if new_issue:
        validate_main_front(root, ledger, payload, before, after, checks)
        teacher_start = teacher_benchmark_start(root, trial, after)
        validate_strategy_plan(
            ledger.get("strategy_plan"),
            state["accepted_checkpoint"],
            cards,
            teacher_start,
        )
    return checks


def preflight_pair(root, ledger, payload):
    """Load the teacher preflight trial and its ordered measurement pair."""
    trial = json.loads(checked(root, payload["preflight"]).read_text())
    before = measurement(root, trial["parent_run"], ledger["operator"])
    after = measurement(root, trial["teacher_run"], ledger["operator"])
    comparable(before, after)
    return trial, before, after


def ensure_preflight_supports_delivery(incumbent, before, after, trial, payload):
    """The preflight must measure this incumbent and the delivered cards."""
    if before.wheel != incumbent.wheel:
        raise ValueError(PREFLIGHT_ERROR)
    if after.score <= before.score:
        raise ValueError(PREFLIGHT_ERROR)
    if trial["cards"] != payload["cards"]:
        raise ValueError(PREFLIGHT_ERROR)
    if not trial["decision"].strip():
        raise ValueError(PREFLIGHT_ERROR)


def ensure_strategy_gain(checks, before, after, reverse_pair):
    """The teacher pair must clear every frozen strategy check."""
    misses = strategy_misses(checks, before, after, reverse_pair)
    if misses:
        raise ValueError(
            "teacher preflight misses frozen strategy checks: " + ", ".join(misses)
        )


def frozen_card_refs(root, trial):
    """Identify every delivered card by its frozen digest."""
    return [
        f"{card['id']}@{digest(checked(root, card))}" for card in trial["frozen_files"]
    ]


def ensure_frozen_cards(cards, payload):
    """The delivered card IDs and hashes must match the frozen files."""
    if cards != payload["cards"]:
        raise ValueError(FROZEN_CARDS_ERROR)
    if len(cards) != len(set(card_ids(cards))):
        raise ValueError(FROZEN_CARDS_ERROR)


def ensure_preflight_incumbent(state, payload):
    """Preflight must identify the current incumbent and the selection rationale."""
    message = "preflight must identify the current incumbent and selection rationale"
    if payload["incumbent"] != state["accepted_checkpoint"]:
        raise ValueError(message)
    if not payload["selection"].strip():
        raise ValueError(message)


def teacher_benchmark_start(root, trial, after):
    """Start from the teacher run timestamp, refined by its device lease."""
    receipt = read_ref(root, trial["teacher_run"])
    teacher_start = after.timestamp
    lease_ref = receipt.get("device_lease")
    if not lease_ref:
        return teacher_start
    lease = read_ref(root, lease_ref)
    return datetime.fromtimestamp(lease["started_ns"] / 1_000_000_000, UTC)


def deliver_if_closed(root, ledger, state):
    if state["action"] == "close_and_report":
        stop_attempts(root)
        finalize(root, ledger, state)
    return state


CONTRACT_FIELDS = (
    "operator",
    "case_ids",
    "skill_hash",
    "target",
    "batch_deadline",
    "device",
    "benchmark",
    "model",
)
APPLICATION_FIELDS = (
    "id",
    "cards",
    "incumbent",
    "selection",
    "preflight",
    "main_front",
)
FINISH_FIELDS = (
    "outcome",
    "observation",
    "cause",
    "evidence",
    "parent_run",
    "run",
    "build",
    "noise",
    "reverse",
)
NO_PROMOTION_CAUSES = {"incorrect", "no_change", "inapplicable", "unconfirmed_gain"}
INVALID_APPLICATION_ID = "invalid application ID"
APPLICATION_NOT_ELIGIBLE = "application not eligible to run"


class Control:
    """One locked controller action and the ledger it may rewrite."""

    def __init__(self, root, ledger, state, payload, action):
        self.root = root
        self.path = root / "loop-ledger.json"
        self.ledger = ledger
        self.state = state
        self.payload = payload
        self.action = action
        self.retire = []
        self.result = None


def change(root, action, payload=None):
    """Apply one ledger transition under the operator lock."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "loop-ledger.json"
    with lock(root / ".controller.lock"):
        if action == "init" and not path.exists():
            create_ledger(root, payload, path)
        ledger = json.loads(path.read_text())
        ensure_same_contract(ledger, action, payload)
        state = status(root, ledger)
        if state["action"] == "close_and_report":
            return delivered_view(root, ledger, state, action)
        if action == "teacher":
            return teacher_view(root, ledger, state)
        if action in {"state", "init"}:
            return state_view(ledger, state, action)
        control = Control(root, ledger, state, payload, action)
        apply_action(control)
        if control.result is not None:
            return control.result
        settled = status(root, ledger)
        write(path, json.dumps(ledger, indent=2))
        if control.retire is None or control.retire:
            stop_attempts(root, control.retire)
        return deliver_if_closed(root, ledger, settled)


def delivered_view(root, ledger, state, action):
    """Deliver the terminal report, then answer in the shape of the action."""
    delivered = deliver_if_closed(root, ledger, state)
    if action == "teacher":
        return teacher_view(root, ledger, delivered)
    return delivered


def state_view(ledger, state, action):
    """Return the decision, plus the recorded strategy query for state queries."""
    if action != "state":
        return state
    if state["action"] != "select_strategy":
        return state
    keys = ("strategy_lookup", "strategy_plan")
    return state | {key: ledger[key] for key in keys if key in ledger}


def create_ledger(root, payload, path):
    """Freeze the operator contract and the pinned strategy library at start."""
    if (root / "LOOP_STATE.md").exists() or (root / "student").exists():
        raise ValueError(
            "existing historical run needs its original receipts and start time"
        )
    ledger = {key: payload[key] for key in ("operator", "case_ids", "skill_hash")}
    apply_init_options(ledger, payload)
    ledger.update(
        strategy_library=pin_library(payload.get("strategy_library")),
        target=payload.get("target"),
        batch_deadline=payload.get("batch_deadline"),
        started_at=utc().isoformat(),
        baseline=None,
        astra=None,
        applications=[],
        student_parallelism=payload.get("student_parallelism", 2),
    )
    validate_parallelism(ledger)
    status(root, ledger)
    write(path, json.dumps(ledger, indent=2))


def apply_init_options(ledger, payload):
    """Attach the optional model, device and benchmark contract."""
    if payload.get("model") is not None:
        ensure_model_id(payload["model"])
        ledger["model"] = payload["model"]
    if payload.get("device") is not None:
        device_assignment(payload["device"])
        ledger["device"] = payload["device"]
    if payload.get("benchmark") is None:
        return
    if "device" not in ledger:
        raise ValueError("fast-perf requires an assigned device")
    ledger["benchmark"] = aoa_benchmark(payload["benchmark"])


def ensure_model_id(model):
    if not isinstance(model, str):
        raise ValueError("expected the full student model ID")
    if not model.strip():
        raise ValueError("expected the full student model ID")


def validate_parallelism(ledger):
    parallelism = ledger["student_parallelism"]
    if type(parallelism) is not int:
        raise ValueError("student_parallelism must be 1 or 2")
    if parallelism not in (1, 2):
        raise ValueError("student_parallelism must be 1 or 2")


def ensure_same_contract(ledger, action, payload):
    """Reject a repeated init that would change the frozen operator contract."""
    if action != "init":
        return
    ensure_same_library(ledger, payload)
    ensure_same_fields(ledger, payload)
    ensure_same_parallelism(ledger, payload)


def ensure_same_library(ledger, payload):
    if payload.get("strategy_library") is None:
        return
    pinned = ledger["strategy_library"]["path"]
    if pinned != str(library_path(payload["strategy_library"])):
        raise ValueError("existing operator strategy library differs")


def ensure_same_fields(ledger, payload):
    differing = [key for key in CONTRACT_FIELDS if ledger.get(key) != payload.get(key)]
    if differing:
        raise ValueError("existing operator contract differs")


def ensure_same_parallelism(ledger, payload):
    if "student_parallelism" not in payload:
        return
    if payload["student_parallelism"] != ledger.get("student_parallelism", 1):
        raise ValueError("existing operator parallelism differs")


def apply_action(control):
    """Run the first handler that accepts this action, in the original order."""
    early = EARLY_HANDLERS.get(control.action)
    if early is not None and early(control) is not UNHANDLED:
        return
    if control.state["action"] == "paused":
        raise ValueError("operator paused")
    late = LATE_HANDLERS.get(control.action)
    if late is None or late(control) is UNHANDLED:
        raise ValueError(
            f"{control.action} is not allowed while {control.state['action']}"
        )


def hold_attempt(control):
    """Take over or release one pending attempt through a teacher hold."""
    if not control.state["pending"]:
        return UNHANDLED
    attempt = control.payload["attempt"]
    if attempt not in control.state["pending_attempts"]:
        raise ValueError("teacher action must identify a current attempt")
    reason = control.payload["reason"].strip()
    if not reason:
        raise ValueError("record the reason for the teacher action")
    ledger = control.ledger
    holds = ledger.setdefault("teacher_holds", {})
    if control.action == "takeover":
        holds[attempt] = reason
        control.retire = [attempt]
    else:
        holds.pop(attempt, None)
    ledger["applications"][-1].setdefault("teacher_actions", []).append(
        dict(
            attempt=attempt,
            action=control.action,
            reason=reason,
            at=utc().isoformat(),
        )
    )
    return None


def resume_round(control):
    """Resume a paused round after the teacher's approval."""
    if control.state["action"] != "paused":
        return UNHANDLED
    control.ledger["status"] = "running"
    return None


def pause_round(control):
    """Pause the round and stop every owned process."""
    control.ledger["status"] = "paused"
    control.retire = None
    return None


def block_round(control):
    """Close the round on an infrastructure block with its evidence."""
    checked(control.root, control.payload["evidence"])
    control.ledger["abort"] = control.payload
    return None


def apply_baselines(control):
    """Freeze the student baseline and Astra runs once."""
    if control.state["action"] != "measure_baselines":
        return UNHANDLED
    for key in ("baseline", "astra"):
        if not control.payload.get(key):
            continue
        if control.ledger.get(key) and control.ledger[key] != control.payload[key]:
            raise ValueError("baseline already frozen")
        control.ledger[key] = control.payload[key]
    return None


def apply_lookup(control):
    """Record a strategy search for the current parent."""
    if control.state["action"] != "select_strategy":
        return UNHANDLED
    ledger = control.ledger
    lookup = strategy_lookup(
        control.payload,
        control.state["accepted_checkpoint"],
        ledger["applications"],
        ledger["strategy_library"],
    )
    if lookup != ledger.get("strategy_lookup"):
        ledger["strategy_lookup"] = lookup
        ledger.pop("strategy_plan", None)
    write(control.path, json.dumps(ledger, indent=2))
    control.result = control.state | {"strategy_lookup": lookup}
    return None


def apply_plan(control):
    """Record the teacher's approved strategy plan for the current parent."""
    if control.state["action"] != "select_strategy":
        return UNHANDLED
    ledger = control.ledger
    plan = strategy_plan(
        ledger.get("strategy_lookup"),
        control.state["accepted_checkpoint"],
        control.payload,
        utc(),
    )
    previous = ledger.get("strategy_plan")
    if not previous or plan != (previous | {"planned_at": plan["planned_at"]}):
        ledger["strategy_plan"] = plan
    write(control.path, json.dumps(ledger, indent=2))
    control.result = control.state | {"strategy_plan": ledger["strategy_plan"]}
    return None


def apply_issue(control):
    """Freeze and issue a new strategy application."""
    if control.state["action"] != "select_strategy":
        return UNHANDLED
    ledger = control.ledger
    if not ledger.get("model"):
        raise ValueError("freeze the full student model ID at init")
    checks = validate_issue(control)
    row = issue_row(control)
    issued_at = utc()
    if issued_at < datetime.fromisoformat(control.state["deadline"]):
        ledger["applications"].append(
            dict(
                row,
                strategy_checks=checks,
                strategy_selection=ledger.pop("strategy_plan"),
                outcome="pending",
                issued_at=issued_at.isoformat(),
            )
        )
        ledger.pop("review", None)
        ledger.pop("strategy_lookup", None)
    return None


def validate_issue(control):
    """Check the frozen cards, incumbent and novelty of a new application."""
    ledger = control.ledger
    key = control.payload["id"]
    if key == "baseline":
        raise ValueError(INVALID_APPLICATION_ID)
    if not key.isascii():
        raise ValueError(INVALID_APPLICATION_ID)
    if not key.replace("-", "").replace("_", "").isalnum():
        raise ValueError(INVALID_APPLICATION_ID)
    checks = validate_preflight(
        control.root, ledger, control.state, control.payload, new_issue=True
    )
    ensure_new_mechanism(ledger, control.state, control.payload)
    ensure_followup(ledger, control.payload)
    return checks


def ensure_new_mechanism(ledger, state, payload):
    """Reject a repeat of a concluded mechanism on the same incumbent."""
    mechanisms = frozenset(card_ids(payload["cards"]))
    for row in ledger["applications"]:
        if row["incumbent"] != state["accepted_checkpoint"]:
            continue
        if frozenset(card_ids(row["cards"])) != mechanisms:
            continue
        if row["outcome"] != "infrastructure":
            raise ValueError(
                "same mechanism on this incumbent already concluded; revise before finish"
            )


def ensure_followup(ledger, payload):
    """A rerun after a failed round must state the changed decision."""
    previous = ledger["applications"][-1] if ledger["applications"] else {}
    failed = previous.get("outcome") == "no_promotion"
    resolved = (
        previous.get("strategy_resolution", {}).get("decision") in RESOLUTION_DECISIONS
    )
    if not failed and not resolved:
        return
    diagnosis = payload.get("followup", {})
    message = "record the previous failure and the changed decision"
    if diagnosis.get("after") != previous["id"]:
        raise ValueError(message)
    if not diagnosis.get("cause"):
        raise ValueError(message)
    if not diagnosis.get("change"):
        raise ValueError(message)


def issue_row(control):
    """Copy the frozen fields of a new application from the payload."""
    payload = control.payload
    row = {key: payload[key] for key in APPLICATION_FIELDS}
    if payload.get("followup"):
        row["followup"] = payload["followup"]
    return row


def apply_diagnose(control):
    """Record one failed attempt while the round is still open."""
    state = control.state
    if not state["pending"]:
        return UNHANDLED
    if state["pending"] != control.payload["id"]:
        return UNHANDLED
    row = control.ledger["applications"][-1]
    entry = diagnose_attempt(control.root, control.ledger, state, row, control.payload)
    if utc() < datetime.fromisoformat(state["deadline"]):
        row.setdefault("diagnoses", []).append(entry)
    return None


def apply_assess(control):
    """Assess one completed attempt against the frozen strategy checks."""
    state = control.state
    if not state["pending"]:
        return UNHANDLED
    if state["pending"] != control.payload["id"]:
        return UNHANDLED
    ledger = control.ledger
    row = ledger["applications"][-1]
    attempt = control.payload["attempt"]
    if attempt not in state["pending_attempts"]:
        raise ValueError("assess must identify an unassessed current attempt")
    if attempt_assessment(row, attempt):
        raise ValueError("assess must identify an unassessed current attempt")
    assessed = assess_candidate(control.root, ledger, state, row, control.payload)
    if utc() < datetime.fromisoformat(state["deadline"]):
        record_assessment(ledger, row, attempt, assessed)
    return None


def record_assessment(ledger, row, attempt, assessed):
    """Keep parallel attempts keyed; single-attempt ledgers keep one assessment."""
    if "student_parallelism" in ledger:
        row.setdefault("assessments", {})[attempt] = assessed
    else:
        row["assessment"] = assessed


def apply_finish(control):
    """Close the pending application with its final outcome."""
    state = control.state
    if not state["pending"]:
        return UNHANDLED
    if state["pending"] != control.payload["id"]:
        return UNHANDLED
    ledger = control.ledger
    row = ledger["applications"][-1].copy()
    if control.payload.get("attempt", row["id"]) not in state["pending_attempts"]:
        raise ValueError("finish must identify a current attempt")
    outcome = control.payload["outcome"]
    if outcome == "infrastructure":
        raise ValueError(
            "keep the strategy pending and retry after infrastructure recovery"
        )
    validate_outcome(control.payload, outcome)
    chosen = control.payload
    winner = state["pending_checkpoint"]
    if outcome == "promoted":
        chosen, selected = select_promoted(ledger, row, state, control.payload)
        row["selected_attempt"] = selected
    elif winner and "student_parallelism" not in ledger:
        raise ValueError("retain the assessed candidate or leave this round open")
    if outcome == "no_promotion":
        validate_no_promotion(control.root, chosen)
    row["strategy_resolution"] = settle_strategy(
        control.root, ledger, state, row, chosen
    )
    row.update({key: chosen[key] for key in FINISH_FIELDS if key in chosen})
    for run_key in ("run", "parent_run"):
        if row.get(run_key):
            report_data(control.root, row[run_key], ledger["operator"])
    finished_at = utc()
    if finished_at < datetime.fromisoformat(state["deadline"]):
        row["finished_at"] = finished_at.isoformat()
        ledger["applications"][-1] = row
        control.retire = state["pending_attempts"]
        drop_holds(ledger, control.retire)
    return None


def validate_outcome(payload, outcome):
    """A finished round needs a final outcome and an observed decision."""
    message = "expected final outcome and observed student decision"
    if not payload["observation"].strip():
        raise ValueError(message)
    if outcome not in ("promoted", "no_promotion"):
        raise ValueError(message)


def select_promoted(ledger, row, state, payload):
    """Resolve the teacher-selected candidate and keep its measured receipt."""
    winner = state["pending_checkpoint"]
    if not winner:
        raise ValueError("assess the paired candidate before promotion")
    choices = {item["attempt"]: item for item in round_assessments(row)}
    selected = payload.get("selected_attempt")
    if selected is None:
        if "student_parallelism" in ledger and len(choices) > 1:
            raise ValueError("teacher must select an assessed attempt")
        selected = winner["attempt"]
    if selected not in choices:
        raise ValueError("teacher must select an assessed attempt")
    if "student_parallelism" not in ledger and selected != winner["attempt"]:
        raise ValueError("select the fastest assessed attempt")
    assessed = choices[selected]
    ensure_same_receipt(payload, assessed)
    merged = payload | {
        key: assessed[key] for key in PROMOTION_FIELDS if key in assessed
    }
    return merged, selected


def ensure_same_receipt(payload, assessed):
    """Promotion must preserve the assessed candidate's original run."""
    for key in PROMOTION_FIELDS:
        if key not in payload:
            continue
        if payload[key] != assessed.get(key):
            raise ValueError(
                "promotion must preserve the assessed candidate's original run"
            )


def validate_no_promotion(root, payload):
    """A declined promotion needs its evidence and a known cause."""
    checked(root, payload["evidence"])
    if payload.get("cause") not in NO_PROMOTION_CAUSES:
        raise ValueError("record why the teacher declined promotion")


def drop_holds(ledger, attempts):
    holds = ledger.get("teacher_holds", {})
    for attempt in attempts:
        holds.pop(attempt, None)


def apply_review(control):
    """Record the remaining-opportunity review between rounds."""
    if control.state["pending"]:
        return UNHANDLED
    control.ledger["review"] = control.payload
    return None


EARLY_HANDLERS = {
    "takeover": hold_attempt,
    "release": hold_attempt,
    "resume": resume_round,
    "pause": pause_round,
    "block": block_round,
}
LATE_HANDLERS = {
    "baselines": apply_baselines,
    "lookup": apply_lookup,
    "plan": apply_plan,
    "issue": apply_issue,
    "diagnose": apply_diagnose,
    "assess": apply_assess,
    "finish": apply_finish,
    "review": apply_review,
}


def worker_status(record):
    """Report a worker as reconciling when its supervision is no longer trusted."""
    worker_state = record.get("status", "ready")
    if worker_state == "launch_reserved":
        return "reconciling"
    if worker_state != "running":
        return worker_state
    if supervision_lost(record):
        return "reconciling"
    return worker_state


def supervision_lost(record):
    pid, ticks = record.get("pid"), record.get("start_ticks")
    if not pid or not ticks:
        return True
    return start_ticks(pid) != ticks


def failure_path(root, attempt):
    return root / f".rollout-failure-{attempt}.json"


def note_rollout_failure(root, attempt, phase, error):
    """Preserve startup errors so the teacher need not wait for the other rollout."""
    marker = failure_path(root, attempt)
    active = (
        root / f".evaluation-{attempt}.json"
        if phase == "evaluation"
        else marker_path(root, attempt)
    )
    with lock(root / ".controller.lock"):
        ledger = json.loads((root / "loop-ledger.json").read_text())
        if (
            ledger.get("closed")
            or attempt not in current_attempt_ids(ledger)
            or held(ledger, attempt)
        ):
            return
        if (
            active.is_file()
            and worker_status(json.loads(active.read_text())) == "running"
        ):
            return
        report = {"phase": phase, "error": str(error)[:300]}
        write(marker, json.dumps(report))


STATE_FIELDS = (
    "action",
    "pending",
    "accepted_checkpoint",
    "accepted_score",
    "strategy_status",
    "pending_checkpoint",
    "deadline",
    "reasons",
    "applications_used",
)
ATTEMPT_FIELDS = (
    "student_slot",
    "session_id",
    "exit_code",
    "trace",
    "source_manifest",
    "trace_path",
)
CANDIDATE_FIELDS = ("attempt", "score", "misses", "run", "build")
SUMMARY_FIELDS = ("score", "misses", "run", "build")


def teacher_view(root, ledger, state):
    """Return evidence locations and current decisions without opening the raw traces."""
    view = {key: state[key] for key in STATE_FIELDS}
    pending = state.get("pending_attempts", [])
    view["attempts"] = [attempt_view(root, ledger, attempt) for attempt in pending]
    if state["pending"]:
        view["assessed_candidates"] = [
            {key: item[key] for key in CANDIDATE_FIELDS}
            for item in round_assessments(ledger["applications"][-1])
        ]
        view["diagnoses"] = state["pending_diagnoses"]
    return view


def attempt_view(root, ledger, attempt):
    """Describe one pending attempt from its receipts, without reading traces."""
    marker = marker_path(root, attempt)
    record = json.loads(marker.read_text()) if marker.is_file() else {}
    item = {"attempt": attempt, "worker": worker_status(record)}
    failed = failure_path(root, attempt)
    if failed.is_file():
        item["failure"] = json.loads(failed.read_text())
    item.update({key: record[key] for key in ATTEMPT_FIELDS if key in record})
    if held(ledger, attempt):
        item["hold"] = ledger["teacher_holds"][attempt]
    add_evaluation(root, item, record, marker, attempt)
    assessment = attempt_assessment(ledger["applications"][-1], attempt)
    if assessment:
        item["assessment"] = {key: assessment[key] for key in SUMMARY_FIELDS}
    return item


def add_evaluation(root, item, record, marker, attempt):
    """Attach the evaluation progress when it belongs to this student record."""
    evaluation = root / f".evaluation-{attempt}.json"
    if not evaluation.is_file():
        return
    progress = json.loads(evaluation.read_text())
    if not record:
        return
    if progress.get("student", {}).get("sha256") != digest(marker):
        return
    item["evaluation"] = pick(progress, ("exit_code", "log")) | {
        "status": worker_status(progress)
    }


def pick(source, keys):
    """Copy the keys that the source actually carries."""
    return {key: source[key] for key in keys if key in source}


def watch_teacher(root, payload):
    """Wait on receipt changes in the controller process, without reading student logs."""
    after = payload.get("after")
    timeout = payload.get("timeout_seconds")
    end = None if timeout is None else time.monotonic() + max(0, float(timeout))
    signature = None
    while True:
        observed = receipt_signature(root)
        ledger = json.loads((root / "loop-ledger.json").read_text())
        if changed_at_deadline(observed, signature, ledger):
            snapshot = change(root, "teacher")
            signature = observed
            cursor = snapshot_cursor(snapshot)
            if cursor != after or snapshot["action"] == "close_and_report":
                return snapshot | {"cursor": cursor, "changed": cursor != after}
        if end is not None and time.monotonic() >= end:
            return {"cursor": after, "changed": False}
        time.sleep(0.25)


def changed_at_deadline(observed, signature, ledger):
    """Wake on any receipt change, or once an open round reached its deadline."""
    if observed != signature:
        return True
    if utc() >= deadline_for(ledger):
        return not ledger.get("closed")
    return False


def receipt_signature(root):
    """Stamp the receipts the teacher waits on, ignoring vanished files."""
    files = [
        root / "loop-ledger.json",
        *root.glob(".student-*.json"),
        *root.glob(".evaluation-*.json"),
        *root.glob(".rollout-failure-*.json"),
    ]
    observed = {}
    for path in files:
        stamp = receipt_stamp(path)
        if stamp is None:
            continue
        observed[path.name] = stamp
    return observed


def receipt_stamp(path):
    """Stamp one receipt with its modification time and worker state."""
    try:
        stamp = path.stat().st_mtime_ns
        # A crashed wrapper can leave a running receipt whose mtime never changes.
        watched = path.name.startswith((".student-", ".evaluation-"))
        live = worker_status(json.loads(path.read_text())) if watched else None
        return stamp, live
    except FileNotFoundError:
        return None


NOISY_ATTEMPT_KEYS = ("trace_path", "student_slot", "session_id", "worker")
ACTIVE_WORKERS = frozenset({"ready", "launch_reserved", "running"})


def snapshot_cursor(snapshot):
    """Hash the visible progress so routine launches keep the teacher asleep."""
    stable = snapshot | {
        "attempts": [stable_attempt(item) for item in snapshot["attempts"]]
    }
    return hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()


def stable_attempt(item):
    """Hide routine launch details so only visible progress changes the cursor."""
    stable = {
        key: value for key, value in item.items() if key not in NOISY_ATTEMPT_KEYS
    }
    if "evaluation" in item and item["evaluation"]["status"] == "running":
        stable.pop("evaluation")
    stable["worker"] = active_worker(item["worker"])
    return stable


def active_worker(worker):
    """Treat the routine launch states as one active state."""
    if worker in ACTIVE_WORKERS:
        return "active"
    return worker


def _flock_nonblocking(slot):
    try:
        fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def _try_acquire_slot(slots, mode):
    for number in range(2):
        with (slots / f"slot-{number}").open(mode) as slot:
            if not _flock_nonblocking(slot):
                continue
            yield slot
            return
    yield None


@contextmanager
def acquire_student_slot(root, attempt, slots, mode, wait):
    logged = False
    while True:
        ledger = json.loads((root / "loop-ledger.json").read_text())
        if student_slot_blocked(ledger, attempt):
            yield None
            return
        with _try_acquire_slot(slots, mode) as slot:
            if slot is not None:
                yield slot
                return
        if not wait:
            raise BlockingIOError(f"both student slots occupied in {slots}")
        if not logged:
            PROGRESS_LOG.info(f"Waiting for a student slot in {slots}")
            logged = True
        time.sleep(0.2)


def student_slot_blocked(ledger, attempt):
    """Stop queueing when the ledger closed, paused or retired this attempt."""
    if ledger.get("closed"):
        return True
    if ledger.get("status") == "paused":
        return True
    if utc() >= deadline_for(ledger):
        return True
    if held(ledger, attempt):
        return True
    return attempt not in current_attempt_ids(ledger)


class StudentLaunch(NamedTuple):
    """The command, board slot, attempt lock and queue time for one launch."""

    command: list
    slot: object
    own: object
    queued_at: float


def student(root, application, command, slots=None, *, wait=False):
    """Keep the acquired board slot through launch, execution and descendant cleanup."""
    if not command:
        raise ValueError("expected the isolated student launcher argv")
    owned_path = attempt_lock_path(root, application)
    ledger = json.loads((root / "loop-ledger.json").read_text())
    ensure_eligible(ledger, application)
    slots, slot_mode = choose_slots(ledger, slots)
    queued_at = time.monotonic()
    with lock(owned_path, False) as own:
        with acquire_student_slot(root, application, slots, slot_mode, wait) as slot:
            if slot is None:
                return change(root, "state")
            launch = StudentLaunch(command, slot, own, queued_at)
            return run_student(root, application, launch)


def ensure_eligible(ledger, application):
    if ledger.get("closed"):
        return
    if application in current_attempt_ids(ledger):
        return
    raise ValueError(APPLICATION_NOT_ELIGIBLE)


def choose_slots(ledger, slots):
    """Resolve the shared board locks or the isolated fixtures' own locks."""
    if slots is None:
        board = (ledger.get("device") or {}).get("board")
        return student_slots(board=board, prepare=os.geteuid() == 0), "r"
    # The isolated CPU fixtures use their own locks.
    slots.mkdir(mode=0o700, exist_ok=True)
    return slots, "a"


def run_student(root, application, launch):
    """Reserve the launch under the controller lock, then wait outside it."""
    marker = marker_path(root, application)
    with lock(root / ".controller.lock"):
        early, proc, record = reserve_launch(root, application, launch)
        if early is not None:
            return early
    return await_student(root, marker, proc, record)


def reserve_launch(root, application, launch):
    """Return an early result, or the reserved process with its record."""
    ledger = json.loads((root / "loop-ledger.json").read_text())
    state = status(root, ledger)
    if state["action"] == "close_and_report":
        return deliver_if_closed(root, ledger, state), None, None
    ensure_launch_allowed(ledger, state, application)
    marker = marker_path(root, application)
    if marker.exists():
        return reconcile_record(marker), None, None
    row = ledger["applications"][-1]
    record = launch_record(root, ledger, row, application)
    failure_path(root, application).unlink(missing_ok=True)
    freeze_student_inputs(root, ledger, row, record)
    proc = spawn_student(root, application, record, launch, student_seconds(state))
    return None, proc, record


def ensure_launch_allowed(ledger, state, application):
    """Reject a launch that the current round no longer permits."""
    if state["action"] != "resume_current":
        raise ValueError(APPLICATION_NOT_ELIGIBLE)
    if application not in state["pending_attempts"]:
        raise ValueError(APPLICATION_NOT_ELIGIBLE)
    if held(ledger, application):
        raise ValueError(APPLICATION_NOT_ELIGIBLE)
    if attempt_assessment(ledger["applications"][-1], application):
        raise ValueError(APPLICATION_NOT_ELIGIBLE)
    if not state["seconds_left"]:
        raise ValueError(APPLICATION_NOT_ELIGIBLE)


def reconcile_record(marker):
    """Return the existing launch record, flagged for artifact reconciliation."""
    previous = json.loads(marker.read_text())
    if previous["status"] in ("running", "launch_reserved"):
        previous["status"] = "reconcile_artifacts"
    return previous


def freeze_student_inputs(root, ledger, row, record):
    """Keep the task and prompt hashes so replays reuse the same inputs."""
    if "student_inputs" in row:
        return
    row["student_inputs"] = {
        field: record[field]["sha256"] for field in ("task", "prompt")
    }
    write(root / "loop-ledger.json", json.dumps(ledger, indent=2))


def spawn_student(root, application, record, launch, seconds):
    """Persist the launch intent before starting the supervised student."""
    launch_id = uuid4().hex
    work = root / "student" / application
    trace = work / f"events-{launch_id}.jsonl"
    manifest = work / f"source-{launch_id}.json"
    marker = marker_path(root, application)
    record.update(
        status="launch_reserved",
        trace_path=str(trace),
        source_manifest_path=str(manifest),
        student_slot=str(launch.slot.name),
        student_queue_seconds=time.monotonic() - launch.queued_at,
    )
    # Intent is durable before spawn. The controller owns the raw stdout capture.
    write(marker, json.dumps(record))
    argv = student_argv(seconds, launch.command)
    env = student_env(root, record, application, manifest)
    with trace.open("xb") as output:
        proc = subprocess.Popen(
            argv,
            start_new_session=True,
            stdout=output,
            pass_fds=(launch.own.fileno(), launch.slot.fileno()),
            env=env,
        )
    record.update(
        status="running",
        pid=proc.pid,
        start_ticks=start_ticks(proc.pid),
        supervised=True,
    )
    write(marker, json.dumps(record))
    return proc


def student_argv(seconds, command):
    """Run the same interpreter through the owned-process supervisor."""
    return [
        sys.executable,
        str(Path(__file__).resolve().with_name("owned_process.py")),
        str(seconds),
        str(os.getpid()),
        *command,
    ]


def student_env(root, record, application, manifest):
    """Expose only the frozen inputs the student launcher may read."""
    return dict(
        os.environ,
        RSI_STUDENT_MODEL=record["model"],
        RSI_STUDENT_ATTEMPT=application,
        RSI_STUDENT_SESSION=record["resume_session"],
        RSI_STUDENT_TASK=str(checked(root, record["task"]).resolve()),
        RSI_STUDENT_PROMPT=str(checked(root, record["prompt"]).resolve()),
        RSI_STUDENT_PARENT_ARCHIVE=str(
            checked(root, record["parent_archive"]).resolve()
        ),
        RSI_STUDENT_SOURCE_MANIFEST=str(manifest),
    )


def await_student(root, marker, proc, record):
    """Record the exit, capture the artifacts and flag session reuse."""
    code = proc.wait()
    record.update(status="exited", exit_code=code if code >= 0 else 128 - code)
    capture_student_files(record)
    session = record.get("session_id")
    with lock(root / ".controller.lock"):
        if session and session_mismatch(root, marker, record):
            record["status"] = "session_mismatch"
        write(marker, json.dumps(record))
    return record


EVALUATION_COMMAND_ERROR = "evaluation needs a nonempty list of arguments"
EVALUATION_HELD_ERROR = "student evaluation held or retired"


def evaluate_student(root, attempt, command, *, expected=None):
    """Run an approved build/measurement command under the targeted teacher hold."""
    validate_command(command)
    with lock(attempt_lock_path(root, attempt), False) as own:
        with lock(root / ".controller.lock"):
            early, proc, record = reserve_evaluation(
                root, attempt, command, expected, own
            )
            if early is not None:
                return early
        return finish_evaluation(root, proc, record)


def validate_command(command):
    if not isinstance(command, list):
        raise ValueError(EVALUATION_COMMAND_ERROR)
    if not command:
        raise ValueError(EVALUATION_COMMAND_ERROR)
    if not all(isinstance(arg, str) for arg in command):
        raise ValueError(EVALUATION_COMMAND_ERROR)


def reserve_evaluation(root, attempt, command, expected, own):
    """Start the evaluation process and return its marker record."""
    ledger = json.loads((root / "loop-ledger.json").read_text())
    state = status(root, ledger)
    if state["action"] == "close_and_report":
        return deliver_if_closed(root, ledger, state), None, None
    ensure_evaluation_allowed(ledger, state, attempt)
    source, student_record = attempt_receipt(root, attempt)
    if expected is not None and student_record != expected:
        raise ValueError("student changed before evaluation")
    manifest = checked(root, student_record["source_manifest"])
    failure_path(root, attempt).unlink(missing_ok=True)
    marker = root / f".evaluation-{attempt}.json"
    log = root / "student" / attempt / f"evaluation-{uuid4().hex}.log"
    env = evaluation_env(root, attempt, manifest)
    proc = spawn_evaluation(command, own, log, env, student_seconds(state))
    record = dict(
        attempt=attempt,
        status="running",
        pid=proc.pid,
        start_ticks=start_ticks(proc.pid),
        supervised=True,
        student=source,
        log=str(log),
    )
    write(marker, json.dumps(record))
    return None, proc, record


def ensure_evaluation_allowed(ledger, state, attempt):
    """Reject an evaluation the current round no longer permits."""
    if state["action"] != "resume_current":
        raise ValueError(EVALUATION_HELD_ERROR)
    if attempt not in state["pending_attempts"]:
        raise ValueError(EVALUATION_HELD_ERROR)
    if held(ledger, attempt):
        raise ValueError(EVALUATION_HELD_ERROR)


def evaluation_env(root, attempt, manifest):
    return dict(
        os.environ,
        RSI_EVALUATION_ATTEMPT=attempt,
        RSI_EVALUATION_ROOT=str(root.resolve()),
        RSI_EVALUATION_SOURCE_MANIFEST=str(manifest.resolve()),
    )


def spawn_evaluation(command, own, log, env, seconds):
    """Start the evaluation under the same owned-process supervisor."""
    argv = [
        sys.executable,
        str(Path(__file__).resolve().with_name("owned_process.py")),
        str(seconds),
        str(os.getpid()),
        *command,
    ]
    with log.open("xb") as output:
        return subprocess.Popen(
            argv,
            start_new_session=True,
            stdout=output,
            stderr=subprocess.STDOUT,
            pass_fds=(own.fileno(),),
            env=env,
        )


def finish_evaluation(root, proc, record):
    """Wait for the evaluation and keep only its published summary."""
    code = proc.wait()
    record.update(status="exited", exit_code=code if code >= 0 else 128 - code)
    marker = root / f".evaluation-{record['attempt']}.json"
    with lock(root / ".controller.lock"):
        write(marker, json.dumps(record))
    return {key: record[key] for key in ("status", "exit_code", "log")}


ROLLOUT_FIELDS = (
    "attempt",
    "status",
    "exit_code",
    "session_id",
    "student_slot",
    "trace",
    "source_manifest",
    "action",
)


def students(root, launches, slots=None, *, wait=True):
    """Start the teacher-selected independent attempts without sharing their workspaces."""
    ledger = json.loads((root / "loop-ledger.json").read_text())
    tasks = plan_launches(launches, current_attempt_ids(ledger))
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = {
            attempt: pool.submit(
                launch_student, root, attempt, config, slots, wait=wait
            )
            for attempt, config in tasks.items()
        }
        return {attempt: future.result() for attempt, future in futures.items()}


def plan_launches(launches, current):
    """Validate the launcher arguments of every requested attempt."""
    message = "provide launcher arguments for current attempts"
    if not isinstance(launches, dict):
        raise ValueError(message)
    if not launches:
        raise ValueError(message)
    if not launches.keys() <= set(current):
        raise ValueError(message)
    tasks = {}
    for attempt, request in launches.items():
        config = request if isinstance(request, dict) else {"launch": request}
        ensure_launch_config(config)
        tasks[attempt] = config
    return tasks


def ensure_launch_config(config):
    message = "each rollout needs launch and may name an evaluation command"
    if "launch" not in config:
        raise ValueError(message)
    if set(config) - {"launch", "evaluate"}:
        raise ValueError(message)
    for argv in config.values():
        ensure_argv(argv)


def ensure_argv(argv):
    message = "rollout commands need nonempty argument lists"
    if not isinstance(argv, list):
        raise ValueError(message)
    if not argv:
        raise ValueError(message)
    if not all(isinstance(arg, str) for arg in argv):
        raise ValueError(message)


def launch_student(root, attempt, config, slots, *, wait):
    """Run one rollout and report any startup failure to the teacher."""
    try:
        result = student(root, attempt, config["launch"], slots, wait=wait)
    except (OSError, ValueError) as error:
        note_rollout_failure(root, attempt, "launch", error)
        return {"attempt": attempt, "error": str(error)}
    summary = pick(result, ROLLOUT_FIELDS)
    if config.get("evaluate") and launcher_finished(result):
        summary["evaluation"] = evaluate_rollout(root, attempt, config, result)
    return summary


def launcher_finished(result):
    """Say whether the launcher produced a receipt worth evaluating."""
    if result.get("status") != "exited":
        return False
    if not result.get("source_manifest"):
        return False
    return bool(result.get("session_id"))


def evaluate_rollout(root, attempt, config, result):
    """Evaluate a finished rollout, reporting a failure as evidence."""
    try:
        return evaluate_student(root, attempt, config["evaluate"], expected=result)
    except (OSError, ValueError) as error:
        note_rollout_failure(root, attempt, "evaluation", error)
        return {"error": str(error)}


def session_mismatch(root, marker, record):
    session = record["session_id"]
    if record["resume_session"] and session != record["resume_session"]:
        return True
    history = (*root.glob(".student-*.json"), *(root / "attempts").glob("*.json"))
    for path in history:
        if path == marker:
            continue
        old = json.loads(path.read_text())
        if old.get("session_id") == session and (
            not record["resume_session"] or old["attempt"] != record["attempt"]
        ):
            return True
    return False


def capture_student_files(record):
    trace = Path(record["trace_path"])
    if trace.is_file():
        record["trace"] = reference(trace)
        sessions = session_ids(trace)
        if len(sessions) == 1:
            record["session_id"] = next(iter(sessions))
    manifest = Path(record["source_manifest_path"])
    if manifest.is_file():
        record["source_manifest"] = reference(manifest)


def stop_attempts(root, attempts=None):
    for kind in ("device", "evaluation", "student"):
        cancel_owned(root, kind, attempts)


def _cancel_record(record):
    pid = record.get("pid")
    if not (
        pid and record.get("start_ticks") and record["start_ticks"] == start_ticks(pid)
    ):
        return
    try:
        if record.get("supervised"):
            os.kill(pid, signal.SIGTERM)
        else:
            os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def cancel_owned(root, kind, attempts=None):
    for marker in root.glob(f".{kind}-*.json"):
        record = json.loads(marker.read_text())
        if attempts is not None and record.get("attempt") not in attempts:
            continue
        _cancel_record(record)


REVISION_FIELDS = (
    "attempt",
    "breakpoint",
    "change",
    "expected_action",
    "evidence",
    "run",
)
REVISION_CARDS_ERROR = "revision needs new frozen bytes for the same ordered card IDs"
PRESERVE_RUN_ERROR = "revision must preserve the assessed candidate's original run"


def revise(root, payload):
    """Freeze a new card version inside the pending strategy application."""
    with lock(root / ".controller.lock"):
        path = root / "loop-ledger.json"
        ledger = json.loads(path.read_text())
        state = status(root, ledger)
        if state["action"] == "close_and_report":
            return deliver_if_closed(root, ledger, state)
        ensure_revisable(state, payload)
        row = ledger["applications"][-1]
        validate_revision(root, ledger, state, row, payload)
        revised_at = utc()
        if revised_at >= datetime.fromisoformat(state["deadline"]):
            return deliver_if_closed(root, ledger, status(root, ledger))
        previous = revision_record(row, payload)
        retiring = state["pending_attempts"]
        drop_holds(ledger, retiring)
        row["revisions"].append(
            dict(
                previous,
                attempts=retiring,
                cards=row["cards"],
                preflight=row["preflight"],
                revised_at=revised_at.isoformat(),
            )
        )
        row.update(cards=payload["cards"], preflight=payload["preflight"])
        state = status(root, ledger)
        write(path, json.dumps(ledger, indent=2))
        stop_attempts(root, retiring)
        return deliver_if_closed(root, ledger, state)


def ensure_revisable(state, payload):
    """A revision must target the open version of the current application."""
    message = "revision must identify the current pending attempt"
    if state["action"] != "resume_current":
        raise ValueError(message)
    if state["pending"] != payload["id"]:
        raise ValueError(message)
    if payload["attempt"] not in state["pending_attempts"]:
        raise ValueError(message)


def validate_revision(root, ledger, state, row, payload):
    """Check the new card bytes and the unchanged frozen strategy checks."""
    cards = payload["cards"]
    revisions = row.setdefault("revisions", [])
    if card_ids(cards) != card_ids(row["cards"]):
        raise ValueError(REVISION_CARDS_ERROR)
    if cards == row["cards"]:
        raise ValueError(REVISION_CARDS_ERROR)
    if any(cards == prior["cards"] for prior in revisions):
        raise ValueError(REVISION_CARDS_ERROR)
    for field in ("breakpoint", "change", "expected_action"):
        if not payload[field].strip():
            raise ValueError(f"record the revision {field}")
    checked(root, payload["evidence"])
    previous_trial = json.loads(checked(root, row["preflight"]).read_text())
    for card in previous_trial["frozen_files"]:
        checked(root, card)
    if payload.get("run"):
        report_data(root, payload["run"], ledger["operator"])
    checks = validate_preflight(
        root,
        ledger,
        state,
        row | {"cards": cards, "preflight": payload["preflight"]},
    )
    if checks != row["strategy_checks"]:
        raise ValueError("a revision must preserve the frozen strategy checks")


def revision_record(row, payload):
    """Move the superseded assessment and run references into the revision."""
    previous = {key: payload[key] for key in REVISION_FIELDS if key in payload}
    if row.get("assessment"):
        assessment = row.pop("assessment")
        ensure_same_run(payload, assessment)
        previous.update(assessment=assessment, run=assessment["run"])
    if row.get("assessments"):
        selected = attempt_assessment(row, payload["attempt"])
        if selected:
            ensure_same_run(payload, selected)
        previous["assessments"] = row.pop("assessments")
        if selected:
            previous.setdefault("run", selected["run"])
    return previous


def ensure_same_run(payload, assessed):
    if "run" not in payload:
        return
    if payload["run"] != assessed["run"]:
        raise ValueError(PRESERVE_RUN_ERROR)


def retry(root, payload):
    attempt = payload["id"]
    with lock(attempt_lock_path(root, attempt), False), lock(root / ".controller.lock"):
        ledger = json.loads((root / "loop-ledger.json").read_text())
        d = status(root, ledger)
        if d["action"] == "close_and_report":
            return deliver_if_closed(root, ledger, d)
        if d["action"] != "resume_current" or attempt not in d["pending_attempts"]:
            raise ValueError("no matching pending attempt")
        if attempt_assessment(ledger["applications"][-1], attempt):
            raise ValueError(
                "attempt already assessed; revise or finish the strategy round"
            )
        checked(root, payload["reconciliation"])
        kind = payload.get("kind")
        if kind not in {"resume", "guided", "restart"}:
            raise ValueError("retry needs kind resume, guided, or restart")
        marker = marker_path(root, attempt)
        record = json.loads(marker.read_text())
        pid = record.get("pid")
        if (
            pid
            and record.get("start_ticks")
            and start_ticks(pid) == record["start_ticks"]
        ):
            raise ValueError("owned supervisor still running")
        if "trace" not in record:
            capture_student_files(record)
        if kind in {"resume", "guided"} and not record.get("session_id"):
            raise ValueError("resuming needs the original OpenCode session")
        record["reconciliation"] = payload["reconciliation"]
        old = root / "attempts"
        old.mkdir(exist_ok=True)
        archived = old / f"{attempt}-{uuid4().hex}.json"
        write(archived, json.dumps(record))
        retry_file = root / "student" / attempt / "retry.json"
        write(retry_file, json.dumps({"kind": kind, "previous": reference(archived)}))
        marker.unlink()
        return d


ACTIONS = (
    "pin",
    "prepare-student-slots",
    "init",
    "state",
    "pause",
    "resume",
    "baselines",
    "lookup",
    "plan",
    "issue",
    "revise",
    "assess",
    "diagnose",
    "finish",
    "review",
    "student",
    "students",
    "teacher",
    "wait-teacher",
    "evaluate-attempt",
    "takeover",
    "release",
    "retry",
    "block",
)


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("root", type=Path, nargs="?")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser.parse_args()


def main():
    a = parse_arguments()
    if a.action == "pin":
        RESULT_LOG.info(skill_hash())
        return
    if a.action == "prepare-student-slots":
        board = int(str(a.root)) if a.root is not None else None
        RESULT_LOG.info(student_slots(board=board, prepare=True))
        return
    root = a.root.resolve()
    if a.action == "student":
        RESULT_LOG.info(json.dumps(run_student_command(root, a.args)))
        return
    result = dispatch_command(root, a.action, a.args)
    RESULT_LOG.info(json.dumps(result, ensure_ascii=False))


def run_student_command(root, arguments):
    """Launch one attempt, honoring the optional --wait flag and separator."""
    wait = arguments[:1] == ["--wait"]
    rest = arguments[1:] if wait else arguments
    command = rest[1:]
    if command[:1] == ["--"]:
        command = command[1:]
    return student(root, rest[0], command, wait=wait)


def dispatch_command(root, action, arguments):
    """Load the payload file once and route the requested action."""
    payload = json.loads(Path(arguments[0]).read_text()) if arguments else None
    if action == "students":
        return students(root, payload)
    if action == "wait-teacher":
        return watch_teacher(root, payload or {})
    if action == "evaluate-attempt":
        return evaluate_student(root, payload["attempt"], payload["command"])
    if action == "retry":
        return retry(root, payload)
    if action == "revise":
        return revise(root, payload)
    return change(root, action, payload)


if __name__ == "__main__":
    configure_logging()
    try:
        main()
    except BlockingIOError as error:
        PROGRESS_LOG.error(error)
        sys.exit(75)
