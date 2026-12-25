#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Shared files, checks and CLI conventions for the DSL workflow."""

import argparse
import ast
import csv
import hashlib
import json
import logging
import subprocess
import sys
from pathlib import Path


def emit(message, *, flush=False):
    logger = logging.getLogger("dsl_cli")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.handlers[:] = [handler]
    try:
        logger.info("%s", message)
        if flush:
            handler.flush()
    finally:
        logger.removeHandler(handler)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def hashes(root, files):
    return {str(p.relative_to(root)): digest(p) for p in files}


def digest(path):
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
        return sha.hexdigest()


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate key in evidence")
    return result


def load(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def check_report(path, data, check, error):
    if check:
        require(load(path) == data, error)
    else:
        path.write_text(
            json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return data["coverage"]


GATE_ERRORS = (
    ImportError,
    AttributeError,
    RuntimeError,
    ValueError,
    LookupError,
    TypeError,
    OSError,
    SyntaxError,
    csv.Error,
    subprocess.SubprocessError,
)


def gate_cli(run, description, *, vendor=True, flag=None):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--operator", required=True)
    if vendor:
        parser.add_argument("--vendor", type=Path, required=True)
    if flag:
        parser.add_argument("--" + flag, action="store_true")
    args = vars(parser.parse_args())
    args["root"] = args.pop("work_dir").resolve()
    if vendor:
        args["vendor"] = args["vendor"].resolve()
    try:
        emit(json.dumps(run(**args), sort_keys=True))
    except GATE_ERRORS as exc:
        parser.error(str(exc))


def read_cases(path, *, result=False):
    """TTK allows omitted trailing case defaults. Result rows must be complete."""
    kind = "result" if result else "case"
    rows = {}
    with open(path, newline="", encoding="utf-8-sig") as handle:
        table = csv.DictReader(handle)
        columns = table.fieldnames or []
        if len({key.strip() for key in columns}) != len(columns):
            raise ValueError(f"{path}: duplicate {kind} column")
        for line, row in enumerate(table, 2):
            name = row.get("testcase_name") or ""
            if not name.strip() or name in rows:
                raise ValueError(f"{path}: empty or duplicate testcase_name: {name!r}")
            if None in row or (result and None in row.values()):
                raise ValueError(f"{path}: malformed {kind} row {line}")
            rows[name] = row
    if not rows:
        raise ValueError(f"{path}: no case rows")
    return rows


ATTRIBUTE_COLUMNS = ("attributes", *(f"attributes{i}" for i in range(1, 10)))


def attributes(row):
    """Parse literal keys only. Values may include bare nan/inf and tensor payloads."""
    values = {}
    for key in ATTRIBUTE_COLUMNS:
        text = (row.get(key) or "").strip()
        if not text:
            continue
        node = ast.parse(text, mode="eval").body
        require(isinstance(node, ast.Dict), f"{key}: expected attribute dictionary")
        for name, value in zip(node.keys, node.values):
            require(
                isinstance(name, ast.Constant) and isinstance(name.value, str),
                "expected string attribute name",
            )
            require(name.value not in values, f"duplicate attribute {name.value}")
            values[name.value] = value
    return values
