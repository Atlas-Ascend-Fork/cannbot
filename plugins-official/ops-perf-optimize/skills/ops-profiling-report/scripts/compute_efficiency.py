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

"""Compute explicitly evidenced roofline terms without implicit hardware peaks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from report_common import (
    build_case_verdict,
    compare_engine_mapping,
    dual_roofline,
    receipt,
    roofline,
)


def _parse_evidence(raw_items):
    evidence = []
    for raw in raw_items or ():
        text = raw.strip()
        if text[:1] in ("{", "["):
            parsed = json.loads(text)
            evidence.extend(parsed if isinstance(parsed, list) else [parsed])
        else:
            evidence.append(receipt(Path(text)))
    return evidence


def _build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-us", type=float)
    parser.add_argument("--bytes", type=float, dest="hbm_bytes")
    flags = (
        "--flops --peak-bw --peak-flops --mte2-util --execution-flops "
        "--intrinsic-bytes --intrinsic-flops --intrinsic-peak-bw "
        "--intrinsic-peak-flops --reference-us"
    ).split()
    for flag in flags:
        parser.add_argument(flag, type=float)
    parser.add_argument("--emit-verdict", nargs="?", const="-", default=None)
    parser.add_argument("--case-id")
    parser.add_argument("--reference-identity")
    parser.add_argument("--evidence", action="append")
    parser.add_argument(
        "--compare-mapping",
        help="JSON file or inline JSON with current_dag and candidate_dag for engine mapping comparison",
    )
    parser.add_argument("--json", action="store_true", help="JSON is the default")
    return parser


_DUAL_KEYS = (
    "intrinsic_bytes",
    "intrinsic_flops",
    "intrinsic_peak_bw",
    "intrinsic_peak_flops",
    "reference_us",
    "emit_verdict",
)


def _is_dual_mode(args):
    for key in _DUAL_KEYS:
        if getattr(args, key) is not None:
            return True
    return False


def _evaluate_legacy(args):
    return roofline(
        args.duration_us,
        args.hbm_bytes,
        args.flops,
        args.peak_bw,
        args.peak_flops,
        mte2_util=args.mte2_util,
        execution_flops=args.execution_flops,
    )


def _write_verdict_file(path, verdict):
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(verdict, ensure_ascii=False, indent=2, allow_nan=False)
    out.write_text(text, encoding="utf-8")
    return str(out.resolve())


def _evaluate_dual(args):
    curr = {
        "hbm_bytes": args.hbm_bytes,
        "flops": args.flops,
        "peak_bw": args.peak_bw,
        "peak_flops": args.peak_flops,
        "execution_flops": args.execution_flops,
    }
    intr = {
        "hbm_bytes": args.intrinsic_bytes,
        "flops": args.intrinsic_flops,
        "peak_bw": args.intrinsic_peak_bw,
        "peak_flops": args.intrinsic_peak_flops,
    }
    result = dual_roofline(
        args.duration_us,
        curr,
        intr,
        mte2_util=args.mte2_util,
        reference_us=args.reference_us,
    )
    if args.emit_verdict is None:
        return result
    verdict = build_case_verdict(
        args.case_id,
        result,
        args.reference_identity,
        _parse_evidence(args.evidence),
    )
    if args.emit_verdict == "-":
        return verdict
    verdict_path = _write_verdict_file(args.emit_verdict, verdict)
    return {
        **result,
        "case_verdict_path": verdict_path,
        "case_verdict": verdict,
    }


def _evaluate_mapping(raw_spec):
    text = raw_spec.strip()
    payload = (
        json.loads(text)
        if text[:1] == "{"
        else json.loads(Path(text).read_text(encoding="utf-8"))
    )
    if not isinstance(payload, dict):
        raise ValueError("compare-mapping payload must be a JSON object")
    if "current_dag" not in payload or "candidate_dag" not in payload:
        raise ValueError("compare-mapping requires current_dag and candidate_dag")
    return compare_engine_mapping(payload["current_dag"], payload["candidate_dag"])


def main(argv=None):
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.compare_mapping is not None:
            result = _evaluate_mapping(args.compare_mapping)
        elif args.duration_us is None:
            parser.error("the following arguments are required: --duration-us")
        elif _is_dual_mode(args):
            result = _evaluate_dual(args)
        else:
            result = _evaluate_legacy(args)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
