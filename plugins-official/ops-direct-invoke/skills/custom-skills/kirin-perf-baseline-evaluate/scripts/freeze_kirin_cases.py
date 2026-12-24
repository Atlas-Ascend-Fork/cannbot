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

"""Freeze Kirin performance/functional case sets and write a compatible manifest.

The cases file is expected to be YAML/JSON with a top-level ``cases`` list or a
plain list. Each case should contain at least ``case_id``; optional fields:
name, level, execution, shape, attrs, path, seed.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

try:
    import yaml
except Exception:
    yaml = None

from _log import DATA_LOGGER, LOGGER, run_cli


def load_cases(path):
    text = Path(path).read_text()
    if str(path).endswith((".json",)):
        data = json.loads(text)
    else:
        if yaml is None:
            raise ValueError(
                "PyYAML is required for YAML cases; install pyyaml or pass JSON"
            )
        data = yaml.safe_load(text)
    if isinstance(data, dict):
        data = data.get("cases", [])
    if not isinstance(data, list):
        raise ValueError("cases file must be a list or contain a 'cases' list")
    return data


def cid(case):
    return str(case.get("case_id", case.get("id", "")))


def dump_cases(path, cases):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if str(path).endswith(".json"):
        Path(path).write_text(
            json.dumps({"cases": cases}, indent=2, ensure_ascii=False)
        )
    else:
        if yaml is None:
            raise ValueError("PyYAML is required for YAML output")
        Path(path).write_text(
            yaml.safe_dump({"cases": cases}, allow_unicode=True, sort_keys=False)
        )


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument(
        "--case-ids", help="comma-separated case ids; default: simulator L0/L1 cases"
    )
    ap.add_argument("--max-cases", type=int, default=9)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--manifest-out", required=True)
    ap.add_argument("--request", help="kirin-request.json; optional")
    ap.add_argument("--project", help="operator project path; optional")
    ap.add_argument("--soc", default="Kirin9030")
    ap.add_argument(
        "--aggregate-metric",
        default="sum_span",
        choices=["sum_span", "geomean_speedup"],
    )
    ap.add_argument("--tolerance-pct", type=float, default=1.0)
    ap.add_argument(
        "--writeback-mode",
        default="final_writeback",
        choices=["final_writeback", "none"],
    )
    return ap.parse_args()


def select_cases(args, cases, by_id):
    """按 --case-ids 或默认策略挑选性能用例。"""
    if args.case_ids:
        ids = [x.strip() for x in args.case_ids.split(",") if x.strip()]
        if not ids:
            raise ValueError("--case-ids contains no valid case id")
        missing = [x for x in ids if x not in by_id]
        if missing:
            raise ValueError(f"case ids not found: {missing}")
        # by_id 由字典推导式构建，重复 case_id 会被静默覆盖，导致结果随输入顺序变化。
        # 显式选择要求每个 id 唯一匹配；重复请求同一 id（如 A,A）仍按原样返回多次。
        counts = {}
        for case in cases:
            key = cid(case)
            counts[key] = counts.get(key, 0) + 1
        ambiguous = [x for x in ids if counts.get(x, 0) > 1]
        if ambiguous:
            raise ValueError(
                f"case ids are ambiguous (multiple cases share the id): {ambiguous}"
            )
        return [by_id[x] for x in ids]
    selected = [c for c in cases if "simulator" in str(c.get("execution", "")).lower()]
    selected = [c for c in selected if str(c.get("level", "")).upper() in ("L0", "L1")]
    selected = selected[: args.max_cases]
    if len(selected) < 5:
        LOGGER.warning(
            "WARN: only %s simulator L0/L1 cases selected; expected 5-9", len(selected)
        )
    return selected


def dump_outputs(out, selected, cases):
    """写出 perf/full/acceptance 三个用例集，返回 (perf_path, full_path, acc_path, acceptance)。"""
    out.mkdir(parents=True, exist_ok=True)
    perf_path = out / "perf-cases.yaml"
    full_path = out / "functional-full.yaml"
    acc_path = out / "functional-acceptance.yaml"
    dump_cases(perf_path, selected)
    dump_cases(full_path, cases)
    acceptance = [c for c in cases if str(c.get("level", "")).upper() == "L0"][:40]
    dump_cases(acc_path, acceptance)
    return perf_path, full_path, acc_path, acceptance


def build_manifest(args, perf_path, full_path, acc_path, selected, cases, acceptance):
    request = json.loads(Path(args.request).read_text()) if args.request else {}
    return {
        "schema_version": 1,
        "request": {
            "path": str(Path(args.request).resolve()) if args.request else None,
            "sha256": sha256(args.request) if args.request else None,
        },
        "configuration": {
            "backend": "ascendc",
            "target_socs": [args.soc],
            "tuning_mode": "standard",
            "performance_policy": {"id": "camodel_span_v1", "version": 1},
            "aggregate_metric": request.get("aggregate_metric", args.aggregate_metric),
            "tolerance_pct": request.get("tolerance_pct", args.tolerance_pct),
            "writeback_mode": (request.get("writeback") or {}).get(
                "mode", args.writeback_mode
            ),
        },
        "inputs": {
            "code": {"path": args.project, "sha256": None},
            "cases": {"path": str(perf_path), "sha256": sha256(perf_path)},
            "functional": {"path": str(full_path), "sha256": sha256(full_path)},
        },
        "collections": {
            "performance_full": {
                "path": str(perf_path),
                "sha256": sha256(perf_path),
                "count": len(selected),
            },
            "performance_tuning": {
                "path": str(perf_path),
                "sha256": sha256(perf_path),
                "count": len(selected),
            },
            "functional_full": {
                "path": str(full_path),
                "sha256": sha256(full_path),
                "count": len(cases),
            },
            "functional_acceptance": {
                "path": str(acc_path),
                "sha256": sha256(acc_path),
                "count": len(acceptance),
            },
        },
    }


def run(args):
    """执行冻结流程；输入问题以 ValueError 上抛，由 main 统一处理。"""
    cases = load_cases(args.cases)
    if not cases:
        raise ValueError("no cases found")
    by_id = {cid(c): c for c in cases}
    selected = select_cases(args, cases, by_id)
    perf_path, full_path, acc_path, acceptance = dump_outputs(
        Path(args.out_dir), selected, cases
    )
    manifest = build_manifest(
        args, perf_path, full_path, acc_path, selected, cases, acceptance
    )
    Path(args.manifest_out).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False)
    )
    DATA_LOGGER.info("perf cases: %s -> %s", len(selected), perf_path)
    DATA_LOGGER.info("functional full: %s -> %s", len(cases), full_path)
    DATA_LOGGER.info("acceptance: %s -> %s", len(acceptance), acc_path)
    DATA_LOGGER.info("manifest: %s", args.manifest_out)
    return 0


def main():
    return run_cli(parse_args, run)


if __name__ == "__main__":
    sys.exit(main())
