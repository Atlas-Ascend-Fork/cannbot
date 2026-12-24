# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read-only catalogue, context preview and opt-in native help queries."""

import importlib.metadata
import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path

import report_contract as contract


def add_parser(subparsers):
    cli = subparsers.add_parser(
        "tools", help="List profilers or explain a prepare context", allow_abbrev=False
    )
    cli.add_argument("name", nargs="*", help="Tool ID or alias, e.g. msprof op")
    cli.add_argument(
        "--context", type=Path, help="Preview a prepare request without binding"
    )
    cli.add_argument(
        "--probe", action="store_true", help="Query native help and preset lists"
    )
    cli.add_argument(
        "--metric",
        metavar="FIELD",
        help="Look up [Section.]FIELD in the local npu-compute PMU catalogue",
    )
    cli.set_defaults(handler=describe)


def _safe_value(key, value):
    # No runner, environment, custom paths or arbitrary option payloads in a preview.
    if key in ("options", "extra_options"):
        if not isinstance(value, list):
            return "…"
        public = {"--task-time", "--ai-core", "--ascendcl", "--sys-lp", "--aic-metrics"}
        shown = []
        for opt in value:
            if not isinstance(opt, str) or not re.fullmatch(r"--[\w-]+=.*", opt):
                shown.append("…")
                continue
            flag = opt.partition("=")[0]
            shown.append(opt if flag in public else flag + "=…")
        return shown
    if key == "sections" and isinstance(value, list):
        return [s for s in value if isinstance(s, str)]
    if key != "tool" and isinstance(value, (str, int, float, bool)):
        return value
    return "…"


def _preview(name, fields, options, local, defaults, standard):
    used = set(fields).intersection(options)
    output = {**defaults, **{k: _safe_value(k, options[k]) for k in sorted(used)}}
    if name == "msopprof" and "set" in used and "aic_metrics" not in used:
        output.pop("aic_metrics", None)
    sources = {k: "default" for k in output}
    for key in used:
        sources[key] = "per_tool" if key in local else "shared"
        if key == "warmup" and key not in local and standard.get("warmup") is not None:
            sources[key] = "performance_standard"
    result = {"effective": output, "source": sources}
    unused = sorted(set(options).difference(fields))
    if unused:
        result["unconsumed"] = unused
    notes = []
    if name == "msopprof" and "launch_count" in output:
        count = output.get("launch_count")
        if type(count) is not int or not 1 <= count <= 5000:
            notes.append("launch_count 超出已知范围 1–5000，详见当前 CLI 帮助")
        if "set" in output and (
            "aic_metrics" in output or output.get("replay_mode") == "range"
        ):
            notes.append("计时封装的 set 与 aic_metrics、range 重放互斥")
    if notes:
        result["notes"] = notes
    return result


def _prefix(name, alias, configured):
    # A context may come from another run. It must never choose what we execute.
    if name in ("msprof", "msopprof"):
        finder = contract.backend({"provider": name}).tools.find_tool
        path = finder("msprof" if alias == "msprof op" else None)
        if configured is not None and (
            not isinstance(configured, str) or finder(configured) != path
        ):
            raise ValueError(
                "context tool differs from the environment CLI; not probed"
            )
        return path if isinstance(path, list) else [path]
    path = shutil.which(name)
    if not path:
        raise ValueError(f"{name} unavailable in PATH")
    return [str(Path(path).resolve())]


def _npusim_help(result, read):
    for sub in ("record", "report"):
        text = read(sub, "--help")
        result[sub] = {"options": sorted(set(re.findall(r"--[\w-]+", text)))}
        match = re.search(r"features\s*\(default:\s*([\w,\s-]+)\)", text)
        if match:
            result[sub]["default_features"] = re.sub(r"\s", "", match[1]).split(",")
    result["prof_ca_features_if_unspecified"] = (
        "--feature-list="
        if "--feature-list" in result["record"]["options"]
        and "CANNSIM_COLLECT" not in os.environ
        and not os.environ.get("BIPROF_OPTS")
        else "environment or CLI default"
    )
    try:
        result["python_cannsim_version"] = importlib.metadata.version("cannsim")
    except importlib.metadata.PackageNotFoundError:
        pass
    spec = importlib.util.find_spec("npusim")
    if spec:
        result["python_npusim"] = spec.origin


