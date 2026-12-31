# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Markdown rendering for the performance workflow's existing state and evidence."""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

from summarize_performance_effects import effective_standard, score
import case_ledger
import experiments
import search_policy
from workflow_state_cli import PHASES, UNRESOLVED_STRUCTURAL_STATUSES


def manifest_summary(manifest: dict[str, Any]) -> list[str]:
    collections = manifest.get("collections", {})
    tuning_mode = manifest.get("configuration", {}).get("tuning_mode", "standard")
    if tuning_mode == "generalization":
        labels = {
            "generalization_full": "泛化全集",
            "competitor_performance": "竞品性能",
            "baseline_performance": "NPU 基线性能",
            "generalization_tuning": "泛化调优子集",
            "functional_acceptance": "功能验收子集",
            "optimized_involved": "涉及优化用例集",
        }
    else:
        labels = {
            "performance_full": "性能全集",
            "performance_tuning": "性能调优子集",
            "functional_full": "功能全集",
            "functional_acceptance": "功能验收子集",
        }
    rows: list[str] = []
    for key, label in labels.items():
        item = collections.get(key)
        if not item:
            rows.append(f"| {label} | pending | - | - |")
            continue
        selection = item.get("selection", {})
        status = selection.get("confirmation", "frozen")
        rows.append(
            f"| {label} | {item.get('count', '-')} | `{str(item.get('sha256', '-'))[:12]}` | {status} |"
        )
    return rows


def report_cell(value: Any) -> str:
    return (
        html.escape(str(value))
        .replace("|", "&#124;")
        .replace("`", "&#96;")
        .replace("\n", "<br>")
    )


def speedup_text(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.6f}x"


def _beats_best(result, best):
    return result["improved"] and score(result) > best["score"]


def _history(completed, available):
    """Show every measured trial. Only comparable full results may replace the best."""
    best = dict(candidate="baseline", score=1.0, stage=None)
    for name, record in completed:
        perf = record.get("performance", {})
        candidate = perf.get("candidate") or perf.get("selected_candidate")
        result = available.get(name, (None, None))[1]
        # Rebuilt delivery binaries can differ from the exploratory artifact.
        # The integration measurement supersedes its earlier trial score.
        delivery = name == "final.performance" or name.startswith(
            "integration.performance."
        )
        if delivery and result:
            best = dict(candidate="baseline", score=1.0, stage=None)
        comparable = result and not perf.get("screened") and perf["scope"] == "full"
        accepted = comparable and result["decision"] == "pass"
        if accepted and (delivery or _beats_best(result, best)):
            best = dict(
                candidate=candidate,
                score=score(result),
                stage=name,
                summary=perf["cumulative_summary"],
                source=perf.get("candidate_source"),
            )
        yield name, candidate, result, best


def best_performance(completed, available, errors):
    best = None
    for entry in _history(completed, available):
        best = entry[-1]
    return best


