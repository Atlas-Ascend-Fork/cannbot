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
import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "profilers.json"
COMPARISON_KIND = "profile10_independent_v1"
_LEGACY_KINDS = {"npu_compute10_independent_v1"}


def _load_tools():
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
    )


_TOOLS, _ON_USER_REQUEST = _load_tools()
_BACKENDS = {
    name: str((ROOT / entry["adapter"]).resolve())
    for name, entry in _TOOLS.items()
    if entry.get("adapter") and entry.get("kind") != "diagnostic"
}
_MODULES = {}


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
    if name in _BACKENDS:
        if child_context is None:
            child_context = shared_context.copy()
        binding = backend({"provider": name}).prepare(child_context)
    else:
        report_context = (
            {**shared_context, **(child_context or {})}
            if is_diagnostic(name, tools)
            else {}
        )
        binding = {"execution_mode": "skill", "report_context": report_context}
    binding["provider"] = name
    binding.setdefault("report_context", {})["tool_skill"] = str(guide)
    return binding


def prepare(context=None):
    data = read_context(context)
    tools = registrations(data)
    selected = _selected_tools(data)
    for name in selected:
        if name not in tools:
            raise ValueError(f"profiling tool is not configured: {name}")
    per_tool = data.get("per_tool", {})
    shared_context = {
        key: value
        for key, value in data.items()
        if key not in ("tools", "per_tool", "user_requested_tools", "measurement")
    }
    bindings = [
        _binding_for(name, tools, shared_context, per_tool.get(name))
        for name in selected
    ]
    return bindings[0] if len(bindings) == 1 else {"bindings": bindings}


def supports_comparison(kind):
    return kind == COMPARISON_KIND or kind in _LEGACY_KINDS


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
    try:
        context = read_context(args.context)
        if args.application_device is not None:
            if "per_tool" in context:
                raise ValueError("put application_device inside each per_tool context")
            context["application_device"] = args.application_device
        if args.initialize:
            from initial_capture import initialize

            result = initialize(context, args.out.resolve(), backend, args.analysis)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["status"] == "ready" else 2
        if args.analysis:
            raise ValueError("--analysis requires --initialize")
        result = prepare(context)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        print(
            json.dumps(
                {"status": "unavailable", "reason": str(error)}, ensure_ascii=False
            )
        )
        return 2
    status = "ready"
    if result.get("execution_mode") == "skill" and not is_diagnostic(
        result["provider"], registrations(context)
    ):
        status = "delegation_required"
    print(json.dumps({"status": status, "binding": str(args.out.resolve())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