def _compute_help(result, read, text):
    if "--list-sections" in text:
        result["sections"] = read("--list-sections").split()
    if "--list-sets" in text:
        sets = {}
        for line in read("--list-sets").splitlines():
            if line.endswith(":"):
                current = sets[line.strip()[:-1]] = []
            elif sets and line.strip():
                current.append(line.strip())
        result["sets"] = sets


def _msopprof_help(result, read, text):
    if "--version" in text:
        version = re.search(r"(?im)^msopprof\s+(\S+)", read("--version"))
        if version:
            result["version"] = version[1]
    warmup = re.search(r"--warm-up[^\n]*default:\s*(\d+)", text)
    if warmup:
        result["default_warmup"] = int(warmup[1])
    if "--list-sets" in text:
        listing = read("--list-sets")
        metrics = re.findall(r"Set:\s*(\w+)\s+Expanded metrics:\s*([^\n]+)", listing)
        sets = {}
        for key, members in metrics:
            sets[key] = [member.strip() for member in members.split(",")]
        result["sets"] = sets


def _native(name, alias, options):
    prefix = _prefix(name, alias, options.get("tool"))
    result = {"command": prefix, "status": "ok"}
    errors = {}

    def read(*args):
        try:
            run = subprocess.run(
                [*prefix, *args],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=15,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            errors[" ".join(args)] = type(error).__name__
            return ""
        if run.returncode:
            errors[" ".join(args)] = f"exit {run.returncode}"
            return ""
        return run.stdout + run.stderr

    if name == "npusim":
        _npusim_help(result, read)
    else:
        text = read("--help")
        result["options"] = sorted(set(re.findall(r"--[A-Za-z][\w-]*", text)))
        if name == "npu-compute":
            _compute_help(result, read, text)
        elif name == "msopprof":
            _msopprof_help(result, read, text)
    if errors:
        failed_help = sum(k.endswith("--help") for k in errors)
        result["errors"] = errors
        result["status"] = (
            "unavailable"
            if failed_help == (2 if name == "npusim" else 1)
            else "partial"
        )
    return result


def _add_preview(info, name, entry, options, preview):
    fields = entry["context_fields"]
    shared, local, mode, standard = preview
    defaults = info["prepare_defaults"]
    info.update(_preview(name, fields, options, local or {}, defaults, standard))
    if name == "npu-compute":
        try:
            contract.report_adapter(name).capture_sections(options)
        except ValueError as error:
            info["prepare_error"] = str(error)
    if local is not None and mode == "replace":
        diff = {
            k: _safe_value(k, shared[k])
            for k in fields
            if k in shared and k not in local
        }
        if diff:
            info["would_inherit"] = diff


def _describe_one(name, entry, alias, probe, options, preview):
    info = {
        k: entry[k]
        for k in ("summary", "aliases", "measurement", "kind", "outputs", "guide")
        if k in entry
    }
    if not contract.is_builtin(name):
        return info
    defaults = {}
    if name in ("msopprof", "msprof"):
        adapter = contract.backend({"provider": name})
        defaults = {
            k: v for k, v in adapter.PROTOCOL.items() if k in entry["context_fields"]
        }
        if options.get("purpose") == "simulation":
            defaults = {}
        info["script"] = str(adapter.TOOL_SCRIPT.relative_to(contract.ROOT))
    if name == "npusim":
        defaults = {"chip": 1}
        info["script"] = "tools/tool-npusim/scripts/npusim_tools.py"
    if name == "npu-compute":
        adapter = contract.report_adapter(name)
        from npu_compute_tools import SECTIONS

        defaults = {"sections": adapter.capture_sections({}), "cache_control": "none"}
        info["diagnostic_sections"] = sorted(SECTIONS)
        info["capture"] = (
            "tools/tool-npu-compute/scripts/capture.py native --section NAME [--section NAME] --out DIR -- APP [ARGS]"
        )
        info["section_scope"] = (
            "专项分析限 diagnostic_sections。native 可选本机 --list-sections 所列项，Communication 使用 application。"
        )
        info["script"] = "tools/tool-npu-compute/scripts/npu_compute_tools.py"
        from prof_metric_info import describe_upstream

        info.update(describe_upstream(adapter, details=bool(alias) or probe))
    info["prepare_defaults"] = defaults
    if preview:
        _add_preview(info, name, entry, options, preview)
    if probe:
        try:
            info["native"] = _native(name, alias, options)
        except (OSError, ValueError, ImportError) as error:
            info["native"] = {"status": "unavailable", "reason": str(error)}
    return info


def _names(request, alias, context):
    tools, selected, shared, by_tool, mode, _ = request
    if not alias:
        return selected if context else list(tools)

    names = [
        n
        for n, entry in tools.items()
        if alias == n or alias in entry.get("aliases", ())
    ]
    if not names:
        raise ValueError(
            "unknown or inactive tool; use tools to list the current registry"
        )
    for name in names:
        if name not in selected:
            contract.check_route(name, shared, by_tool.get(name), mode)
    return names


def _context_summary(output, request):
    tools, selected, shared, by_tool, mode, _ = request
    known = set()
    for name in selected:
        known.update(tools.get(name, {}).get("context_fields", ()))
    unused = set(shared) - known
    if unused:
        output["unused_shared"] = sorted(unused)
    output.update(
        per_tool_mode=mode,
        prepare_selected=selected,
        unused_per_tool=sorted(set(by_tool) - set(selected)),
    )


def _metric(name, info, metric):
    from prof_metric_info import lookup

    if name == "npu-compute":
        return lookup(info.get("upstream_skill"), metric)
    return {
        "query": metric,
        "status": "unsupported",
        "reason": "此工具的指标定义见 guide。npu-compute 的同名指标可能采用其他口径。",
    }


def _tool_info(request, name, alias, probe, standard):
    entry = request.tools[name]
    local = request.per_tool.get(name)
    options = contract.child_options(entry, request.shared, local, request.mode)
    preview = None
    if standard is not None:
        preview = (request.shared, local, request.mode, standard)
    try:
        return _describe_one(
            name,
            entry,
            alias,
            probe,
            request.shared if options is None else options,
            preview,
        )
    except (OSError, ValueError, ImportError) as error:
        return {"guide": entry["guide"], "dependency_error": str(error)}


def describe(args):
    data = contract.read_context(args.context)
    request = contract.resolve_request(data)
    alias = " ".join(args.name)
    metric = getattr(args, "metric", None)
    if metric is not None and not alias and not args.context:
        alias = "npu-compute"
    names = _names(request, alias, args.context)
    results = {}
    output = {"status": "ok", "tools": results}
    standard = None
    if args.context:
        standard = request.standard
        if "tools" in data or data.get("purpose") == "simulation":
            standard = {}
        _context_summary(output, request)
    else:
        output["prepare_default"] = request.selected
        output.update(contract.catalogue_metadata(include_related=not alias))
    if args.probe:
        output.update(cann_home=os.environ.get("ASCEND_HOME_PATH"), device="not_probed")
    for name in names:
        if name not in request.tools:
            results[name] = {"status": "not_registered"}
            output["status"] = "partial"
            continue
        info = _tool_info(request, name, alias, args.probe, standard)
        if metric is not None:
            info["metric"] = _metric(name, info, metric)
            if info["metric"]["status"] != "ok":
                output["status"] = "partial"
        results[name] = info
        if (
            "dependency_error" in info
            or "prepare_error" in info
            or info.get("native", {}).get("status", "ok") != "ok"
        ):
            output["status"] = "partial"
    return output
