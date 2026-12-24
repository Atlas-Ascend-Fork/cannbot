# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""msopprof acquisition and raw CSV adapter for the report boundary."""

import importlib.util
import json
import os
from pathlib import Path

from report_common import (
    collect_attempt as collect_attempt,
    recover_attempt as recover_attempt,
    check_command as check_command,
    validate_failure as validate_failure,
    check_report_output as check_report_output,
    positive,
    receipt,
    require,
    check_receipt,
    output_path,
    capture_manifest,
    publication_evidence,
    bound_capture,
)
import device_context
from prof_launches import basic_scope, ordered_launches

TOOL_ROOT = Path(__file__).resolve().parents[1]
TOOL_SCRIPT = TOOL_ROOT / "scripts/msopprof_tools.py"
_spec = importlib.util.spec_from_file_location("_report_msopprof_tools", TOOL_SCRIPT)
tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tools)

PROTOCOL = {
    "profiler": "msopprof",
    "aic_metrics": "BasicInfo",
    "warmup": 3,
    "replay_mode": "kernel",
    "launch_count": 1,
    "metric": "Task Duration(us)",
    "statistic": "tool_reported_kernel_duration",
    "device_contract": device_context.CONTRACT,
    "device_id_namespace": "physical",
}


def alignment_capture(record):
    return str(basic_scope(record)[0])


def prefix(plan):
    tool_prefix = plan.get("report_context", {}).get("command_prefix")
    if tool_prefix is None:
        tool_prefix = [plan["tool"]["path"]]
        if Path(tool_prefix[0]).name == "msprof":
            tool_prefix.append("op")
    require(
        tool_prefix[0] == plan["tool"]["path"] and len(tool_prefix) in (1, 2),
        "tool prefix mismatch",
    )
    require(
        len(tool_prefix) == 1 or tool_prefix[1] == "op", "expected msprof op prefix"
    )
    return tool_prefix


def command_options(p):
    return dict(
        metrics=p.get("aic_metrics"),
        preset=p.get("set"),
        warmup=p["warmup"],
        replay_mode=p["replay_mode"],
        launch_count=p["launch_count"],
        kernel_name=p.get("kernel_filter"),
        extra_options=p.get("extra_options"),
    )


def command(plan, identity, output):
    return tools.build_command(
        prefix(plan),
        device_context.wrapped_runner(plan, identity["runner"], output),
        output,
        **command_options(plan["protocol"]),
    )


def measurement_protocol(data, found):
    protocol = {**PROTOCOL}
    for key in (
        "warmup",
        "replay_mode",
        "launch_count",
        "kernel_filter",
        "set",
        "aic_metrics",
        "extra_options",
    ):
        if key in data:
            protocol[key] = data[key]
    if "set" in data and "aic_metrics" not in data:
        protocol.pop("aic_metrics", None)
    tools.build_command(
        found["command_prefix"],
        ["application-not-executed"],
        Path.cwd(),
        supported=found["options"],
        **command_options(protocol),
    )
    return protocol


def prepare(context=None):
    data = (
        json.loads(Path(context).read_text())
        if isinstance(context, (str, Path))
        else (context or {})
    )
    require(
        not data.get("multi_process"),
        "multi-process collection needs a caller-specific measurement adapter",
    )
    if "timelinedetail" in str(data.get("aic_metrics", "")).lower():
        from report_contract import simulation_provider

        require(
            simulation_provider(data.get("target_soc")) == "msopprof",
            "TimelineDetail runs a simulation; use npusim on Ascend 950 or later",
        )
    if data.get("purpose") == "simulation":
        return {
            "execution_mode": "skill",
            "protocol": {"profiler": "msopprof", "purpose": "simulation"},
            "report_context": {
                "tool_script": str(TOOL_SCRIPT),
                "target_soc": data["target_soc"],
                "command_prefix": [*tools.find_tool(data.get("tool")), "simulator"],
            },
        }
    from report_contract import capabilities

    found = capabilities(tools, data.get("tool"))
    protocol = measurement_protocol(data, found)
    result = {
        "provider": "msopprof",
        "tool": found["tool"],
        "protocol": protocol,
        "report_context": {
            "tool_skill": str(TOOL_ROOT / "TOOL.md"),
            "tool_script": str(TOOL_SCRIPT),
            "tool_reference": str(TOOL_ROOT / "references/results.md"),
            "command_prefix": found["command_prefix"],
            "capabilities": found,
        },
    }
    if "application_device" in data:
        validate_device_protocol(result)
        binding = device_context.probe(data["application_device"], dict(os.environ))
        result.update(
            device_binding=binding,
            logical_device=binding["application_device"],
            physical_device=binding["physical_device"],
            environment=binding["environment"],
        )
    result["device_binding_status"] = (
        "bound" if "device_binding" in result else "required_for_measurement"
    )
    return result


