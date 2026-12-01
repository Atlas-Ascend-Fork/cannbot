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

import html
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote

import case_ledger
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


def _effective_counts(summary: dict[str, Any]) -> str:
    fields = (
        "effective_case_count",
        "effective_improvement_count",
        "effective_regression_count",
        "jitter_case_count",
    )
    return "/".join(str(summary[field]) for field in fields)


def _summary_metric_row(label: str, summary: dict) -> str:
    return (
        f"| {label} | {summary['total_case_count']} | {summary['jitter_case_count']} | "
        f"{summary['effective_case_count']} | {summary['effective_improvement_count']} | "
        f"{summary['effective_regression_count']} | {speedup_text(summary['effective_geomean_speedup'])} |"
    )


def _policy_evidence_lines(label: str, summary: dict) -> list[str]:
    lines = [
        f"- {label}规则：{summary.get('policy_id', 'legacy_jitter_v1')} "
        f"v{summary.get('policy_version', 1)}；待确认 {summary.get('inconclusive_case_count', 0)}。"
    ]
    for case in summary["cases"]:
        stats = case.get("statistical_evidence")
        if stats:
            estimator = "配对估计" if "paired_estimate_us" in stats else "独立样本估计"
            estimate = stats.get("paired_estimate_us", stats.get("estimate_us"))
            interval = stats.get("paired_ci_us", stats.get("ci_us"))
            lines.append(
                f"- {label} `{report_cell(case['case_id'])}`：依据 {case['classification_basis']}；"
                f"{estimator} {estimate:+.6f}us；95% CI {interval}；"
                f"方法 {stats['method']['id']}。"
            )
    return lines


def _case_table_rows(current: dict, cumulative: dict) -> list[str]:
    rows = []
    for case, total in zip(current["cases"], cumulative["cases"]):
        rows.append(
            f"| {report_cell(case['case_id'])} | {total['baseline_total_us']:.6f} | "
            f"{case['baseline_total_us']:.6f} | {case['candidate_total_us']:.6f} | "
            f"{case['delta_us']:+.6f} | {case['delta_percent']:+.6f} | "
            f"{speedup_text(case['speedup'])} | {case['classification']} | "
            f"{total['delta_us']:+.6f} | {total['delta_percent']:+.6f} | "
            f"{speedup_text(total['speedup'])} | {total['classification']} |"
        )
    return rows


