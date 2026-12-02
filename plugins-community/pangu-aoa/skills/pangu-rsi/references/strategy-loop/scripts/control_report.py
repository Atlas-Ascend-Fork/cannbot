# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Report rendering and atomic writes for the strategy-loop controller."""

import json
import os
import shutil
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from evidence import checked, digest, measurement, report_data
from loop_decision import MAX_CARDS, round_assessments


def utc():
    return datetime.now(UTC)


def write(path, text):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def report_head(root, ledger, state):
    """Describe the closed round from the pinned start to its stop reasons."""
    link = report_archive(root, ledger, state)
    lines = [
        f"# {ledger['operator']} 结训报告",
        "",
        f"开始 {ledger['started_at']}，结束 {state['closed_at']}，"
        f"停止原因 {', '.join(state['reasons'])}。",
        f"学生目标 {ledger.get('target') or '未另设'}，应用名额 "
        f"{state['applications_used']}/{MAX_CARDS}，"
        f"连续增幅低于 1% {state['low_gain_streak']}。",
        f"盘古最佳 {state['accepted_checkpoint']}，全量加速比 {state['accepted_score']}。{link}",
        "",
    ]
    add_contract_notes(lines, ledger, state)
    return lines


def add_contract_notes(lines, ledger, state):
    """Append the benchmark protocol and the contract target verdict."""
    benchmark = ledger.get("benchmark")
    if benchmark:
        lines.append(
            f"评测协议 {benchmark['mode']}，评测提交 {benchmark['revision']}。"
        )
    if ledger.get("target") is None:
        return
    if "target_reached" not in state:
        return
    lines.append(f"合同目标{'达成' if state['target_reached'] else '未达成'}。")


def report_archive(root, ledger, state):
    """Copy the accepted source archive into exports and describe it."""
    if not state["source_archive"]:
        return "无已验收源码"
    accepted = state["accepted_checkpoint"]
    row = accepted_row(ledger, accepted)
    if state.get("accepted_attempt"):
        row = next(
            item
            for item in round_assessments(row)
            if item["attempt"] == state["accepted_attempt"]
        )
    receipt = json.loads(checked(root, row["build"]).read_text())
    source = checked(root, receipt["archive"])
    name = Path(ledger["operator"]).name
    out = root / "exports" / f"{name}-pangu-{accepted}.zip"
    out.parent.mkdir(exist_ok=True)
    copy_archive(source, out, receipt["archive"]["sha256"])
    return f"[源码 ZIP]({out.relative_to(root)}) · SHA-256 {digest(out)}"


def copy_archive(source, out, sha256):
    """Republish the archive atomically unless the export already matches."""
    if out.exists() and digest(out) == sha256:
        return
    with source.open("rb") as stream:
        with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
            shutil.copyfileobj(stream, tmp)
    os.replace(tmp.name, out)


def accepted_row(ledger, accepted):
    """Find the ledger row that owns an accepted checkpoint."""
    if accepted == "baseline":
        return ledger["baseline"]
    return next(item for item in ledger["applications"] if item["id"] == accepted)


def report_inputs(root, ledger, state):
    """Report the measured start points and the gain over the student baseline."""
    lines = []
    baseline = (ledger.get("baseline") or {}).get("run")
    for name, run in [("学生基线", baseline), ("Astra", ledger.get("astra"))]:
        if run:
            score, cases, *_ = measurement(root, run, ledger["operator"])
            lines.append(f"{name} {score}×，{len(cases)} 例。[验收回执]({run['path']})")
    start_score = state["baseline_score"]
    if start_score:
        gain = Decimal(state["accepted_score"]) / Decimal(start_score) - 1
        lines.append(
            f"相对学生起点提升 {100 * gain:.2f}%，用时 {state['elapsed_seconds']} 秒。"
        )
    return lines


REPORT_LINKS = (
    ("教师同父版预验", "preflight"),
    ("主战场与选策依据", "main_front"),
    ("决策证据", "evidence"),
    ("同版波动证据", "noise"),
    ("反序复验", "reverse"),
)
REPORT_RUNS = (("同卡当前最佳", "parent_run"), ("独立候选", "run"))
DIAGNOSIS_GRADES = {
    "redo": "性能不合格，需重做",
    "review": "中间档，需归因",
    "pass": "增幅达标，仍有其他未达判据",
}