def validate_device_protocol(plan):
    require(
        plan.get("protocol", {}).get("replay_mode") in ("kernel", "range"),
        "application replay restarts the process and cannot use a single target-process receipt",
    )
    require(
        plan.get("protocol", {}).get("device_id_namespace") == "physical",
        "unsupported msopprof report device namespace",
    )
    capabilities = plan.get("report_context", {}).get("capabilities", {})
    require(
        capabilities.get("tool") == plan.get("tool"),
        "profiler capability/tool identity mismatch",
    )


def report_device_id(plan):
    validate_device_protocol(plan)
    return device_context.for_plan(plan)["physical_device"]


def report_op_name(identity):
    """CSV selector; protocol.kernel_filter belongs to the runtime CLI instead."""
    if identity.get("kernels") == "all":
        require(
            "report_op_name" not in identity,
            "select either the isolated launch or an exact report name",
        )
        return None
    name = identity.get("report_op_name")
    require(
        isinstance(name, str) and name.strip() and not any(c in name for c in "*?"),
        "exact CSV Op Name required in report_op_name; "
        "put runtime symbol/glob in protocol.kernel_filter",
    )
    return name


def read_bound_records(root, identity, plan):
    """The sole report/device boundary; keep the raw parser's fields untouched."""
    name = report_op_name(identity)
    data = tools.inspect_collection(root, [name] if name is not None else None)
    bound_targets(data, identity, plan)
    return data


def bound_targets(data, identity, plan):
    expected = report_device_id(plan)
    name = report_op_name(identity)
    targets = [r for r in data["records"] if name is None or r["op_name"] == name]
    if name is None:
        require(
            len(targets) == 1,
            "isolated single-kernel sample needs exactly one captured launch",
        )
    require(
        all(
            type(r["device_id"]) is int and r["device_id"] == expected for r in targets
        ),
        f"DEVICE_ID_MISMATCH: application={plan['logical_device']}, expected_physical={expected}, "
        f"report_namespace=physical, observed={[r['device_id'] for r in targets]}",
    )
    return targets


def frequency_policy(plan):
    policy = plan.get("frequency_policy", "rated")
    require(policy in ("rated", "record_only"), "unknown frequency_policy")
    if policy == "rated":
        require(
            positive(plan.get("rated_frequency_mhz")),
            "positive rated_frequency_mhz required for frequency_policy='rated' (the default)",
        )
    return policy


def validate_measurement(plan):
    frequency_policy(plan)
    require(
        isinstance(plan.get("effect_case_id"), str) and plan["effect_case_id"].strip(),
        "nonempty effect_case_id required for a bound measurement",
    )
    report_device_id(plan)
    p = plan["protocol"]
    require(
        p.get("profiler") in ("msopprof", "msprof op")
        and p.get("metric") == PROTOCOL["metric"]
        and p.get("statistic") == PROTOCOL["statistic"],
        "unknown msopprof timing protocol",
    )
    for identity in plan["identities"].values():
        report_op_name(identity)
        command(plan, identity, Path.cwd())


def select_record(data, identity, plan):
    matches = bound_targets(data, identity, plan)
    if "block_dim" in identity:
        matches = [r for r in matches if r["block_dim"] == identity["block_dim"]]
    if "mix_block_dim" in identity:
        matches = [
            r for r in matches if r["mix_block_dim"] == identity["mix_block_dim"]
        ]
    if "occurrence" in identity:
        index = identity["occurrence"]
        require(
            type(index) is int and 0 <= index < len(matches),
            "comparison occurrence out of range",
        )
        matches = [ordered_launches(matches)[index]]
    require(
        len(matches) == 1,
        f"comparison target ambiguous/missing ({len(matches)} matching launches); "
        f"expected CSV Op Name={report_op_name(identity)!r}. "
        "Use report_op_name for the exact report name, protocol.kernel_filter for the "
        "runtime symbol/glob, and occurrence to disambiguate repeated launches",
    )
    return matches[0]


