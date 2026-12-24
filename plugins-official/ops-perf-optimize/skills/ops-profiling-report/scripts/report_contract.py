# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Tool-independent plugin boundary for profiling preparation and evidence."""

import argparse
from copy import deepcopy
import hashlib
import importlib
import importlib.util
import json
import os
import re
from pathlib import Path
import statistics
import subprocess
import sys
from typing import NamedTuple

if __name__ == "__main__" and sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import device_lease
from report_common import operation, timed, receipt, require

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "profilers.json"
COMPARISON_KIND = "profile_comparison"


INVENTORY_FIELDS = (
    "status",
    "launch_count",
    "target_layout",
    "target_count",
    "reviewed",
    "measurement",
    "next_action",
)


def load_registry():
    """Read profiler entries and optional related guides without probing tools."""
    config = json.loads(CONFIG.read_text())
    entries = config["tools"]
    on_request = config.get("on_user_request", [])
    names = [entry["id"] for entry in entries + on_request]
    if (
        not entries
        or any(not isinstance(name, str) or not name for name in names)
        or len(names) != len(set(names))
    ):
        raise ValueError("profiling tools must have unique nonempty IDs")
    return (
        {entry["id"]: entry for entry in entries},
        {entry["id"]: entry for entry in on_request},
        config.get("related_skills", {}),
    )


_TOOLS, _ON_USER_REQUEST, _RELATED_SKILLS = load_registry()
_BACKENDS = {
    name: str((ROOT / entry["adapter"]).resolve())
    for name, entry in _TOOLS.items()
    if entry.get("adapter") and entry.get("kind") != "diagnostic"
}
_MODULES = {}


def catalogue_metadata(include_related):
    """Return a copy of the public on-demand tool and guide metadata."""
    result = {"on_user_request": list(_ON_USER_REQUEST)}
    if include_related and _RELATED_SKILLS:
        result["related_skills"] = dict(_RELATED_SKILLS)
    return result


def is_builtin(name):
    return name in _TOOLS


def simulation_provider(soc):
    """Route by the SDK product family, keeping the full SKU for the specialist."""
    match = re.fullmatch(
        r"Ascend(\d{3})(?:[A-Za-z][A-Za-z0-9-]*)?(?:_[A-Za-z0-9]+)?", str(soc), re.I
    )
    if not match:
        raise ValueError(
            "simulation requires an Ascend target_soc, e.g. Ascend950PR_9579"
        )
    return "npusim" if int(match[1]) >= 950 else "msopprof"


def read_context(context):
    if isinstance(context, (str, Path)):
        context = json.loads(Path(context).read_bytes())
    if context is None:
        return {}
    if not isinstance(context, dict):
        raise ValueError("profiling context must be an object")
    return context


def registrations(context=None):
    """Include private tools only for the current task's explicit user request."""
    requested = read_context(context).get("user_requested_tools", [])
    if not isinstance(requested, list) or any(
        not isinstance(name, str) or name not in _ON_USER_REQUEST for name in requested
    ):
        raise ValueError(
            "user_requested_tools must list configured on-request tool IDs"
        )
    tools = _TOOLS.copy()
    for name in requested:
        tools[name] = _ON_USER_REQUEST[name]
    return tools


def is_diagnostic(provider, tools=None):
    registry = _TOOLS if tools is None else tools
    return registry[provider].get("kind") == "diagnostic"


def backend(value=None):
    value = value or {}
    name = value.get("provider") or value.get("protocol", {}).get("profiler")
    if name is None:
        meters = [name for name in _TOOLS if not is_diagnostic(name)]
        if len(meters) != 1:
            raise ValueError("select a profiling tool from the configured plugins")
        name = meters[0]
    if name in _TOOLS and is_diagnostic(name):
        raise ValueError(f"inactive timing provider {name}: diagnostic reports only")
    if name not in _BACKENDS:
        raise ValueError(f"unsupported or inactive profiling provider: {name}")
    return _load_adapter(_BACKENDS[name])