def _trial_lines(completed, available, errors, standard):
    rule = {
        "strict": "逐用例性能不劣化",
        "preset": "宽容（预设）",
        "custom": "宽容（自定义）",
    }[standard.get("tolerance", "strict")]
    method = {
        "geometric_mean": "几何平均",
        "arithmetic_mean": "算术平均",
        "minimum": "最小值",
    }[standard["aggregation"]]
    lines = [
        "",
        "## 当前性能结果",
        "",
        f"- 逐例标准为{rule}。所有实测比值按{method}汇总。",
        "- 加速比均相对原版。最佳版本只比较逐例合格的全集。交付后以集成复验为准。",
        "",
        "| 保存点 | 实测候选 | 范围 | 加速比 | 提速 | 容忍内变慢 | 波动 / 待复核 / 超限 | 探索最佳或交付成绩 | 下轮起点或交付 |",
        "|---|---|---|---:|---:|---:|---:|---|---|",
    ]
    latest = None
    records = dict(completed)
    for name, candidate, result, best in _history(completed, available):
        record = records[name]
        prefix = f"| `{report_cell(name)}` | "
        if not result:
            reason = errors.get(name, record.get("outcome", "未正式计时"))
            if reason == "screened":
                reason = "预筛淘汰 (screened)"
            lines.append(
                prefix + f"{report_cell(reason)} | — | — | — | — | — | "
                f"{report_cell(best['candidate'])} {speedup_text(best['score'])} | 沿用 |"
            )
            continue
        perf = record["performance"]
        scope = "全集" if perf["scope"] == "full" else "调优子集"
        lines.append(
            prefix
            + f"[{report_cell(candidate)}]({quote(perf['cumulative_summary'])}) | "
            f"{scope} {result['total_case_count']} | {speedup_text(score(result))} | "
            f"{result['counts'].get('improvement', 0)} | {result['counts'].get('within_tolerance', 0)} | "
            f"{result['counts'].get('noise', 0)} / {result['counts'].get('pending', 0)} / "
            f"{result['counts'].get('regression', 0)} "
            f"({result['decision']}) | {report_cell(best['candidate'])} "
            f"{speedup_text(best['score'])} | {report_cell(perf['selected_candidate'])} |"
        )
        latest = (name, candidate, result)
    if latest:
        name, candidate, summary = latest
        lines.extend(
            [
                "",
                f"### 最近实测　{report_cell(candidate)} · {report_cell(name)}",
                "",
                "| case_id | 原版 (µs) | 候选 (µs) | 耗时变化 | 加速比 | 允许增加 (µs) | 判定 |",
                "|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        labels = {
            "improvement": "提速",
            "pending": "待复核",
            "noise": "波动",
            "custom": "自定义",
            "unchanged": "持平",
            "within_tolerance": "容忍内变慢",
            "regression": "确认超限",
        }
        for case in summary["cases"]:
            threshold = case["threshold_value"]
            allowed = "自定义" if threshold is None else f"{threshold:.6f}"
            lines.append(
                f"| {report_cell(case['case_id'])} | {case['baseline_total_us']:.6f} | "
                f"{case['candidate_total_us']:.6f} | {case['delta_percent']:+.6f}% | "
                f"{speedup_text(case['speedup'])} | {allowed} | "
                f"{labels.get(case['classification'], case['classification'])} {report_cell(case['reason'])} |"
            )
        for key in ("custom", "overall"):
            if note := summary.get("review", {}).get(key):
                lines.append(
                    f"\n- {key} {note['status']} {report_cell(note['reason'])}"
                )
    return lines


def performance_lines(completed, available, errors, standard):
    if not completed:
        return ["", "## 当前性能结果", "", "- 尚无已完成轮次的性能结果。"]
    return _trial_lines(completed, available, errors, standard)


def structural_directions_report(state: dict[str, Any]) -> list[str]:
    directions = state.get("structural_directions", [])
    lines = [
        "",
        "## 结构方向台账",
        "",
    ]
    if not directions:
        lines.append("- 尚未登记结构方向。")
        return lines
    lines.extend(
        [
            "",
            "| 方向 | 状态 | 轮次 | 预估收益 | 说明 | 证据 |",
            "|---|---|---:|---|---|---|",
        ]
    )
    for d in directions:
        lines.append(
            f"| `{report_cell(d.get('id'))}` | `{report_cell(d.get('status'))}` | "
            f"{report_cell(d.get('round'))} | {report_cell(d.get('estimated_gain'))} | "
            f"{report_cell(d.get('description'))} | {report_cell(d.get('evidence'))} |"
        )
    unresolved = [
        d.get("id")
        for d in directions
        if d.get("status") in UNRESOLVED_STRUCTURAL_STATUSES
    ]
    if unresolved:
        lines.append("")
        lines.append(f"- 待处理的结构方向：{', '.join(f'`{i}`' for i in unresolved)}。")
    return lines


def report_next_action(state: dict[str, Any]) -> str:
    """A lifecycle boundary supersedes the previous stage's action."""
    if state.get("terminal", {}).get("reason_code") == "budget_exhausted":
        return "预算已用完，任务已停止"
    for event in reversed(state.get("events", [])):
        if event.get("kind") == "decision" and event.get("performance_changes"):
            return "按当前标准复核结果，仅补充不兼容的测量"
        if event.get("kind") == "decision" and event.get("previous_terminal"):
            return "按已确认的决定继续，先核对恢复点和在途任务"
        if event.get("kind") == "finish":
            return (
                "任务已结束"
                if event.get("status") == "success"
                else "处理终态记录中的未决事项"
            )
        if event.get("next_action"):
            return report_cell(event["next_action"])
        if event.get("kind") == "stage":
            if event.get("status") == "in_progress":
                return f"等待 `{report_cell(event['stage'])}` 产出并复核"
            return "复核保存点，确定后续阶段"
    return report_cell(
        state.get("precision", {}).get("next_action")
        or state.get("next_action")
        or "等待当前阶段产出"
    )


def report_stage_conclusion(state: dict[str, Any]) -> str:
    for event in reversed(state.get("events", [])):
        if event.get("kind") != "stage" or event.get("status") != "complete":
            continue
        stage = event["stage"]
        record = state.get("stages", {}).get(stage, {})
        if record.get("status") != "complete":
            return f"`{report_cell(stage)}` 当前为 `{report_cell(record.get('status'))}`，原结论待复核"
        message = event.get("message") or "已完成，详见保存点证据"
        return f"`{report_cell(stage)}`：{report_cell(message)}"
    return "尚无已验收阶段结论"


def _objective_text(objective: dict) -> str:
    if objective.get("mode") == "fixed_rounds":
        return f"固定 {objective.get('rounds', '-')} 轮"
    if objective.get("mode") == "target":
        comparison = {"ge": ">=", "le": "<=", "eq": "="}.get(
            objective.get("comparison"), "?"
        )
        text = (
            f"{objective.get('metric', '-')} {comparison} {objective.get('value', '-')} "
            f"{objective.get('unit') or ''}"
        ).strip()
        scope = {"per_case": "逐 case 口径", "aggregate": "聚合口径"}.get(
            objective.get("scope")
        )
        if scope:
            text += f"（{scope}）"
        if objective.get("max_rounds") is not None:
            text += f"（最多 {objective['max_rounds']} 轮）"
        return text
    return "未配置"


def _summary_lines(
    state: dict, configuration: dict, tuning_mode: str, objective_text: str
) -> list[str]:
    terminal = state.get("terminal", {})
    operator = state.get("operator", {})
    environments = configuration.get("environments", {})
    python_environment = environments.get("python", {})
    cann_environment = environments.get("cann", {})
    current = state.get("current_stage") or (
        "阶段间歇" if state.get("stages") else "未开始"
    )
    return [
        "# 性能调优报告",
        "",
        "> 本报告由 `run-manifest.json` 与 `workflow-state.json` 持续生成；既是执行现场，也是最终交付。",
        "",
        "## 当前结论",
        "",
        f"- 任务状态：`{terminal.get('status', 'running')}`",
        f"- 当前阶段：`{current}`",
        f"- 调优模式：`{tuning_mode}`",
        f"- 性能参考锚点：`{state.get('reference_perf') or configuration.get('reference_perf') or '未设置'}`",
        f"- 语言后端：`{configuration.get('backend', 'ascendc')}`",
        f"- DSL 配置：`{json.dumps(configuration.get('dsl'), ensure_ascii=False)}`",
        f"- 已验证目标 SoC：`{', '.join(configuration.get('target_socs', []))}`",
        f"- 优化目标：{objective_text}",
        f"- Python：`{python_environment.get('executable', '-')}` ({python_environment.get('version', '-')})",
        f"- Python 激活命令：`{python_environment.get('activation_command') or '无需'}`",
        f"- CANN 环境：`{cann_environment.get('setup_command', '-')}`",
        f"- 最近验收结论：{report_stage_conclusion(state)}",
        f"- 下一动作：{report_next_action(state)}",
        f"- 安全恢复点：{operator.get('safe_restore_point') or state.get('safe_restore_point') or '输入已冻结'}",
        f"- 最后更新：{state.get('updated_at', '-')}",
    ]


def _generalization_lines(generalization: dict) -> list[str]:
    thresholds = generalization.get("ratio_thresholds", {})
    return [
        f"- 竞品来源：`{generalization.get('competitor', {}).get('source', '-')}`",
        f"- 泛化目标用例数：{generalization.get('target_case_count', '-')}",
        f"- Ratio 门限：geomean ≥ {thresholds.get('geomean', 1.0)}，min ≥ {thresholds.get('minimum', 0.6)}",
        f"- 循环上限：内层 {generalization.get('inner_max_rounds', 3)} 轮，"
        f"外层 {generalization.get('outer_max_iterations', 2)} 次",
    ]


def _phase_lines(configuration: dict, state: dict) -> list[str]:
    lines = ["", "## 四阶段交接", "", "| 阶段 | 状态 |", "|---|---|"]
    for phase, label in zip(PHASES, ("基线评估", "诊断分析", "实施验证", "后处理")):
        record = state.get("stages", {}).get(f"phase.{phase}", {})
        lines.append(f"| {label} | {record.get('status', 'pending')} |")
    for phase in ("baseline", "integration"):
        record = state.get("stages", {}).get(f"phase.{phase}", {})
        for artifact in record.get("artifacts", []):
            name = Path(artifact["path"]).name
            if name in (
                "环境检查报告.md",
                "性能目标.md",
                "VERIFY_REPORT.md",
                "performance-targets.json",
                "preflight-report.json",
            ):
                lines.append(
                    f"- [{name}]({quote(artifact['path'])})（{record.get('status', 'pending')}）"
                )
    return lines


def _mode_lines(configuration: dict, state: dict) -> list[str]:
    lines = []
    if configuration.get("tuning_mode") == "generalization":
        lines.extend(_generalization_lines(configuration.get("generalization", {})))
    reference = configuration.get("performance_reference")
    if reference:
        lines.append(
            f"- 性能对标：`{report_cell(reference['kind'])}`；目标比率：{reference['target_ratio']}"
        )
    if configuration.get("workflow_layout") == "four-stage-v1":
        lines.extend(_phase_lines(configuration, state))
    return lines


def _inventory_lines(manifest: dict, request: dict, configuration: dict) -> list[str]:
    functional_status = (
        manifest.get("collections", {})
        .get("functional_full", {})
        .get("validation", {})
        .get("status", "pending")
    )
    return [
        "",
        "## 输入与冻结集合",
        "",
        "| 集合 | 数量 | SHA-256 | 状态 |",
        "|---|---:|---|---|",
        *manifest_summary(manifest),
        "",
        f"- 优化请求：`{request.get('path', '-')}` (`{str(request.get('sha256', '-'))[:12]}`)",
        f"- 代码目录：`{manifest.get('inputs', {}).get('code', {}).get('path', '-')}`",
        f"- 功能模式：`{configuration.get('functional_mode', '-')}`",
        f"- 功能库存静态检查：`{functional_status}`",
        "",
        "## 阶段",
        "",
        "| 阶段 | 状态 | 开始 | 完成 | 耗时(s) | 证据 |",
        "|---|---|---|---|---:|---:|",
    ]


def _stage_lines(stages: dict) -> list[str]:
    if not stages:
        return ["| - | 未开始 | - | - | - | 0 |"]
    lines = []
    for name, record in stages.items():
        elapsed = record.get("elapsed_seconds")
        lines.append(
            f"| `{name}` | {record.get('status', '-') or '-'} | {report_cell(record.get('started_at') or '-')} | "
            f"{report_cell(record.get('completed_at') or '-')} | "
            f"{report_cell(elapsed if elapsed is not None else '-')} | "
            f"{len(record.get('artifacts', []))} |"
        )
    return lines


def _precision_lines(precision: dict) -> list[str]:
    baseline = precision.get("known_baseline_failures", [])
    regressions = precision.get("new_or_worsened_failures", [])
    lines = ["", "## 精度状态", "", f"- 已证实基线失败：{len(baseline)}"]
    for item in baseline:
        lines.append(
            f"  - `{item.get('case_id', '-')}`：{item.get('message', '-')} ({item.get('evidence', '-')})"
        )
    lines.append(f"- 候选新增/恶化失败：{len(regressions)}")
    for item in regressions:
        lines.append(
            f"  - `{item.get('case_id', '-')}`：{item.get('message', '-')} ({item.get('evidence', '-')})"
        )
    lines.append(f"- 当前假设：{precision.get('current_hypothesis') or '无'}")
    excluded = precision.get("excluded_hypotheses", [])
    lines.append(f"- 已排除假设：{'; '.join(excluded) if excluded else '无'}")
    return lines


def _progress_lines(state: dict) -> list[str]:
    lines = ["", "## 最近进展", ""]
    progress_events = [
        event
        for event in state.get("events", [])
        if event.get("kind") in ("progress", "diagnosis", "decision", "stage")
    ]
    if not progress_events:
        return lines + ["- 输入已冻结，等待首个阶段。"]
    for event in progress_events[-12:]:
        message = (
            event.get("message")
            or f"{event.get('stage', '-')} → {event.get('status', '-')}"
        )
        lines.append(f"- {event.get('at', '-')} `{event.get('kind')}`：{message}")
    return lines


def _candidate_lines(state: dict, stages: dict) -> list[str]:
    lines = ["", "## 候选与逐轮选择", ""]
    candidate_events = [
        event for event in state.get("events", []) if event.get("candidate")
    ]
    latest_candidates: dict[str, dict[str, Any]] = {}
    for event in candidate_events:
        latest_candidates[event["candidate"]] = event
    if latest_candidates:
        lines.extend(["| 候选 | 阶段 | 最新结论 | 证据 |", "|---|---|---|---|"])
        for candidate, event in sorted(latest_candidates.items()):
            details = event.get("details") or {}
            conclusion = event.get("message", "-")
            if details:
                conclusion += "；" + "，".join(
                    f"{key}={value}" for key, value in sorted(details.items())
                )
            lines.append(
                f"| `{candidate}` | `{event.get('stage', '-')}` | {conclusion} | {event.get('evidence', '-')} |"
            )
    else:
        lines.append("- 尚无候选结论。")
    selection_stages = [
        (name, record)
        for name, record in stages.items()
        if name.endswith(".selection") or name == "final.selection"
    ]
    for name, record in selection_stages:
        context = "；".join(record.get("context", [])) or "见登记 artifact"
        lines.append(f"- `{name}`：{record.get('status', '-')}；{context}")
    return lines


def _operator_lines(operator: dict) -> list[str]:
    lines = ["", "## 人工介入", ""]
    if operator.get("awaiting"):
        lines.append("- 状态：等待人工")
        lines.append(f"- 问题：{operator.get('question', '-')}")
    else:
        lines.append("- 状态：无需人工输入")
    if operator.get("last_decision"):
        lines.append(f"- 最近决策：{operator['last_decision']}")
    return lines


def _terminal_ledger_lines(ledger: dict[str, Any]) -> list[str]:
    if not ledger:
        return []
    lines = [
        f"- 探索阶段逐 case 账本：达标 {ledger.get('optimized', 0)} · 收敛(逐case证据) "
        f"{ledger.get('converged', 0)} · 豁免 {ledger.get('waived', 0)} · "
        f"未达标 {ledger.get('headroom_open', 0)} · 未测 {ledger.get('pending', 0)}"
        f"（未了结 {ledger.get('unresolved_count', 0)}）"
    ]
    if ledger.get("targets_error"):
        lines.append(f"- 账本目标不可用：{report_cell(ledger['targets_error'])}")
    unresolved = ledger.get("unresolved") or []
    if unresolved:
        listing = ", ".join(
            f"{item['case_id']}[{item['status']}]" for item in unresolved[:20]
        )
        if len(unresolved) > 20:
            listing += f", ... (+{len(unresolved) - 20} more)"
        lines.append(f"- 未了结 case：{listing}")
    return lines


def _terminal_lines(terminal: dict) -> list[str]:
    lines = ["", "## 最终验收", ""]
    if terminal:
        lines.extend(
            [
                f"- 终态：`{terminal.get('status')}`",
                f"- 原因码：`{terminal.get('reason_code', '-')}`",
                f"- 结论：{terminal.get('message', '-')} ",
                f"- 完成时间：{terminal.get('at', '-')} ",
            ]
        )
        if terminal.get("delivery_cases"):
            lines.extend(
                [
                    "",
                    "### 集成实测与逐例目标",
                    "",
                    "| SoC | 用例 | 实测 µs | 目标 µs | 超出目标 µs |",
                    "|---|---|---:|---:|---:|",
                ]
            )
            for row in terminal["delivery_cases"]:
                values = (
                    "—" if row[k] is None else f"{row[k]:.6g}"
                    for k in ("measured_us", "target_us", "gap_us")
                )
                lines.append(
                    f"| {report_cell(row['target_soc'])} | {report_cell(row['case_id'])} | "
                    + " | ".join(values)
                    + " |"
                )
            lines.append("")
        lines.extend(_terminal_ledger_lines(terminal.get("case_convergence") or {}))
    else:
        lines.append(
            "- 尚未进入终态；已完成证据见阶段表，候选与逐轮选择见对应 artifact。"
        )
    return lines + [""]


def _search_report_lines(state: dict[str, Any]) -> list[str]:
    search = search_policy.view(state)
    if search is None:
        return []
    lines = [
        "",
        "## 搜索决策",
        "",
        f"- 下一动作：`{search['next_action']}`",
        f"- 连续未刷新最优的有效评估：{search.get('stagnation', '-')} / {search_policy.PATIENCE}",
    ]
    if search.get("anchor"):
        anchor = search["anchor"]
        if search_policy.is_git_identity(anchor):
            lines.append(
                f"- 当前参考：`{anchor['commit'][:12]}` (git tree `{anchor['tree'][:12]}`)"
            )
        else:
            lines.append(f"- 当前参考：`{report_cell(anchor['path'])}`")
    if search.get("pending_candidates"):
        lines.extend(["", "### 待尝试方向", ""])
        fields = ("mechanism", "case_bucket", "factors", "reason", "retry_condition")
        for item in search["pending_candidates"]:
            detail = " · ".join(
                report_cell(item[key]) for key in fields if item.get(key)
            )
            lines.append(
                f"- {report_cell(item['round'])} · `{report_cell(item['scheme_id'])}` {detail}".rstrip()
            )
        if search.get("observations"):
            lines.extend(["", "### 实际尝试", ""])
    for item in search.get("observations", []):
        lines.append(
            f"- `{report_cell(item['decision_id'])}`：{item['classification']}；"
            f"机制 {item['mechanism']['status']}；重试条件：{report_cell(item['retry_condition'])}"
        )
    for error in search.get("errors", []):
        lines.append(f"- 证据待修复：{report_cell(error['reason'])}")
    return lines


def _diagnostic_only(state, configuration):
    return (
        "performance_standard" in configuration
        and effective_standard(configuration, state)["objective"].get("scope")
        == "aggregate"
    )


def checkpoint_lines(state, manifest, performance):
    """Performance and search evidence change only at checkpoint boundaries."""
    lines = list(performance)
    lines.extend(structural_directions_report(state))
    if not _diagnostic_only(state, manifest.get("configuration", {})):
        lines.extend(case_ledger.report_lines(state.get("case_convergence")))
    lines.extend(_search_report_lines(state))
    return lines


def _experiment_lines(state):
    summary = experiments.view(state, brief=True)
    totals = summary["counts"]
    if not sum(totals.values()):
        return []
    lines = [
        "",
        "## 探索实验",
        "",
        f"进行中 {totals['running']}，完成 {totals['finished']}，"
        f"取消 {totals['cancelled']}，仅供诊断 {totals['diagnostic']}。"
        "正式排名以验收记录为准。",
        "",
    ]
    invalid = {w["id"] for w in state.get("experiment_warnings", [])}
    if invalid:
        examples = "、".join(map(report_cell, summary["invalid_evidence"]))
        lines.append(
            f"证据失效 {len(invalid)} 项，相关观测不可用。涉及实验包括 {examples}。"
        )
    recent = [
        event
        for event in state["events"]
        if event.get("kind", "").startswith("experiment_")
    ][-8:]
    for event in recent:
        if event["id"] in invalid and event["kind"] == "experiment_finish":
            lines.append(f"- `{report_cell(event['id'])}` 证据失效")
            continue
        detail = (
            event.get("observation")
            or event.get("cancel_reason")
            or event.get("change")
        )
        lines.append(
            f"- `{report_cell(event['id'])}` {event['status']} {report_cell(detail or '')}"
        )
    return lines


def _render_terminal(lines, terminal, standard):
    if "execution_complete" not in terminal:
        return
    status = "已完成" if terminal["execution_complete"] else "未完成"
    usable = {True: "通过", False: "未通过或缺少全集"}.get(
        terminal.get("performance_accepted"), "未确认"
    )
    functional = {"reported": "已登记回归报告", "verified": "已核验逐例记录"}.get(
        terminal.get("functional_acceptance"), "未确认"
    )
    sources = terminal.get("evidence", {})
    lines.extend(
        [
            f"- 交付版本 `{report_cell(terminal.get('implementation') or '未确认')}`，集成复验 {status}",
            f"- 功能测试版本 `{report_cell(sources.get('functional') or '未确认')}`，交付功能 {functional}",
            f"- 交付性能 {usable}",
        ]
    )
    for soc, value in terminal.get("delivery_scores", {}).items():
        displayed = "未确认" if value is None else f"{value:.6g}×"
        measured = sources.get("performance", {}).get(soc) or "未确认"
        lines.append(
            f"- {report_cell(soc)} 性能全集加速比 {displayed}，测量版本 `{report_cell(measured)}`"
        )
    if standard["objective"].get("mode") == "target":
        outcome = {True: "已达成", False: "未达成", None: "未确认"}
        lines.append("- 性能目标 " + outcome.get(terminal.get("target_met"), "未确认"))


def render(state, manifest, checkpoint) -> str:
    configuration = manifest.get("configuration", {})
    terminal = state.get("terminal", {})
    operator = state.get("operator", {})
    precision = state.get("precision", {})
    tuning_mode = configuration.get("tuning_mode", "standard")
    standard = effective_standard(configuration, state)
    objective_text = _objective_text(standard["objective"])
    request = manifest.get("request", {})
    stages = state.get("stages", {})
    lines = _summary_lines(state, configuration, tuning_mode, objective_text)
    if "performance_standard" in configuration or operator.get("performance_overrides"):
        lines.append(
            f"- 生效测量标准 `{report_cell(json.dumps(standard, ensure_ascii=False))}`"
        )
    _render_terminal(lines, terminal, standard)
    lines.extend(_mode_lines(configuration, state))
    # Index the previous Markdown block without duplicating its payload in state.
    start = "\n".join(lines).count("\n") + 1
    body = "\n".join(checkpoint)
    state["report_snapshot"] = {
        "start": start,
        "end": start + (1 + body.count("\n") if checkpoint else 0),
        "sha256": hashlib.sha256(body.encode()).hexdigest(),
    }
    lines.extend(checkpoint)
    lines.extend(_experiment_lines(state))
    lines.extend(_inventory_lines(manifest, request, configuration))
    lines.extend(_stage_lines(stages))
    lines.extend(_precision_lines(precision))
    lines.extend(_progress_lines(state))
    lines.extend(_candidate_lines(state, stages))
    lines.extend(_operator_lines(operator))
    if _diagnostic_only(state, configuration):
        terminal = {**terminal, "case_convergence": None}
    lines.extend(_terminal_lines(terminal))
    return "\n".join(lines)