def raw_sample(path, identity, plan):
    frequency = frequency_policy(plan)
    document = json.loads(Path(path).read_text())
    require(
        document.get("effect_case_id") == plan["effect_case_id"],
        "sample case differs from plan",
    )
    check_receipt(document["extraction"])
    extracted = json.loads(Path(document["extraction"]["path"]).read_text())
    root = document["capture_output"]
    process = device_context.target_process(
        document["target_process"], plan, root, identity["runner"]
    )
    data = read_bound_records(root, identity, plan)
    require(data == extracted, "extraction differs from captured raw records")
    require(
        all(row["pid"] == process["pid"] for row in data["records"]),
        "TARGET_PID_MISMATCH: measured process must have the recorded runner PID",
    )
    info = select_record(data, identity, plan)
    require(info == document["record"], "frozen kernel/occurrence selection changed")
    require(positive(info["duration_us"]), "Task Duration must be finite and positive")
    if frequency == "rated":
        require(
            positive(info["current_frequency_mhz"])
            and info["current_frequency_mhz"]
            == info["rated_frequency_mhz"]
            == plan["rated_frequency_mhz"],
            "frequency missing or different from frozen rated frequency",
        )
    return info["duration_us"], info["pid"]


def validate_publication(*args, **kwargs):
    return validated_sample(*args, **kwargs)[0]


def validated_sample(attempt, archive, summary, log, import_log, plan):
    identity, _, manifest = publication_evidence(
        attempt, archive, summary, import_log, plan
    )
    extracted = json.loads(import_log)
    require(
        attempt.get("import_returncode") == 0
        and extracted["provider"] == "msopprof"
        and extracted["collection_root"] == manifest["output"],
        "extraction does not belong to this capture",
    )
    archived = {item["path"] for item in manifest["files"]}
    require(
        all(csv["path"] in archived for csv in extracted["csv_files"]),
        "CSV absent from capture manifest",
    )
    return extracted, raw_sample(summary, identity, plan)


def extract_attempt(plan, identity, attempt, directory):
    root = output_path(attempt)
    capture_manifest(attempt, root, directory)
    log_path = directory / "extract.log"
    data = read_bound_records(root, identity, plan)
    log_path.write_text(json.dumps(data, indent=2))
    attempt.update(
        import_returncode=0,
        import_log=receipt(log_path),
        import_method="read_bound_records",
        device_binding=plan["device_binding"],
    )
    chosen = select_record(data, identity, plan)
    selected_path = directory / "selected-record.json"
    selected_path.write_text(
        json.dumps(
            {
                "record": chosen,
                "extraction": attempt["import_log"],
                "target_process": attempt["target_process"],
                "capture_output": str(root),
                "effect_case_id": plan["effect_case_id"],
            },
            indent=2,
        )
    )
    attempt["summary"] = receipt(selected_path)
    validate_publication(
        attempt,
        Path(attempt["archive"]["path"]),
        selected_path,
        "",
        log_path.read_text(),
        plan,
    )


def validate_screening(report):
    require(
        report.get("device_evidence"),
        "unbound diagnostic report cannot be used for comparison; supply plan and attempt",
    )
    validate_report(report)
    require(report.get("provider") == "msopprof", "unexpected provider")
    chosen = report["selected_record"]
    attempt = json.loads(Path(report["device_evidence"]["attempt"]["path"]).read_text())
    plan = json.loads(Path(report["device_evidence"]["plan"]["path"]).read_text())
    keys = (
        "target_process",
        "device_binding_file",
        "archive",
        "import_log",
        "summary",
        "run_log",
    )
    dependencies = [attempt[key] for key in keys]
    dependencies.extend(
        json.loads(Path(attempt["archive"]["path"]).read_text())["files"]
    )
    return {
        "duration_us": chosen["duration_us"],
        "frequency_mhz": chosen["rated_frequency_mhz"],
        "dependencies": [
            report["summary"],
            *report["device_evidence"].values(),
            *dependencies,
        ],
        "comparison_key": {
            "protocol": report["protocol"],
            "device_binding": report["device_binding"],
            "tool": plan["tool"],
            "environment": plan["environment"],
            "frequency_policy": plan.get("frequency_policy", "rated"),
            "rated_frequency_mhz": plan.get("rated_frequency_mhz"),
        },
    }


