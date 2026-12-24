# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Discover an optional shared guide and read its PMU catalogue as data only."""

import json
import re
from pathlib import Path

RESOURCES = (
    "scripts/lookup_section.py",
    "scripts/lookup_metric.py",
    "scripts/inspect_collection.py",
    "scripts/inspect_csv.py",
    "scripts/inspect_summary.py",
    "scripts/inspect_hardware_info.py",
    "scripts/inspect_pipe_trace.py",
    "references/cli-usage.md",
    "references/collection-workflow.md",
    "references/advanced-sections.md",
    "references/metric-foundations.md",
    "references/data-availability.md",
    "references/summary.md",
    "assets/metric-catalog.json",
)


def describe_upstream(adapter, *, details):
    """Keep a partial installation's readable documentation discoverable."""
    info = {"upstream_hint": adapter.UPSTREAM_HINT}
    try:
        guide = adapter.upstream_skill(guide_only=True)
    except (OSError, ValueError, RuntimeError) as error:
        info["dependency_error"] = str(error)
        return info
    info["upstream_skill"] = str(guide)
    if not (guide.parent / "scripts/inspect_collection.py").is_file():
        info["dependency_error"] = "missing upstream scripts/inspect_collection.py"
    if details:
        info["upstream_resources"] = [
            name for name in RESOURCES if (guide.parent / name).is_file()
        ]
        info["metric_lookup"] = (
            "python scripts/prof.py tools npu-compute --metric [Section.]FIELD"
        )
    return info


def lookup(guide, query):
    """Return exact definitions from all matching sections, never an inferred mapping."""
    result = {
        "query": query,
        "provider": "npu-compute",
        "granularity": "PMU CSV: block_id + sub_block_id",
        "scope": "Ascend 950PR/950DT 上游指标目录。其他工具同名列的口径需另查。",
        "matches": [],
    }
    if not guide:
        return dict(
            result, status="unavailable", reason="missing shared tool-npu-compute Skill"
        )
    source = Path(guide).parent / "assets/metric-catalog.json"
    result["source"] = str(source)
    try:
        catalogue = json.loads(source.read_bytes())
        if not isinstance(catalogue, dict) or not isinstance(
            catalogue.get("sections"), dict
        ):
            raise TypeError("expected sections in metric catalogue")
        result["schema_version"] = catalogue.get("schema_version")
        return _fields(catalogue["sections"], query.strip(), result)
    except (OSError, TypeError, ValueError, RecursionError) as error:
        return dict(result, status="unavailable", reason=str(error))


# Formula notation in the v2 catalogue, not inferred from CSV header similarity.
SYMBOLS = {
    "C": "该行 AIC 或 AIV 总周期",
    "F_AIC": "AIC 有效频率 (MHz)",
    "F_AIV": "AIV 有效频率 (MHz)",
    "DataKB": "字节数 / 1024",
    "BW": "字节数 × 10⁶ / 1024³ / D。D 取混合核可用的 Task Log 时长，否则取本行时长 (µs)",
    "ActiveBW": "字节数 × 10⁶ / 1024³ / 活跃时长。活跃时长为该通路活跃周期 / 有效频率 (MHz)",
    "Usage": "100 × min(观测带宽, 最大带宽) / 最大带宽",
}


def _field_match(row, section, output_file, term):
    match = {**row, "section": section, "output_file": output_file}
    if term != row.get("name"):
        match["legacy_name"] = term
    return match


def _fields(sections, query, result):
    section, _, term = query.rpartition(".")
    candidates = []
    matches = []
    for name, definition in sections.items():
        fields = definition.get("fields") if isinstance(definition, dict) else None
        if not isinstance(fields, list):
            raise TypeError(f"invalid metric catalogue section: {name}")
        aliases = definition.get("legacy_field_names", {})
        if not isinstance(aliases, dict):
            raise TypeError(f"invalid legacy field mapping: {name}")
        for row in fields:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str):
                raise TypeError(f"missing field name: {name}")
            field = row["name"]
            legacy = aliases.get(field)
            if section in ("", name) and term and term in (field, legacy):
                matches.append(
                    _field_match(row, name, definition.get("output_file"), term)
                )
            elif term.casefold() in field.casefold() and (
                not section or section.casefold() in name.casefold()
            ):
                candidates.append(f"{name}.{field}")
    if matches:
        if result["schema_version"] == 2:
            tokens = set(
                re.findall(
                    r"[A-Za-z_]+",
                    " ".join(str(row.get("formula", "")) for row in matches),
                )
            )
            result["notation"] = {
                key: meaning for key, meaning in SYMBOLS.items() if key in tokens
            }
        return dict(result, status="ok", matches=matches)
    return dict(
        result,
        status="no_match",
        sections=list(sections),
        candidates=candidates[:12],
        candidate_count=len(candidates),
    )