def _load_adapter(location):
    if location not in _MODULES:
        if Path(location).is_absolute():
            module_name = (
                "_profiling_" + hashlib.sha256(location.encode()).hexdigest()[:16]
            )
            spec = importlib.util.spec_from_file_location(module_name, location)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        else:
            module = importlib.import_module(location)
        _MODULES[location] = module
    return _MODULES[location]


def report_adapter(provider, tools=None):
    """Resolve the adapter for a configured specialist; guide-only tools have none."""
    registry = _TOOLS if tools is None else tools
    if provider not in registry:
        raise ValueError(f"report provider is not configured: {provider}")
    if location := registry[provider].get("report_adapter"):
        return _load_adapter(str((ROOT / location).resolve()))
    return backend({"provider": provider}) if provider in _BACKENDS else None


def _measurement_tools(data: dict) -> list[str]:
    if "tools" in data:
        raise ValueError("select either a measurement or explicit tools")
    measurement = data["measurement"]
    selected = [
        key
        for key, entry in _TOOLS.items()
        if not is_diagnostic(key) and entry.get("measurement") == measurement
    ]
    if not isinstance(measurement, str) or len(selected) != 1:
        raise ValueError(f"expected one configured tool for measurement: {measurement}")
    return selected


def _selected_tools(data: dict) -> list[str]:
    selected = data.get(
        "tools",
        [name for name in _TOOLS if not is_diagnostic(name)],
    )
    if data.get("purpose") == "simulation":
        if "measurement" in data or "per_tool" in data:
            raise ValueError("request a simulation separately from board measurements")
        selected = data.get("tools", [simulation_provider(data.get("target_soc"))])
    if "measurement" in data:
        selected = _measurement_tools(data)
    if (
        not isinstance(selected, list)
        or not selected
        or any(not isinstance(name, str) for name in selected)
    ):
        raise ValueError("tools must select one or more configured IDs")
    if len(set(selected)) != len(selected):
        raise ValueError("tools must select one or more configured IDs")
    return list(dict.fromkeys(selected + data.get("user_requested_tools", [])))


def _binding_for(
    name: str,
    tools: dict,
    shared_context: dict,
    child_context: dict | None,
) -> dict:
    guide = (ROOT / tools[name]["guide"]).resolve()
    if not guide.is_file():
        raise ValueError(f"profiling guide missing: {guide}")
    diagnostic = (
        name in _TOOLS and is_diagnostic(name) and tools[name].get("report_adapter")
    )
    if name in _BACKENDS or diagnostic:
        if child_context is None:
            child_context = shared_context.copy()
        binding = report_adapter(name).prepare(child_context)
    else:
        report_context = (
            {**shared_context, **(child_context or {})}
            if is_diagnostic(name, tools)
            else {}
        )
        binding = {"execution_mode": "skill", "report_context": report_context}
    binding["provider"] = name
    binding.setdefault("report_context", {})["tool_skill"] = str(guide)
    if name in _TOOLS:
        binding["report_context"]["pipeline_script"] = str(
            ROOT / "scripts/pipeline_metrics.py"
        )
    return binding


def reduce_samples(values, statistic="median"):
    return {"median": statistics.median, "mean": statistics.fmean, "min": min}[
        statistic
    ](values)


def check_standard(plan, standard):
    """Check only measurement properties. Changes to objectives never force recapture."""
    protocol = plan["protocol"]
    provider = plan.get("provider") or protocol["profiler"]
    measurement = _TOOLS[provider]["measurement"]
    if standard.get("measurement", "auto") not in ("auto", measurement):
        raise ValueError("timing provider differs from current performance standard")
    warmup = standard.get("warmup")
    if warmup is not None and protocol.get("warmup", 0) != warmup:
        raise ValueError("warmup differs from current performance standard")
    cache = standard.get("cache", "auto")
    if cache != "auto":
        actual = (
            "clear_l2"
            if protocol.get("replay_mode") in ("kernel", "range")
            else "preserve"
        )
        if actual != cache:
            raise ValueError("cache protocol differs from current performance standard")


