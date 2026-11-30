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

"""Minimal eventized state and live report for the Kirin performance workflow."""

import argparse
import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：状态 JSON 与单行状态走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def now():
    # 显式指定时区（G.PSL.02）：CI 与交付环境均为北京时间（+08:00）
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def load(state):
    return json.loads(Path(state).read_text())


def save(state, data):
    atomic_write(state, json.dumps(data, indent=2, ensure_ascii=False))
    render(state, data)


def event(data, kind, message, artifacts=None):
    data.setdefault("events", []).append(
        {
            "time": now(),
            "type": kind,
            "message": message,
            "artifacts": artifacts or [],
        }
    )


def _render_config_lines(data):
    cfg = data.get("configuration", {})
    return [
        "## 配置",
        "",
        f"- SoC: `{cfg.get('soc', '-')}`",
        f"- policy: `{(cfg.get('performance_policy') or {}).get('id', '-')}`",
        f"- aggregate_metric: `{cfg.get('aggregate_metric', '-')}`",
        f"- tolerance_pct: `{cfg.get('tolerance_pct', '-')}`",
        f"- writeback_mode: `{cfg.get('writeback_mode', '-')}`",
        "",
    ]


def _render_stage_lines(data):
    lines = [
        "## 阶段",
        "",
        "| stage | status | started | completed | artifacts |",
        "|---|---|---|---|---|",
    ]
    for name, st in sorted(data.get("stages", {}).items()):
        lines.append(
            f"| {name} | {st.get('status', '-')} | {st.get('started_at', '-')} "
            f"| {st.get('completed_at', '-')} | {len(st.get('artifacts', []))} |"
        )
    return lines


def _render_event_lines(data):
    lines = ["", "## 最近事件", ""]
    for e in data.get("events", [])[-15:]:
        lines.append(f"- {e.get('time')} [{e.get('type')}] {e.get('message')}")
    return lines


def _render_tail_lines(data):
    op = data.get("operator", {})
    prec = data.get("precision", {})
    return [
        "",
        "## 人工 / 恢复",
        "",
        f"- awaiting: {op.get('awaiting', False)}",
        f"- question: {op.get('question', '')}",
        f"- recovery_point: {op.get('recovery_point', '')}",
        "",
        "## 精度",
        "",
        f"- current_hypothesis: {prec.get('current_hypothesis', '')}",
        f"- next_action: {prec.get('next_action', '')}",
        "",
    ]


def render(state, data):
    lines = [
        "# Kirin 性能优化报告",
        "",
        f"- state: `{Path(state).resolve()}`",
        f"- generated: {now()}",
        "",
    ]
    lines += _render_config_lines(data)
    lines += _render_stage_lines(data)
    lines += _render_event_lines(data)
    lines += _render_tail_lines(data)
    atomic_write(Path(state).parent / "性能调优报告.md", "\n".join(lines) + "\n")


def cmd_start(args):
    manifest_path = Path(args.manifest).resolve()
    manifest = json.loads(manifest_path.read_text())
    cfg = manifest.get("configuration", {})
    data = {
        "schema_version": 1,
        "manifest": {"path": str(manifest_path), "sha256": sha_file(manifest_path)},
        "identity": {},
        "configuration": {
            "soc": (cfg.get("target_socs") or ["Kirin9030"])[0],
            "performance_policy": cfg.get(
                "performance_policy", {"id": "camodel_span_v1", "version": 1}
            ),
            "aggregate_metric": cfg.get("aggregate_metric", "sum_span"),
            "tolerance_pct": cfg.get("tolerance_pct", 1),
            "writeback_mode": cfg.get("writeback_mode", "final_writeback"),
        },
        "stages": {},
        "events": [],
        "precision": {
            "known_baseline_failures": [],
            "candidate_failures": [],
            "current_hypothesis": "",
            "excluded_hypotheses": [],
            "next_action": "",
        },
        "operator": {"awaiting": False, "question": "", "recovery_point": ""},
        "performance": {"current": {}, "history": []},
    }
    event(data, "stage", "run started", [str(manifest_path)])
    save(args.state, data)
    DATA_LOGGER.info("started: %s", args.state)
    return 0


def cmd_mark(args):
    data = load(args.state)
    st = data.setdefault("stages", {}).setdefault(args.stage, {})
    if args.status == "in_progress" and not st.get("started_at"):
        st["started_at"] = now()
    if args.status == "complete":
        st["completed_at"] = now()
    st["status"] = args.status
    if args.next_action:
        data.setdefault("precision", {})["next_action"] = args.next_action
    artifacts = st.setdefault("artifacts", [])
    for path in args.artifact or []:
        p = Path(path)
        if not p.is_file():
            LOGGER.error("artifact missing: %s", p)
            return 1
        artifacts.append({"path": str(p.resolve()), "sha256": sha_file(p)})
    event(
        data,
        "stage",
        f"{args.stage} -> {args.status}"
        + (f": {args.message}" if args.message else ""),
        [str(Path(x).resolve()) for x in (args.artifact or [])],
    )
    save(args.state, data)
    return 0


