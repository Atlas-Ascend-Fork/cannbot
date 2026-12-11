#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Prove a TTK ONNX-route run was served by the custom operator package.

Three evidence sources are combined:

* TTK result CSV: kernel names recorded in every ``*_kernel_details`` column
  (JSON list entries keyed by ``name`` or ``kernel_name``; a ``"name": "..."``
  regex is the fallback for malformed JSON).
* TTK execution log: ``Aicore kernel generate bin_name: <name>`` lines.
* vendor metadata: every ``vendor/op_impl/**/*.json`` ``kernelName``,
  ``binFileName``, ``sha256`` and ``kernelList[].kernelName`` value.

Matching is whole-token (``(?<![A-Za-z0-9_])token(?![A-Za-z0-9_])``), so a
substring hit is never accepted. A vendor metadata entry only counts as proof
when it is vendor-specific: the bare OpType is a built-in hit, while an entry
that starts with ``<optype>_`` and carries a suffix of at least 9 characters
(counting the separating underscore) or an 8+ hex run is accepted.

Exit codes: 0 proven; 1 evidence/environment defect; 2 not proven (built-in
or ambiguous evidence).
"""

import argparse
import csv
import json
import logging
import re
import sys
from pathlib import Path

LOG = logging.getLogger(__name__)

KERNEL_NAME_RE = re.compile(r"Aicore kernel generate bin_name:\s*(\S+)")
JSON_NAME_RE = re.compile(r'"name"\s*:\s*"([^"]+)"')
DETAIL_SUFFIX = "_kernel_details"
VENDOR_META_KEYS = ("kernelName", "binFileName", "sha256")
MIN_VENDOR_SUFFIX = 9
MIN_HASH_HEX = 8
HASH_RE = re.compile(rf"[0-9a-fA-F]{{{MIN_HASH_HEX},}}")


def _token_match(text, token):
    """Match token only at whole-token boundaries (no substring hits)."""
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(token) + r"(?![A-Za-z0-9_])"
    return re.search(pattern, text) is not None


def _names_from_items(items):
    names = []
    for item in items:
        if isinstance(item, dict):
            name = item.get("name") or item.get("kernel_name")
            if name:
                names.append(str(name))
    return names


def _names_from_details(raw):
    raw = raw.strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return JSON_NAME_RE.findall(raw)
    if isinstance(data, list):
        return _names_from_items(data)
    if isinstance(data, dict):
        return _names_from_items([data])
    return []


def _result_names(path):
    names = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        columns = [
            column
            for column in (reader.fieldnames or [])
            if column.endswith(DETAIL_SUFFIX)
        ]
        if not columns:
            return names
        for row in reader:
            for column in columns:
                names.extend(_names_from_details(row.get(column) or ""))
    return names


def _log_names(path):
    names = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            match = KERNEL_NAME_RE.search(line)
            if match:
                names.append(match.group(1))
    return names


def _meta_from_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    meta = set()
    for key in VENDOR_META_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value:
            meta.add(value)
    for item in data.get("kernelList") or []:
        if isinstance(item, dict):
            name = item.get("kernelName")
            if name:
                meta.add(str(name))
    return meta


def _vendor_meta(vendor):
    root = Path(vendor) / "op_impl"
    if not root.is_dir():
        return set()
    meta = set()
    for path in root.rglob("*.json"):
        meta.update(_meta_from_json(path))
    return meta


def _is_vendor_specific(entry, optype):
    """Return True only for metadata that names a vendored, non-built-in kernel."""
    low_entry = entry.lower()
    low_optype = optype.lower()
    if low_entry == low_optype:
        return False
    if low_entry.startswith(low_optype + "_"):
        suffix_len = len(entry) - len(optype)  # includes the separating underscore
        return suffix_len >= MIN_VENDOR_SUFFIX or HASH_RE.search(entry) is not None
    return HASH_RE.search(entry) is not None


def _has_unique_vendor_entry(vendor_meta, optype):
    low_optype = optype.lower()
    for entry in vendor_meta:
        if not entry.lower().startswith(low_optype + "_"):
            continue
        if _is_vendor_specific(entry, optype):
            return True
    return False


def _unique_verdict(optype, result_names, vendor_meta):
    result_match = any(_token_match(name, optype) for name in result_names)
    vendor_match = _has_unique_vendor_entry(vendor_meta, optype)
    if result_match and vendor_match:
        LOG.info(
            "[check-origin] PASS: unique OpType %s has result evidence and a "
            "vendor-specific kernel metadata entry",
            optype,
        )
        return 0
    if not result_match:
        detail = "result kernel evidence"
    else:
        detail = "a vendor-specific '<optype>_' metadata entry"
    LOG.warning(
        "[check-origin] NOT-PROVEN: unique OpType %s lacks %s; treat as "
        "built-in or unproven",
        optype,
        detail,
    )
    return 2


def _metadata_verdict(optype, result_names, log_names, vendor_meta):
    haystack = "\n".join(log_names + result_names)
    for entry in sorted(vendor_meta):
        if _is_vendor_specific(entry, optype) and _token_match(haystack, entry):
            LOG.info(
                "[check-origin] PASS: vendor metadata %r appears in the "
                "execution evidence",
                entry,
            )
            return 0
    LOG.warning(
        "[check-origin] NOT-PROVEN: no vendor-specific kernel metadata matches "
        "the execution evidence; treat as built-in or unproven"
    )
    return 2


def _main(args):
    missing = []
    for flag, value in (
        ("--result", args.result),
        ("--log", args.log),
        ("--vendor", args.vendor),
        ("--optype", args.optype),
    ):
        if not value:
            missing.append(flag)
    if missing:
        LOG.error(
            "[check-origin] FAIL: missing required argument(s): %s",
            ", ".join(missing),
        )
        return 1
    if not (Path(args.vendor) / "op_impl").is_dir():
        LOG.error(
            "[check-origin] FAIL: vendor op_impl metadata missing under %s; "
            "environment or deployment defect",
            args.vendor,
        )
        return 1
    try:
        result_names = _result_names(args.result)
        log_names = _log_names(args.log)
    except OSError as exc:
        LOG.error("[check-origin] FAIL: cannot read evidence: %s", exc)
        return 1
    vendor_meta = _vendor_meta(args.vendor)
    if not vendor_meta:
        LOG.error(
            "[check-origin] FAIL: no kernel metadata found under %s/op_impl; "
            "environment or deployment defect",
            args.vendor,
        )
        return 1
    if not result_names and not log_names:
        LOG.error("[check-origin] FAIL: no executed kernel evidence found")
        return 1
    if args.unique_optype:
        return _unique_verdict(args.optype, result_names, vendor_meta)
    return _metadata_verdict(args.optype, result_names, log_names, vendor_meta)


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--result", default="", help="TTK result CSV")
    parser.add_argument("--log", default="", help="TTK ONNX execution log")
    parser.add_argument("--vendor", default="", help="installed vendor directory")
    parser.add_argument("--optype", default="", help="tested CANN OpType")
    parser.add_argument(
        "--unique-optype",
        action="store_true",
        help="treat the OpType as package-unique: require result token evidence "
        "plus a vendor '<optype>_' metadata entry",
    )
    return parser.parse_args(argv)


def main(argv=None):
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    return _main(_parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