def capabilities(tools, requested):
    """Cache CLI discovery only for the same binary, prefix and environment."""
    executable = tools.find_tool(requested)
    cache = device_lease.probes()
    if cache is None:
        return tools.capabilities(executable)
    prefix = tuple(executable) if isinstance(executable, list) else (executable,)
    lookup = (tools.__name__, prefix, tuple(sorted(os.environ.items())))
    if lookup in cache:
        found = cache[lookup]
        if receipt(found["tool"]["path"]) == found["tool"]:
            return deepcopy(found)
    result = tools.capabilities(executable)
    cache[lookup] = deepcopy(result)
    return result


def prepare(context=None):
    with timed("prepare_seconds"):
        return _prepare(context)


class ResolvedRequest(NamedTuple):
    tools: dict
    selected: list
    shared: dict
    per_tool: dict
    mode: str
    standard: dict


def resolve_request(context=None):
    """Resolve the request without running any tool or probing a device."""
    data = dict(read_context(context))
    mode = data.pop("per_tool_mode", "replace")
    if mode not in ("replace", "inherit"):
        raise ValueError("per_tool_mode must be replace or inherit")
    per_tool = data.get("per_tool", {})
    if not isinstance(per_tool, dict) or any(
        not isinstance(v, dict) for v in per_tool.values()
    ):
        raise ValueError("per_tool must map tool IDs to context objects")
    if data.get("batch") or any(c.get("batch") for c in per_tool.values()):
        raise ValueError(
            "batch timing was removed; run each case in an independent application process"
        )
    standard = data.pop("performance_standard", {})
    require(isinstance(standard, dict), "performance_standard must be an object")
    if standard and not ("tools" in data or data.get("purpose") == "simulation"):
        if standard.get("measurement", "auto") != "auto":
            data.setdefault("measurement", standard["measurement"])
        elif standard.get("cache") in ("preserve", "clear_l2"):
            data.setdefault(
                "measurement",
                "invocation_timing"
                if standard["cache"] == "preserve"
                else "kernel_timing",
            )
        if standard.get("warmup") is not None:
            data["warmup"] = standard["warmup"]
    tools = registrations(data)
    selected = _selected_tools(data)
    shared_context = {
        key: value
        for key, value in data.items()
        if key not in ("tools", "per_tool", "user_requested_tools", "measurement")
    }
    # Route all children before any adapter runs. A board-only adapter's field
    # projection may drop purpose/target_soc, but must not turn a simulation into a capture.
    for name in selected:
        check_route(name, shared_context, per_tool.get(name), mode)
    return ResolvedRequest(tools, selected, shared_context, per_tool, mode, standard)


def check_route(name, shared, local, mode):
    if name not in _TOOLS:
        return
    context = shared
    if local is not None:
        context = {**shared, **local} if mode == "inherit" else local
    if context.get("purpose") == "simulation":
        provider = simulation_provider(context.get("target_soc"))
        if provider != name:
            raise ValueError(f"simulation for {context['target_soc']} uses {provider}")


def child_options(entry, shared, local, mode):
    """Legacy children replace the shared context. Opt-in projection is tool-specific."""
    if mode == "replace" or "context_fields" not in entry:
        return local
    inherited = {key: shared[key] for key in entry["context_fields"] if key in shared}
    return {**inherited, **(local or {})}