def cmd_progress(args):
    data = load(args.state)
    event(data, args.kind, args.message, args.evidence or [])
    save(args.state, data)
    return 0


def cmd_decision(args):
    data = load(args.state)
    data.setdefault("operator", {}).update(
        {
            "awaiting": True,
            "question": args.message,
            "recovery_point": args.recovery_point or "",
        }
    )
    event(data, "decision", args.message, [])
    save(args.state, data)
    return 0


def cmd_inspect(args):
    data = load(args.state)
    out = {
        "manifest": data.get("manifest"),
        "configuration": data.get("configuration"),
        "operator": data.get("operator"),
        "precision": data.get("precision"),
    }
    if args.stage:
        out["stage"] = data.get("stages", {}).get(args.stage)
    out["recent_events"] = data.get("events", [])[-args.recent:]
    DATA_LOGGER.info("%s", json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def cmd_verify(args):
    data = load(args.state)
    manifest = data.get("manifest", {})
    problems = []
    if manifest.get("path") and Path(manifest["path"]).is_file():
        if sha_file(manifest["path"]) != manifest.get("sha256"):
            problems.append("manifest SHA changed")
    else:
        problems.append("manifest missing")
    for name, st in data.get("stages", {}).items():
        if st.get("status") != "complete":
            continue
        for art in st.get("artifacts", []):
            p = Path(art["path"])
            if not p.is_file():
                problems.append(f"{name}: missing {p}")
            elif sha_file(p) != art.get("sha256"):
                problems.append(f"{name}: SHA changed {p}")
    for p in problems:
        event(data, "verify", f"INVALID: {p}", [])
    result = {"status": "pass" if not problems else "invalid", "problems": problems}
    save(args.state, data)
    DATA_LOGGER.info("%s", json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if not problems else 1


def cmd_finish(args):
    data = load(args.state)
    if args.status == "success":
        required = ["baseline"]
        if not any(
            k == "final" or k.startswith("integration") for k in data.get("stages", {})
        ):
            required.append("final")
        missing = []
        for k in required:
            if data.get("stages", {}).get(k, {}).get("status") != "complete":
                missing.append(k)
        if missing:
            LOGGER.error("cannot finish success; incomplete stages: %s", missing)
            return 1
        if data.get("operator", {}).get("awaiting"):
            LOGGER.error("cannot finish success; operator awaiting is true")
            return 1
    data["terminal"] = {
        "status": args.status,
        "reason_code": args.reason_code,
        "message": args.message,
        "time": now(),
    }
    event(data, "finish", f"{args.status}/{args.reason_code}: {args.message}", [])
    save(args.state, data)
    return 0


def cmd_render(args):
    data = load(args.state)
    render(args.state, data)
    return 0


def _build_lifecycle_parsers(sub):
    """注册 start/mark/progress/decision 子命令。"""
    p = sub.add_parser("start")
    p.add_argument("--manifest", required=True)
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("mark")
    p.add_argument("--state", required=True)
    p.add_argument("--stage", required=True)
    p.add_argument(
        "--status", required=True, choices=["in_progress", "complete", "invalid"]
    )
    p.add_argument("--artifact", action="append")
    p.add_argument("--message", default="")
    p.add_argument("--next-action", default="")
    p.set_defaults(func=cmd_mark)

    p = sub.add_parser("progress")
    p.add_argument("--state", required=True)
    p.add_argument("--kind", default="note")
    p.add_argument("--message", required=True)
    p.add_argument("--evidence", action="append")
    p.set_defaults(func=cmd_progress)

    p = sub.add_parser("decision")
    p.add_argument("--state", required=True)
    p.add_argument("--message", required=True)
    p.add_argument("--recovery-point")
    p.set_defaults(func=cmd_decision)


def _build_query_parsers(sub):
    """注册 inspect/verify/finish/render 子命令。"""
    p = sub.add_parser("inspect")
    p.add_argument("--state", required=True)
    p.add_argument("--stage")
    p.add_argument("--recent", type=int, default=5)
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("verify")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("finish")
    p.add_argument("--state", required=True)
    p.add_argument(
        "--status",
        required=True,
        choices=["success", "failed", "blocked", "awaiting_operator"],
    )
    p.add_argument("--reason-code", required=True)
    p.add_argument("--message", required=True)
    p.set_defaults(func=cmd_finish)

    p = sub.add_parser("render")
    p.add_argument("--state", required=True)
    p.set_defaults(func=cmd_render)


def build_parser():
    """构建 CLI 解析器。"""
    ap = argparse.ArgumentParser(description="Kirin performance workflow state/report")
    sub = ap.add_subparsers(dest="cmd", required=True)
    _build_lifecycle_parsers(sub)
    _build_query_parsers(sub)
    return ap


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