def verify_unbound_records(records):
    originals = {}
    for record in records:
        path = record["source"]["path"]
        if path not in originals:
            originals[path] = {
                r["line"]: r for r in tools.inspect_collection(path)["records"]
            }
        require(
            originals[path].pop(record["line"], None) == record,
            "specialist record differs from original CSV or launch is repeated",
        )


def validate_report(report):
    if report.get("protocol", {}).get("purpose") == "pipeline":
        from pipeline_metrics import verify_ms_pipeline

        verify_ms_pipeline(report, "msopprof")
        return
    if report.get("diagnostic_only"):
        data = tools.inspect_collection(report["collection_root"])
        expected = tools.report_from_data(
            data, report["case_id"], report["identity"], None, report["conditions"]
        )
        require(
            expected.get("diagnostic_only")
            and expected == {k: v for k, v in report.items() if k != "report"},
            "metric report differs from captured CSVs",
        )
        return
    binding = None
    if report.get("device_evidence"):
        plan, attempt, data = bound_capture(
            report["device_evidence"], validate_publication
        )
        require(
            report["collection_root"] == data["collection_root"],
            "report capture changed",
        )
        binding = device_context.for_plan(plan)
        identity = attempt["comparison_identity"]
        require(
            report["records"] == data["records"]
            and report["protocol"] == plan["protocol"],
            "report differs from the bound capture",
        )
        require(
            report.get("device_binding") == binding, "report device binding changed"
        )
        require(report.get("identity") == identity, "report execution identity changed")
        require(
            report.get("case_id") == plan["effect_case_id"],
            "report case differs from plan",
        )
        selected = json.loads(Path(attempt["summary"]["path"]).read_text())["record"]
        require(
            all(
                report.get(key) == value
                for key, value in selected_fields(selected).items()
                if key != "invocation" or key in report
            ),
            "report scalar fields differ from the frozen selected record",
        )
    elif "selector" in report or "selection" in report:
        selector = report.get("selector")
        require(isinstance(selector, dict), "offline report lacks its selector")
        try:
            replay = tools.offline_records(report["collection_root"], **selector)
        except TypeError as error:
            raise ValueError(f"invalid offline selector: {error}") from error
        fields = ("selector", "records", "csv_files", "missing_op_names", "selection")
        require(
            all(replay.get(k) == report.get(k) for k in fields),
            "offline selection differs from raw CSVs",
        )
    else:
        verify_unbound_records(report["records"])
    if "selection" in report:
        require(
            report["selection"] == tools.selection_view(report),
            "selection differs from original launch locations",
        )
    require(
        report["measurements"] == tools.measurements(report["records"], binding),
        "normalized measurements changed",
    )
    require(
        binding is not None or "invocation" not in report,
        "an invocation total requires a bound selection",
    )


def selected_fields(record):
    return {
        "selected_record": record,
        "summary": record["source"],
        "op_info": record["raw"],
        "invocation": {
            "duration_us": record["duration_us"],
            "statistic": "sum_of_target_kernel_durations",
            "records": [record],
        },
        "timing": {
            "duration_us": record["duration_us"],
            "metric": "Task Duration(us)",
            "current_frequency_mhz": record["current_frequency_mhz"],
            "rated_frequency_mhz": record["rated_frequency_mhz"],
        },
    }


def build_bound_report(plan_path, attempt_path, out, conditions=None):
    evidence = {"plan": receipt(plan_path), "attempt": receipt(attempt_path)}
    plan, attempt, data = bound_capture(evidence, validate_publication)
    selected = json.loads(Path(attempt["summary"]["path"]).read_text())["record"]
    report = tools.report_from_data(
        data,
        plan["effect_case_id"],
        attempt["comparison_identity"],
        plan["protocol"],
        conditions,
        plan["device_binding"],
    )
    report.update(device_binding=plan["device_binding"], device_evidence=evidence)
    report.update(selected_fields(selected))
    report["selection"] = tools.selection_view(report)
    report["evidence"].extend(evidence.values())
    tools.write_report(report, out)
    return report