def _prepare(context=None):
    tools, selected, shared, per_tool, mode, standard = resolve_request(context)
    for name in selected:
        if name not in tools:
            raise ValueError(f"profiling tool is not configured: {name}")
    bindings = [
        _binding_for(
            name,
            tools,
            shared,
            child_options(tools[name], shared, per_tool.get(name), mode),
        )
        for name in selected
    ]
    if standard:
        for binding in bindings:
            if binding["provider"] in _BACKENDS and "protocol" in binding:
                check_standard(binding, standard)
    return bindings[0] if len(bindings) == 1 else {"bindings": bindings}


def validate_measurement(plan):
    return backend(plan).validate_measurement(plan)


def raw_sample(path, identity, plan):
    return backend(plan).raw_sample(path, identity, plan)


def check_command(command, identity, plan):
    return backend(plan).check_command(command, identity, plan)


def validate_failure(attempt, log, plan):
    return backend(plan).validate_failure(attempt, log)


def validate_publication(attempt, archive, summary, log, import_log, plan):
    return backend(plan).validate_publication(
        attempt, archive, summary, log, import_log, plan
    )


def publication_sample(attempt, archive, summary, log, import_log, plan):
    """Return the measurement already verified by the adapter, without a second parse."""
    adapter = backend(plan)
    args = (attempt, archive, summary, log, import_log, plan)
    if hasattr(adapter, "validated_sample"):
        return adapter.validated_sample(*args)[1]
    adapter.validate_publication(*args)
    return adapter.raw_sample(summary, attempt["comparison_identity"], plan)


def collect_attempt(plan, identity, slot, attempt_dir, context=None):
    return backend(plan).collect_attempt(plan, identity, slot, attempt_dir, context)


def recover_attempt(plan, identity, attempt, directory):
    return backend(plan).recover_attempt(plan, identity, attempt, directory)


def validate_screening(report):
    if (
        report.get("status") != "diagnostic_valid"
        or report.get("performance_eligible") is not False
    ):
        raise ValueError("invalid diagnostic report")
    return backend(report).validate_screening(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare", action="store_true")
    action.add_argument("--initialize", action="store_true")
    parser.add_argument(
        "--inventory-only",
        action="store_true",
        help="discover launch roles using msprof l0 only",
    )
    parser.add_argument(
        "--analysis", type=Path, help="Reviewed launch assignments for initialization"
    )
    parser.add_argument("--context", type=Path)
    parser.add_argument(
        "--application-device",
        type=int,
        help="Resolve this application-visible device in the inherited runtime environment",
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.inventory_only and not args.initialize:
        parser.error("--inventory-only requires --initialize")
    with operation() as costs:
        try:
            result, code = execute(args)
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            result, code = {"status": "unavailable", "reason": str(error)}, 2
    if args.initialize and costs["capture_count"]:
        costs["tool_elapsed_seconds"] = (
            costs["capture_seconds"] + costs["parse_seconds"]
        )
    print(json.dumps(dict(result, timing=costs), ensure_ascii=False))
    return code


def execute(args):
    context = read_context(args.context)
    if args.application_device is not None:
        if "per_tool" in context and context.get("per_tool_mode") != "inherit":
            raise ValueError("put application_device inside each per_tool context")
        context["application_device"] = args.application_device
    if args.initialize:
        from initial_capture import initialize

        if context.get("batch"):
            raise ValueError("batch timing was removed; use one representative case")
        result = initialize(
            context,
            args.out.resolve(),
            backend,
            args.analysis,
            inventory_only=args.inventory_only,
        )
        if args.inventory_only:
            result = {k: result[k] for k in INVENTORY_FIELDS}
            result["report"] = str(args.out.resolve() / "kernel-inventory.json")
        return result, 0 if result["status"] == "ready" else 2
    if args.analysis:
        raise ValueError("--analysis requires --initialize")
    result = prepare(context)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    status = (
        "delegation_required"
        if result.get("execution_mode") == "skill"
        and result.get("provider") not in _ON_USER_REQUEST
        else "ready"
    )
    return {"status": status, "binding": str(args.out.resolve())}, 0


if __name__ == "__main__":
    raise SystemExit(main())
