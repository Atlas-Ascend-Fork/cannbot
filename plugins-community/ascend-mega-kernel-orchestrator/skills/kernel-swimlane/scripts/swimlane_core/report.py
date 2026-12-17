# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Offline artifacts for one template or a portable dispatch bundle."""

import hashlib
from html import escape
from pathlib import Path

from .plan import dumped, expand, parse_plan
from .diagram import render_views
from .trace import make_trace
from .validate import as_bundle, check_input


def _validate_bundle(raw, delivery):
    source = None
    if delivery:
        # A single plan can be edited and rendered again from its own assets directory.
        if isinstance(raw, bytes):
            source = raw.decode("utf-8")
            raw = parse_plan(source.removeprefix("\ufeff"))
        if not isinstance(raw, dict) or raw.get("version") != 3:
            raise ValueError("render requires a v3 execution plan or bundle")
        if "templates" in raw:
            source = None
        raw = as_bundle(raw)
    templates = check_input(raw, expand)
    for checked in templates:
        if checked.status == "invalid":
            errors = [i for i in checked.diagnostics if i["severity"] == "error"]
            first = errors[0]
            raise ValueError(f"{first['code']}: {first['message']}")
        if checked.version == 1:
            raise ValueError(
                "legacy trace input has no execution DAG; provide a v3 execution plan"
            )
    return source, raw, templates


def _render_template(checked, plan, warnings, analysis, bundle, delivery, prefix):
    if checked.version == 3:
        from .export import make_event_trace
        from .viewer import render_event_views

        model = checked.model
        if "schedule_contract" in plan:
            warnings = list(
                dict.fromkeys(
                    [
                        *warnings,
                        *(
                            f"{d['code']}: {d['message']}"
                            for d in checked.diagnostics
                            if d["severity"] == "warning"
                        ),
                    ]
                )
            )
            model.warnings = warnings
        trace = make_event_trace(model)
        dag, swim, html = render_event_views(
            model,
            analysis,
            dumped,
            bundle=bundle and not delivery,
            prefix=prefix.as_posix() + "/" if delivery else "",
        )
    else:
        trace = make_trace(checked.legacy)
        dag, swim, html = render_views(plan, warnings, bundle=bundle)
    return trace, dag, swim, html, warnings


def _bundle_index(delivery, files, raw, rows, fragments, bundle, normalized):
    if delivery:
        from .viewer import delivery_page

        metadata = "".join(
            f'<meta name="asset-sha256" content="{hashlib.sha256(data.encode()).hexdigest()} {rel.as_posix()}">\n'
            for rel, data in files.items()
        )
        files[Path("DESIGN.html")] = delivery_page(
            raw["title"], rows, fragments, metadata
        )
    elif bundle:
        title = escape(raw["title"])
        links = "".join(
            f'<tr><td><a href="{escape(key)}/index.html">{escape(label)}</a></td><td>{escape(when)}</td></tr>'
            for key, label, when in rows
        )
        files[Path("index.html")] = (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta '
            'name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{title}</title><style>body{{max-width:72rem;margin:3rem auto;"
            f"padding:0 1rem;font:16px/1.6 system-ui;color:#23383d}}"
            f"table{{border-collapse:collapse;width:100%}}th,td{{text-align:left;"
            f"padding:12px;border-bottom:1px solid #ccd7d7}}a{{color:#126475}}</style>"
            f"<main><h1>{title}</h1><table><tr><th>执行模板</th><th>适用条件</th></tr>{links}</table></main></html>"
        )
        files[Path("design.json")] = dumped(
            dict(version=raw["version"], title=raw["title"], templates=normalized)
        )


def build(raw, *, delivery=False):
    source, raw, templates = _validate_bundle(raw, delivery)

    bundle = "templates" in raw
    files, rows, normalized, notices, fragments = {}, [], [], [], []
    for index, checked in enumerate(templates):
        plan, warnings, analysis = checked.plan, checked.warnings, checked.analysis
        slug = plan["id"]
        prefix = Path(slug) if bundle else Path()
        if delivery:
            prefix = Path("assets") / prefix
        trace, dag, swim, html, warnings = _render_template(
            checked, plan, warnings, analysis, bundle, delivery, prefix
        )

        if delivery:
            fragments.append(html)
            files[prefix / "plan.json"] = source or dumped(raw["templates"][index])
        else:
            files[prefix / "index.html"] = html
        files.update(
            {
                prefix / "dag.svg": dag,
                prefix / "schedule.svg": swim,
                prefix / "schedule.trace.json": dumped(trace),
                prefix / "design.json": dumped(plan),
                prefix / "schedule.analysis.json": dumped(analysis),
            }
        )
        rows.append((slug, plan["title"], plan["when"]))
        normalized.append(plan)
        notices.extend(f"{slug}: {w}" for w in warnings)
    _bundle_index(delivery, files, raw, rows, fragments, bundle, normalized)

    return files, notices


def check_delivery_paths(root, files):
    """Refuse redirected output and stale templates before touching the report."""
    for rel in files:
        path = root / rel
        bad_file = path.exists() and not path.is_file()
        bad_parent = path.parent.exists() and not path.parent.is_dir()
        if path.resolve() != path or bad_file or bad_parent:
            raise ValueError(f"unsafe delivery path: {rel}")
    for plan in (root / "assets").glob("*/plan.json"):
        if plan.relative_to(root) not in files:
            raise ValueError(
                f"stale template {plan.parent.name}: use a new --out directory"
            )
