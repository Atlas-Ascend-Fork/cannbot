# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Cost identities, evidence and clock arithmetic shared by the CLI and adapters."""

import hashlib
import json
import os
import tempfile
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path


SCOPES = {"formula", "service", "window", "plan"}
EVIDENCE = {"calibrated", "analytical", "lower_bound", "proxy", "unknown", "synthetic"}
ENGINES = {
    "MTE2": "MTE2",
    "MTE1": "MTE1",
    "MAD": "MAD",
    "M": "MAD",
    "CUBE": "MAD",
    "MMAD": "MAD",
    "FIXP": "FIXP",
    "FIX": "FIXP",
    "VF": "VF",
    "VEC": "VF",
    "MTE3": "MTE3",
    "SCALAR": "SCALAR",
}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = temp.name
        try:
            temp.write(content.encode())
            temp.close()
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def number(value, label, positive=False):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{label}: expected a decimal") from None
    invalid = not result.is_finite() or result < 0
    if invalid or (positive and not result):
        raise ValueError(
            f"{label}: expected a finite {'positive' if positive else 'nonnegative'} value"
        )
    return result


def cycles(value, unit, source_mhz, reference_mhz):
    with localcontext() as context:
        context.prec = 40
        amount = number(value, "source value")
        reference = number(reference_mhz, "reference frequency", positive=True)
        if unit == "us":
            return amount * reference
        if unit == "cycle":
            return (
                amount
                * reference
                / number(source_mhz, "source frequency", positive=True)
            )
    raise ValueError(f"unknown source unit: {unit}")


def fields(item, allowed, required=()):
    if not isinstance(item, dict):
        raise ValueError("expected a JSON object")
    extra, missing = set(item) - set(allowed), set(required) - set(item)
    if extra or missing:
        raise ValueError(
            f"unexpected fields {sorted(extra)}; missing fields {sorted(missing)}"
        )


result_fields = (
    "request_id",
    "scope",
    "ref",
    "hardware",
    "comparison",
    "tiling_signature",
)


def _validate_hardware(row):
    fields(
        row["hardware"],
        {"variant", "reference_frequency_mhz", "snapshot"},
        {"variant", "reference_frequency_mhz"},
    )
    if not isinstance(row["hardware"]["variant"], str):
        raise ValueError("hardware.variant must be a string")
    number(
        row["hardware"]["reference_frequency_mhz"], "reference frequency", positive=True
    )


def normalize(row):
    fields(
        row,
        {
            "request_id",
            "scope",
            "hardware",
            "ref",
            "work",
            "comparison",
            "tiling_signature",
        },
        {"request_id", "scope", "hardware", "work"},
    )
    if not isinstance(row["request_id"], str) or not row["request_id"].strip():
        raise ValueError("request_id must be a nonempty string")
    if row["scope"] not in SCOPES:
        raise ValueError("unknown scope")
    if "tiling_signature" in row:
        value = row["tiling_signature"]
        bound = row["scope"] == "service" and "ref" in row
        valid_hash = (
            isinstance(value, str)
            and len(value) == 64
            and all(c in "0123456789abcdef" for c in value)
        )
        if not bound or not valid_hash:
            raise ValueError(
                "tiling_signature requires a bound service and a SHA-256 hex digest"
            )
    _validate_hardware(row)

    if "ref" in row:
        fields(
            row["ref"],
            {"template", "revision", "task", "event", "core"},
            {"template", "revision", "task", "event", "core"},
        )
        if not all(isinstance(value, str) and value for value in row["ref"].values()):
            raise ValueError("ref identities must be nonempty strings")
    if "comparison" in row and not isinstance(row["comparison"], str):
        raise ValueError("comparison must be a string")
    canonical(row)
    return row


def signature(row, source):
    work = {k: v for k, v in row["work"].items() if k != "charge_id"}
    identity = {
        "scope": row["scope"],
        "hardware": row["hardware"],
        "work": work,
        "source": source,
    }
    if "tiling_signature" in row:
        identity["tiling_signature"] = row["tiling_signature"]
    return digest(identity)


def unknown(row, error, status="unknown"):
    return {
        **{
            k: row[k]
            for k in ("request_id", "scope", "ref", "hardware", "comparison")
            if k in row
        },
        "status": status,
        "evidence": "unknown",
        "reason": str(error)[:1200],
    }


def cached_estimate(row, source, cache, evaluate):
    key = signature(row, source)
    path = cache / "cost-cache" / (key + ".json")
    try:
        stored = read_json(path)
        if (
            stored["cost_id"] != key
            or stored["tool"] != source
            or stored["status"] != "ok"
        ):
            raise ValueError("stale cache")
        hit = True
    except (OSError, ValueError, KeyError, TypeError):
        result = evaluate()
        stored = {"status": "ok", "cost_id": key, "tool": source, **result}
        write_json(path, stored)
        hit = False
    stored = {
        **stored,
        **{k: row[k] for k in result_fields if k in row},
        "cache_hit": hit,
    }
    if "charge_id" in row["work"]:
        stored["charge_id"] = row["work"]["charge_id"]
    return stored
