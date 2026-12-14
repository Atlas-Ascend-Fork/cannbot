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

"""Index agent-report JSONL or query selected records without interpreting metrics."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import report_contract


def project(row, fields, max_chars, value_offset):
    names = [arg["key"] for arg in row["args"]]
    result = (
        dict(row)
        if "*" in fields
        else {
            key: row[key]
            for key in ("exposure", "pass", "status", "status_title", "function", "loc")
            if key in row
        }
    )
    result["available_fields"] = names
    if fields:
        result["args"] = [
            dict(arg) for arg in row["args"] if "*" in fields or arg["key"] in fields
        ]
        result["missing_fields"] = [
            key for key in fields if key != "*" and key not in names
        ]
        slices = []
        for index, arg in enumerate(result["args"]):
            value = arg["value"]
            if isinstance(value, str) and (len(value) > max_chars or value_offset):
                start = min(len(value), value_offset)
                end = min(len(value), value_offset + max_chars)
                arg["value"] = value[start:end]
                slices.append(
                    {
                        "arg": index,
                        "key": arg["key"],
                        "start": start,
                        "end": end,
                        "length": len(value),
                    }
                )
        if slices:
            result["value_slices"] = slices
    return result


def add_issue(info, line, reason):
    info["issue_count"] += 1
    if len(info["issues"]) < 10:
        info["issues"].append({"line": line, "reason": reason})


def valid_argument(arg):
    return isinstance(arg, dict) and isinstance(arg.get("key"), str) and "value" in arg


def read_record(raw, number, info):
    if not raw.strip():
        if number == 1:
            add_issue(info, number, "missing header on first line")
        return None
    row = json.loads(raw)
    if not isinstance(row, dict):
        raise ValueError("expected a JSON object")
    if number == 1:
        info["header"] = row
        version = row.get("version")
        if (
            row.get("schema") != "agent-report"
            or not isinstance(version, str)
            or version.split(".")[0] != "2"
        ):
            add_issue(
                info,
                number,
                "unsupported agent-report header/version; records retained for inspection",
            )
        return None
    names_valid = all(isinstance(row.get(key), str) for key in ("exposure", "function"))
    args = row.get("args")
    if (
        not names_valid
        or not isinstance(args, list)
        or not all(map(valid_argument, args))
    ):
        raise ValueError("expected exposure, function and key/value args array")
    return row


def checked_record(raw, number, info):
    try:
        return read_record(raw, number, info)
    except ValueError as error:
        add_issue(info, number, str(error))
        return None


def iter_records(stream, info, digest, categories):
    for number, raw in enumerate(stream, 1):
        digest.update(raw)
        row = checked_record(raw, number, info)
        if row is not None:
            info["records"] += 1
            categories[row["exposure"]] += 1
            yield number, row


def report_rows(path, info, evidence):
    digest, categories = hashlib.sha256(), Counter()
    try:
        with path.open("rb") as stream:
            yield from iter_records(stream, info, digest, categories)
        if info["header"] is None and not info["issue_count"]:
            add_issue(info, 1, "empty file; no agent-report header")
        evidence.append({"path": str(path), "sha256": digest.hexdigest()})
    except OSError as error:
        add_issue(info, None, str(error))
    info["exposures"] = dict(categories)


def matches(row, number, filters, function_contains):
    if function_contains and function_contains not in row["function"]:
        return False
    keys = (row["function"], row["exposure"], row.get("pass"), number)
    return all(not values or key in values for key, values in zip(keys, filters))


def new_file_record(path):
    return {
        "path": str(path),
        "header": None,
        "records": 0,
        "issues": [],
        "issue_count": 0,
    }


def result_receipts(files, evidence):
    return {
        "status": "partial" if any(f["issue_count"] for f in files) else "parsed",
        "files": files,
        "evidence": evidence,
    }


def summarize_groups(groups):
    return [
        {"path": path, "function": function, "exposure": exposure, "records": count}
        for (path, function, exposure), count in groups.items()
    ]


def scan(
    paths,
    *,
    context=None,
    query=False,
    functions=(),
    function_contains=None,
    exposures=(),
    passes=(),
    lines=(),
    fields=(),
    offset=0,
    limit=20,
    max_chars=2000,
    value_offset=0,
):
    if "compiler-report" not in report_contract.registrations(context):
        raise ValueError(
            "compiler-report requires an explicit user request for this task"
        )
    files, evidence, records, groups = [], [], [], Counter()
    matched = 0
    filters = (functions, exposures, passes, lines)
    for path in dict.fromkeys(Path(path).resolve() for path in paths):
        info = new_file_record(path)
        files.append(info)
        for number, row in report_rows(path, info, evidence):
            if not matches(row, number, filters, function_contains):
                continue
            if not query:
                groups[(str(path), row["function"], row["exposure"])] += 1
                continue
            if offset <= matched < offset + limit:
                records.append(
                    {
                        "path": str(path),
                        "line": number,
                        "record": project(row, fields, max_chars, value_offset),
                    }
                )
            matched += 1
    result = result_receipts(files, evidence)
    if query:
        next_offset = offset + len(records)
        result.update(
            records=records,
            matched=matched,
            offset=offset,
            next_offset=next_offset if next_offset < matched else None,
        )
    else:
        result["index"] = summarize_groups(groups)
    return result


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("index", "query"))
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument(
        "--context", type=Path, help="tool selection context for the current task"
    )
    names = parser.add_mutually_exclusive_group()
    names.add_argument(
        "--function",
        action="append",
        default=[],
        dest="functions",
        help="exact function; repeatable",
    )
    names.add_argument(
        "--function-contains",
        help="case-sensitive substring for discovering full function names",
    )
    parser.add_argument("--exposure", action="append", default=[], dest="exposures")
    parser.add_argument("--pass", action="append", default=[], dest="passes")
    parser.add_argument("--line", type=int, action="append", default=[], dest="lines")
    parser.add_argument(
        "--field",
        action="append",
        default=[],
        dest="fields",
        help="args key; '*' selects the full record",
    )
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument(
        "--max-chars", type=int, default=2000, help="per selected string value"
    )
    parser.add_argument(
        "--value-offset", type=int, default=0, help="continue a selected long string"
    )
    parser.add_argument(
        "--out", type=Path, help="save complete index or selected query page; new file"
    )
    return parser


def main():
    parser = argument_parser()
    args = parser.parse_args()
    if min(args.offset, args.value_offset) < 0 or min(args.limit, args.max_chars) < 1:
        parser.error("offsets must be nonnegative; limits must be positive")
    try:
        result = scan(
            args.reports,
            context=args.context,
            query=args.mode == "query",
            functions=args.functions,
            function_contains=args.function_contains,
            exposures=args.exposures,
            passes=args.passes,
            lines=args.lines,
            fields=args.fields,
            offset=args.offset,
            limit=args.limit,
            max_chars=args.max_chars,
            value_offset=args.value_offset,
        )
    except (OSError, ValueError) as error:
        parser.exit(2, f"{error}\n")
    if args.out:
        try:
            with args.out.open("x", encoding="utf-8") as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
        except OSError as error:
            parser.exit(2, f"{error}\n")
    if args.mode == "index":
        total = len(result["index"])
        start = args.offset
        end = start + args.limit
        result["index"] = result["index"][start:end]
        result.update(
            matched=total,
            offset=args.offset,
            next_offset=(
                args.offset + len(result["index"])
                if args.offset + len(result["index"]) < total
                else None
            ),
        )
    sys.stdout.writelines((json.dumps(result, ensure_ascii=False, indent=2), "\n"))
    return 0 if result["evidence"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
