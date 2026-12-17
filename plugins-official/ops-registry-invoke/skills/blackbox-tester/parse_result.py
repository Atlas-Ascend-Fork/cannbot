#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""解析 TTK aclnn result.csv，统计 total/pass/fail/skip 并给出退出码门禁。

用法：
  parse_result.py <result.csv> [--expect-total N] [--by-layer <testcases_dir>]
                  [--negative|--smoke] [--accept-codes CODES]
退出码 0（默认正向门禁）当且仅当 total>0 且 pass==total 且 fail==skip==0。
给 --expect-total 时还需要 total==N。--negative 用于 L2 负向/预期失败套件；--smoke 用于基础设施冒烟。
"""

import argparse
from collections import Counter
import csv
import glob
import json
import logging
import os
import re
import sys

LOG = logging.getLogger(__name__)
STATUS_KEYS = ("precision_status", "status", "result", "compare_result")
PASS_TOKENS = {"pass", "passed", "true", "success", "ok"}
SKIP_TOKENS = {"skip", "skipped", "soc_not_support", "not_support", "disabled"}
DUP_SUFFIX = re.compile(r"^_.+_dup\d+$")

# GetWorkspaceSize 阶段常见合法拒绝码：
# - 161001/161002：L2 入口空指针与参数校验拒绝；
# - 561001/561002/561103：Host InferShape/Tiling 或 L0 校验失败（返回 nullptr）时的拒绝码。
# 环境/部署/执行期错误（如 561003 找不到核、361001 运行时失败、561107+ OPP/JSON 缺失）默认拦截。
PARAM_REJECTION_CODES = {
    161001: "ACLNN_ERR_PARAM_NULLPTR",
    161002: "ACLNN_ERR_PARAM_INVALID",
}
INNER_REJECTION_CODES = {
    561001: "ACLNN_ERR_INNER_INFERSHAPE_ERROR",
    561002: "ACLNN_ERR_INNER_TILING_ERROR",
    561103: "ACLNN_ERR_INNER_NULLPTR",
}
DEFAULT_REJECTION_CODES = {**PARAM_REJECTION_CODES, **INNER_REJECTION_CODES}


def norm(value):
    return (value or "").strip().lower()


def classify(row):
    keys = {key.lower(): key for key in row}
    for candidate in STATUS_KEYS:
        if candidate not in keys:
            continue
        value = norm(row[keys[candidate]])
        if not value:
            continue
        if value in SKIP_TOKENS:
            return "skip"
        if value in PASS_TOKENS:
            return "pass"
        return "fail"
    return "fail"


def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def summarize(path):
    rows = _read_csv(path)
    stats = {
        "total": len(rows),
        "pass": 0,
        "fail": 0,
        "skip": 0,
        "fails": [],
        "passes": [],
    }
    for row in rows:
        status = classify(row)
        stats[status] += 1
        name = row.get("testcase_name") or row.get("case_name") or "?"
        if status != "pass":
            stats["fails"].append((name, status))
        else:
            stats["passes"].append(name)
    return stats


def smoke_ok(path):
    rows = _read_csv(path)
    if len(rows) != 1:
        return False, f"expected exactly 1 row, got {len(rows)}"
    keys = {key.lower(): key for key in rows[0]}
    key = keys.get("precision_status")
    status = (rows[0].get(key) or "").strip().upper() if key else ""
    if status not in {"PASS", "FAIL"}:
        return (
            False,
            f"precision_status must be PASS or FAIL, got {status or '<missing>'}",
        )
    return True, status


def _layer_files(testcases_dir):
    patterns = ("*_l[0-9]_functional.csv", "*_l[0-9]_exception.csv")
    paths = {
        file_name
        for pattern in patterns
        for file_name in glob.glob(os.path.join(testcases_dir, pattern))
    }
    return sorted(paths)


def _layer_name(path):
    match = re.search(
        r"_l(\d)_(?:functional|exception)\.csv$", os.path.basename(path), re.IGNORECASE
    )
    return f"L{match.group(1)}" if match else None


def load_layer_map(testcases_dir):
    """读取分层 CSV 并返回 ``{testcase_name: 'L0'|'L1'|...}``。"""
    layer_map = {}
    for path in _layer_files(testcases_dir):
        layer = _layer_name(path)
        if not layer:
            continue
        for row in _read_csv(path):
            name = row.get("testcase_name") or row.get("case_name")
            if name:
                layer_map[name] = layer
    if not layer_map:
        raise FileNotFoundError(f"no layer CSVs under {testcases_dir}")
    return layer_map


def resolve_layer(name, layer_map):
    """精确匹配，再去重名用例后缀做最长已知前缀归并；仍找不到返回 None。"""
    if name in layer_map:
        return layer_map[name]
    for candidate in sorted(layer_map, key=len, reverse=True):
        prefix_length = len(candidate)
        suffix = name[prefix_length:]
        if name.startswith(candidate) and DUP_SUFFIX.match(suffix):
            return layer_map[candidate]
    return None


def _read_layer_stats(path, layer_map):
    stats = {}
    unmapped = []
    for row in _read_csv(path):
        name = row.get("testcase_name") or row.get("case_name") or "?"
        layer = resolve_layer(name, layer_map)
        if layer is None:
            unmapped.append(name)
            continue
        current = stats.setdefault(layer, {"total": 0, "pass": 0, "fail": 0, "skip": 0})
        status = classify(row)
        current["total"] += 1
        current[status] += 1
    return stats, unmapped


def by_layer(path, testcases_dir):
    layer_map = load_layer_map(testcases_dir)
    stats, unmapped = _read_layer_stats(path, layer_map)
    for layer in sorted(stats):
        current = stats[layer]
        LOG.info(
            "  %s: total=%d pass=%d fail=%d skip=%d",
            layer,
            current["total"],
            current["pass"],
            current["fail"],
            current["skip"],
        )
    if unmapped:
        LOG.info(
            "  UNMAPPED: %d case(s) not in layer CSVs: %s", len(unmapped), unmapped[:10]
        )
    return unmapped


def _build_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("result_csv")
    parser.add_argument("--expect-total", type=int, default=None)
    parser.add_argument(
        "--by-layer",
        default=None,
        metavar="TESTCASES_DIR",
        help="分层 CSV 目录，输出 L0/L1/L2 分层统计（不影响门禁）",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--negative", action="store_true", help="负向套件：算子应拒绝全部用例"
    )
    mode.add_argument(
        "--smoke", action="store_true", help="基础设施冒烟：恰好 1 行，精度 FAIL 不拦"
    )
    parser.add_argument(
        "--accept-codes",
        default=None,
        help="仅用于 --negative：逗号分隔的 GetWorkspaceSize 允许拒绝码（默认接受常见参数与 Host 校验拒绝码）",
    )
    return parser


def parse_accept_codes(raw):
    """解析逗号分隔的非零整型返回码集合。"""
    codes = set()
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        code = int(token)
        if code <= 0:
            raise ValueError(f"rejection code must be positive, got {code}")
        codes.add(code)
    if not codes:
        raise ValueError("at least one positive rejection code is required")
    return codes


def _smoke_gate(path):
    ok, detail = smoke_ok(path)
    LOG.info("SMOKE-GATE: %s", f"PASS({detail})" if ok else f"FAIL({detail})")
    return 0 if ok else 1


def _check_workspace_rejection(row, accepted_codes):
    """核对单条负例是否在 GetWorkspaceSize 阶段由目标接口拒绝，返回 (通过, 失败原因, 返回码)。"""
    status = norm(row.get("precision_status"))
    if status not in {"fail", "no_output"}:
        return False, f"unexpected status={status or '<missing>'}", None

    precision = (row.get("precision") or "").strip().upper()
    if precision not in ("", "NO_OUTPUT") and not precision.startswith(
        "ACLNN_EXECUTE_FAILED:"
    ):
        return False, f"unexpected precision={precision}", None

    try:
        calls = json.loads(row.get("observed_api_calls") or "[]")
    except ValueError:
        return False, "malformed observed_api_calls", None

    api = row.get("api_name")
    if not api:
        return False, "missing api_name", None
    if not isinstance(calls, list) or not calls:
        return False, "no observed API call", None

    expected_api = api + "GetWorkspaceSize"
    last_code = None
    for call in calls:
        if not isinstance(call, dict):
            return False, "malformed call record", None
        call_api = call.get("api")
        code = call.get("return_code")
        if call_api != expected_api:
            return False, f"unexpected api={call_api} code={code}", None
        if type(code) is not int:
            return False, f"non-integer return_code={code!r}", None
        if code not in accepted_codes:
            return False, f"disallowed return_code={code}", None
        last_code = code
    return True, "", last_code


def _format_code(code):
    label = DEFAULT_REJECTION_CODES.get(code)
    return f"{code}({label})" if label else str(code)


def negative_gate(rows, expect_total, accepted_codes=None):
    allowed = (
        set(DEFAULT_REJECTION_CODES) if accepted_codes is None else set(accepted_codes)
    )
    unproven = []
    code_counts = Counter()
    non_param_cases = []

    for row in rows:
        name = row.get("testcase_name") or "?"
        passed, reason, code = _check_workspace_rejection(row, allowed)
        if not passed:
            unproven.append((name, reason))
        else:
            code_counts[code] += 1
            if code not in PARAM_REJECTION_CODES:
                non_param_cases.append((name, code))

    for name, reason in unproven[:50]:
        LOG.info("  [REJECT NOT VERIFIED] %s (%s)", name, reason)
    if code_counts:
        summary = ", ".join(
            f"{_format_code(code)}={count}"
            for code, count in sorted(code_counts.items())
        )
        LOG.info("  observed GetWorkspaceSize codes: %s", summary)
    if non_param_cases:
        sample = ", ".join(f"{name}={code}" for name, code in non_param_cases[:20])
        LOG.info(
            "  [VERIFY CODE] %d case(s) returned non-161001/161002 from GetWorkspaceSize (check API spec): %s",
            len(non_param_cases),
            sample,
        )

    identities = {(row.get("testcase_name"), row.get("api_name")) for row in rows}
    ok = bool(rows) and not unproven
    if len(identities) != len(rows) or any(not name for name, _ in identities):
        ok = False
        LOG.info("MISMATCH: duplicate or unnamed case in negative suite")
    if expect_total is not None and len(rows) != expect_total:
        ok = False
        LOG.info("MISMATCH: total %d != expected %d", len(rows), expect_total)
    LOG.info(
        "NEGATIVE-GATE: %s (%d/%d GetWorkspaceSize rejections)",
        "PASS" if ok else "FAIL",
        len(rows) - len(unproven),
        len(rows),
    )
    return 0 if ok else 1


def _positive_gate(stats, expect_total):
    for name, status in stats["fails"][:50]:
        LOG.info("  [%s] %s", status.upper(), name)
    ok = (
        stats["total"] > 0
        and stats["pass"] == stats["total"]
        and stats["fail"] == 0
        and stats["skip"] == 0
    )
    if expect_total is not None and stats["total"] != expect_total:
        ok = False
        LOG.info("MISMATCH: total %d != expected %d", stats["total"], expect_total)
    LOG.info("GATE: %s", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def main(argv=None):
    args = _build_parser().parse_args(argv)
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    stats = summarize(args.result_csv)
    LOG.info(
        "total=%d pass=%d fail=%d skip=%d",
        stats["total"],
        stats["pass"],
        stats["fail"],
        stats["skip"],
    )
    if args.by_layer:
        by_layer(args.result_csv, args.by_layer)
    if args.smoke:
        return _smoke_gate(args.result_csv)
    if args.negative:
        if args.accept_codes is not None:
            try:
                accepted = parse_accept_codes(args.accept_codes)
            except ValueError as error:
                LOG.error("invalid --accept-codes: %s", error)
                return 2
        else:
            accepted = None
        return negative_gate(_read_csv(args.result_csv), args.expect_total, accepted)
    return _positive_gate(stats, args.expect_total)


if __name__ == "__main__":
    sys.exit(main())