def report_application(root, ledger, row):
    """Describe one strategy application in report order."""
    lines = [
        "",
        f"## {row['id']}",
        "",
        f"{row['issued_at']} 至 {row.get('finished_at', '截止时在途')}。",
        f"{', '.join(row['cards'])} · {row['outcome']} · {row.get('cause', '')}。",
        row.get("selection", ""),
        row.get("observation", ""),
    ]
    lines += report_selection(row)
    lines += report_evidence(row)
    lines += report_preflight(root, ledger, row)
    lines += report_revisions(row)
    lines += report_diagnoses(row)
    lines += report_teacher_actions(row)
    assessments = round_assessments(row)
    lines += report_assessments(assessments)
    lines += report_resolution(row)
    lines += report_outcome(root, ledger, row, assessments)
    return lines


def report_selection(row):
    """Describe the strategy search and the teacher's choices."""
    selection = row.get("strategy_selection")
    if not selection:
        return []
    lines = [
        f"策略组 {selection['group']}。检索 {selection['symptom']}，"
        f"执行动作 {selection['execution_change']}。"
    ]
    for card_id, choice in selection["choices"].items():
        lines.append(f"- {card_id} · {choice['action']}。{choice['reason']}")
        for other, difference in choice.get("comparisons", {}).items():
            lines.append(f"  - 比较 {other}。{difference}")
    return lines


def report_evidence(row):
    """Point at the round evidence and the follow-up decision, if any."""
    lines = []
    for label, key in REPORT_LINKS:
        if row.get(key):
            lines.append(f"[{label}]({row[key]['path']})")
    follow = row.get("followup")
    if follow:
        lines.append(
            f"承接 {follow['after']}：{follow['cause']}。本轮调整 {follow['change']}。"
        )
    return lines


def report_preflight(root, ledger, row):
    """Report the teacher's private preflight pair for this application."""
    trial = json.loads(checked(root, row["preflight"]).read_text())
    before = measurement(root, trial["parent_run"], ledger["operator"])
    after = measurement(root, trial["teacher_run"], ledger["operator"])
    return [f"教师预验 {before.score}× → {after.score}×。{trial['decision']}"]


def report_revisions(row):
    """Report every frozen card revision inside this application."""
    lines = []
    for attempt in row.get("revisions", []):
        lines += [
            "",
            f"- {attempt['attempt']} 使用 {', '.join(attempt['cards'])}，于 {attempt['revised_at']} 修订。",
            f"  首个断点为 {attempt['breakpoint']}。本次调整为 {attempt['change']}。"
            f"预期学生动作是 {attempt['expected_action']}。",
            f"  [轨迹与诊断]({attempt['evidence']['path']}) · [该版教师预验]({attempt['preflight']['path']})",
        ]
        run = attempt.get("run")
        if run:
            lines.append(f"  [该尝试正式回执]({run['path']})")
    return lines


def report_diagnoses(row):
    """Report the no-result and performance diagnoses of this application."""
    lines = []
    for item in row.get("diagnoses", []):
        lines.append(
            f"- {item['attempt']} · {diagnosis_label(item)}。{item['breakpoint']}。"
            f"复验动作 {item['next_action']}。[诊断证据]({item['evidence']['path']})"
        )
        if item.get("attribution"):
            lines.append(f"  归因 {item['attribution']}。{item['attribution_basis']}。")
    return lines


def diagnosis_label(item):
    """Name the recorded diagnosis grade."""
    if item["kind"] != "performance":
        return "无有效全量结果"
    return DIAGNOSIS_GRADES[item["grade"]]


def report_teacher_actions(row):
    """Report the teacher's holds, releases and takeovers."""
    return [
        f"- {action['attempt']} · 教师 {action['action']}。{action['reason']}。"
        for action in row.get("teacher_actions", [])
    ]