def _latest_performance_lines(
    latest_name: str, latest: dict, errors: dict, available: dict
) -> list[str]:
    lines = [
        f"- 最近性能保存点：`{report_cell(latest_name)}`（{latest.get('completed_at')}）"
    ]
    if latest_name in errors:
        lines.append(f"- 当前性能结果不可用：{report_cell(errors[latest_name])}。")
        return lines
    current, cumulative = available[latest_name]
    performance = latest.get("performance")
    if not isinstance(performance, dict):
        raise ValueError("latest performance record is missing data")
    scope = "性能全集" if performance["scope"] == "full" else "本轮调优子集"
    lines.extend(
        [
            f"- 当前保留实现：`{report_cell(performance['selected_candidate'])}`",
            f"- 统计范围：{scope}，{current['total_case_count']} 个 case；子集结果不代表未测全集。",
            "- 本轮变化相对轮初基线；累计变化相对原始基线，均只统计同一组已实测 case。",
            "- median_v1 的几何加速比包含全部 case；旧策略按冻结规则统计。",
            "",
            "| 比较 | 总 case | 抖动 | 有效 | 有效提升 | 有效回退 | 有效几何加速比 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for label, summary in (("本轮", current), ("累计", cumulative)):
        lines.append(_summary_metric_row(label, summary))
    for label, summary in (("本轮", current), ("累计", cumulative)):
        lines.extend(_policy_evidence_lines(label, summary))
    lines.extend(
        [
            "",
            "### 逐 case 当前性能",
            "",
            "差值 = 当前耗时 − 对应基线耗时，负值表示提升；所有实测 case 均保留展示。",
            "",
            "| case_id | 原始基线(us) | 轮初基线(us) | 当前(us) | 本轮差值(us) | 本轮变化(%) | 本轮加速比 | 本轮分类 | "
            "累计差值(us) | 累计变化(%) | 累计加速比 | 累计分类 |",
            "|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|",
        ]
    )
    lines.extend(_case_table_rows(current, cumulative))
    lines.extend(
        [
            "",
            f"- 本轮证据：`{report_cell(performance['round_summary'])}`",
            f"- 累计证据：`{report_cell(performance['cumulative_summary'])}`",
        ]
    )
    return lines


def _performance_summary_lines(
    completed: list[tuple[str, dict]], errors: dict, available: dict
) -> list[str]:
    lines = [
        "",
        "### 各轮性能汇总",
        "",
        "各行使用该保存点的实测集合，不跨轮拼接 case 或累计乘算加速比。",
        "",
        "| 保存点 | 保留实现 | 范围 | 总 case | 本轮有效/提升/回退/抖动 | 本轮有效几何加速比 | 累计有效/提升/回退/抖动 | 累计有效几何加速比 | 证据 |",
        "|---|---|---|---:|---|---:|---|---:|---|",
    ]
    for name, record in completed:
        if name in errors:
            continue
        current, cumulative = available[name]
        counts = [_effective_counts(summary) for summary in (current, cumulative)]
        performance = record["performance"]
        scope = "全集" if performance["scope"] == "full" else "调优子集"
        lines.append(
            f"| `{report_cell(name)}` | {report_cell(performance['selected_candidate'])} | "
            f"{scope} | {current['total_case_count']} | {counts[0]} | "
            f"{speedup_text(current['effective_geomean_speedup'])} | {counts[1]} | "
            f"{speedup_text(cumulative['effective_geomean_speedup'])} | "
            f"[本轮]({quote(performance['round_summary'])}) / "
            f"[累计]({quote(performance['cumulative_summary'])}) |"
        )
    if errors:
        lines.append("")
        lines.extend(
            f"- `{report_cell(name)}`：性能结果不可用，{report_cell(error)}。"
            for name, error in errors.items()
        )
    return lines


def performance_lines(completed, available, errors) -> list[str]:
    lines = ["", "## 当前性能结果", ""]
    if not completed:
        return lines + ["- 尚无已完成轮次的性能结果。"]
    latest_name, latest = completed[-1]
    lines.extend(_latest_performance_lines(latest_name, latest, errors, available))
    lines.extend(_performance_summary_lines(completed, errors, available))
    return lines


def structural_directions_report(state: dict[str, Any]) -> list[str]:
    directions = state.get("structural_directions", [])
    lines = [
        "",
        "## 结构方向台账",
        "",
        "> 结构方向是跨轮义务。`not_attempted`/`blocked_by_scope` 未了结时，"
        "须在授权范围内处理。需要扩大授权时等待用户决定。",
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
        lines.append(
            f"- ⚠ 未了结结构方向：{', '.join(f'`{i}`' for i in unresolved)}（阻止 success/completed 收尾）。"
        )
    return lines


def report_next_action(state: dict[str, Any]) -> str:
    """A lifecycle boundary supersedes the previous stage's action."""
    for event in reversed(state.get("events", [])):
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


def _five_stage_lines(configuration: dict, state: dict) -> list[str]:
    lines = ["", "## 四阶段交接", "", "| 阶段 | 状态 |", "|---|---|"]
    for phase, label in zip(PHASES, ("基线评估", "诊断分析", "实施验证", "后处理")):
        record = state.get("stages", {}).get(f"phase.{phase}", {})
        lines.append(f"| {label} | {record.get('status', 'pending')} |")
    for phase in ("baseline", "integration"):
        record = state.get("stages", {}).get(f"phase.{phase}", {})
        for artifact in record.get("artifacts", []):
            name = Path(artifact["path"]).name
            if name in ("环境检查报告.md", "性能目标.md", "VERIFY_REPORT.md"):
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
        lines.extend(_five_stage_lines(configuration, state))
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
        f"- 逐 case 账本：达标 {ledger.get('optimized', 0)} · 收敛(逐case证据) "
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
    for item in search.get("observations", []):
        lines.append(
            f"- `{report_cell(item['decision_id'])}`：{item['classification']}；"
            f"机制 {item['mechanism']['status']}；重试条件：{report_cell(item['retry_condition'])}"
        )
    for error in search.get("errors", []):
        lines.append(f"- 证据待修复：{report_cell(error['reason'])}")
    return lines


def render(state, manifest, performance) -> str:
    configuration = manifest.get("configuration", {})
    terminal = state.get("terminal", {})
    operator = state.get("operator", {})
    precision = state.get("precision", {})
    tuning_mode = configuration.get("tuning_mode", "standard")
    objective_text = _objective_text(configuration.get("optimization_objective", {}))
    request = manifest.get("request", {})
    stages = state.get("stages", {})
    lines = _summary_lines(state, configuration, tuning_mode, objective_text)
    lines.extend(_mode_lines(configuration, state))
    lines.extend(performance)
    lines.extend(structural_directions_report(state))
    lines.extend(case_ledger.report_lines(state.get("case_convergence")))
    lines.extend(_search_report_lines(state))
    lines.extend(_inventory_lines(manifest, request, configuration))
    lines.extend(_stage_lines(stages))
    lines.extend(_precision_lines(precision))
    lines.extend(_progress_lines(state))
    lines.extend(_candidate_lines(state, stages))
    lines.extend(_operator_lines(operator))
    lines.extend(_terminal_lines(terminal))
    return "\n".join(lines)