def report_assessments(assessments):
    """Report each assessed candidate with its strategy misses."""
    lines = []
    for assessment in assessments:
        status_label = "通过" if not assessment["misses"] else "待复验"
        lines.append(
            f"- {assessment['attempt']} 全量 {assessment['score']}×。"
            f"策略判据 {status_label}。"
            f"[学生会话回执]({assessment['student']['path']}) · "
            f"[正式回执]({assessment['run']['path']}) · "
            f"[机制和命中证据]({assessment['strategy_evidence']['path']})"
        )
        performance = assessment.get("performance")
        if performance:
            captured = Decimal(performance["teacher_gain_fraction"]) * 100
            lines.append(f"  全量增幅达到教师预验增幅的 {captured:.2f}%。")
        lines.extend(f"  - {item}" for item in assessment["misses"])
    return lines


def report_resolution(row):
    """Report how the strategy checks were settled."""
    resolution = row.get("strategy_resolution")
    if not resolution:
        return []
    if resolution["decision"] == "verified":
        return [f"策略判据通过于 {resolution['attempt']}。"]
    return [
        f"策略未验证 · {resolution['decision']}。断点 {resolution['breakpoint']}。"
        f"{resolution['reason']}。[结案证据]({resolution['evidence']['path']})"
    ]


def report_outcome(root, ledger, row, assessments):
    """Report the selected candidate and the promoted or missing full runs."""
    lines = []
    if row.get("selected_attempt"):
        lines.append(f"教师选择晋升 {row['selected_attempt']} 的候选。")
    for label, key in REPORT_RUNS:
        if row.get(key):
            lines += report_run(root, ledger, label, row[key])
    if row["outcome"] == "promoted":
        lines.append(promoted_gain(root, ledger, row))
    elif no_full_run(row, assessments):
        lines.append("本轮未记录学生正式成绩。")
    return lines


def report_run(root, ledger, label, ref):
    """Report the correctness count and score of one full run."""
    _, _, _, op = report_data(root, ref, ledger["operator"])
    return [
        f"{label} 正确 {op['passed_cases']}/{op['total_cases']}，"
        f"报告分数 {op['avg_speedup']}×。[正式回执]({ref['path']})"
    ]


def promoted_gain(root, ledger, row):
    """Report the gain of a promoted run over its same-card parent."""
    parent = measurement(root, row["parent_run"], ledger["operator"])
    winner = measurement(root, row["run"], ledger["operator"])
    return f"相对同卡父版提升 {(winner.score / parent.score - 1) * 100:.2f}%。"


def no_full_run(row, assessments):
    """Say whether the round recorded no full measurement at all."""
    if row.get("run"):
        return False
    if assessments:
        return False
    return not any(item.get("run") for item in row.get("revisions", []))


def report_closing(root, ledger, state):
    """Report the pending work, the abort and the remaining review."""
    lines = []
    if state.get("pending"):
        lines.append(
            f"收口时未结轮 {state['pending']}，RSI 状态 {state['strategy_status']}。"
        )
    checkpoint = state.get("pending_checkpoint")
    if checkpoint and "student_parallelism" in ledger:
        lines.append(
            f"收口时待教师决定的评估候选 {checkpoint['attempt']}，全量 {checkpoint['score']}×。"
        )
    if state.get("accepted_attempt"):
        lines.append(
            f"结训保留已验收候选 {state['accepted_attempt']}，该轮的策略状态见上。"
        )
    abort = ledger.get("abort")
    if abort:
        lines.append(
            f"基础设施收口证据 [{abort['evidence']['path']}]({abort['evidence']['path']})"
        )
    review = ledger.get("review")
    if review:
        lines.append(
            f"剩余机会复盘 [{review['evidence']['path']}]({review['evidence']['path']})"
        )
    notes = root / "TEACHER_NOTES.md"
    if notes.exists():
        lines += ["", "## 教师探索与教学复盘", "", notes.read_text()]
    return lines


def finalize(root, ledger, state):
    """Write the terminal report; safe to repeat after a crash mid-delivery."""
    lines = report_head(root, ledger, state)
    lines += report_inputs(root, ledger, state)
    for row in ledger["applications"]:
        lines += report_application(root, ledger, row)
    lines += report_closing(root, ledger, state)
    write(root / "TRAINING_REPORT.md", "\n".join(lines) + "\n")
