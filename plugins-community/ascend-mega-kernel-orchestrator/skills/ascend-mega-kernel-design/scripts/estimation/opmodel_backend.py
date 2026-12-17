# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Isolated worker for reviewed OpModel interfaces. Input is JSON on stdin."""

import logging
import ast
import dataclasses
import hashlib
import inspect
import json
import re
import sys
from importlib.metadata import version
from pathlib import Path

# The isolated wheel interpreter executes this file by path.
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from estimation.records import ENGINES, fields, file_hash, read_json
from estimation.opmodel_trace import service_catalog

HARDWARE = {"ascend_950PR": "ascend_950PR_9589", "ascend_950DT": "ascend_950DT_9581"}
DEFINITIONS = {"operator", "dag", "split", "costs"}
BLOCKED = re.compile(
    r"(^|_)(hook|hooks|plugin|plugins|python|script|command|exec|compile|search|tune|"
    r"derive|optimize|validation_code|elf|source_file|provider|program_source)(_|$)",
    re.I,
)
SAFE_FUNCTIONS = {"ceil", "floor", "min", "max", "abs", "select", "int", "round"}
SAFE_AST = (
    ast.Expression,
    ast.Load,
    ast.Name,
    ast.Constant,
    ast.Attribute,
    ast.Call,
    ast.BoolOp,
    ast.Compare,
    ast.BinOp,
    ast.UnaryOp,
    ast.IfExp,
    ast.List,
    ast.Tuple,
    ast.Subscript,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.And,
    ast.Or,
    ast.Not,
    ast.UAdd,
    ast.USub,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
)


def check_expression(text):
    tree = ast.parse(text, mode="eval")
    for node in ast.walk(tree):
        if not isinstance(node, SAFE_AST):
            raise ValueError("unsupported expression in fixed declaration")
        if isinstance(node, ast.Call) and (
            not isinstance(node.func, ast.Name) or node.func.id not in SAFE_FUNCTIONS
        ):
            raise ValueError("unreviewed function in fixed declaration")
        if isinstance(node, (ast.Name, ast.Attribute)) and (
            getattr(node, "id", getattr(node, "attr", "")).startswith("_")
        ):
            raise ValueError("private identifiers are forbidden")


def external_reference(value, key):
    if value.startswith(("/", "~", ".")) or ".." in value or "://" in value:
        return True
    if key == "costs" and value == "costs.yaml":
        return False
    return bool(re.search(r"\.(py|sh|dll|so|exe|elf|yaml|yml|json)(\s|$)", value, re.I))


def checked_declaration(value, key=""):
    if isinstance(value, dict):
        for name, data in value.items():
            if (
                not re.fullmatch(r"[a-zA-Z0-9_.-]+", name)
                or BLOCKED.search(name)
                or "__" in name
            ):
                raise ValueError(f"unsupported declaration field: {name}")
            checked_declaration(data, name)
    elif isinstance(value, list):
        for item in value:
            checked_declaration(item, key)
    elif isinstance(value, str):
        if len(value) > 500 or any(
            token in value for token in ("\n", "\r", "\\", "__")
        ):
            raise ValueError(f"unsupported declaration value: {key}")
        if key in {"expr", "select", "when", "task_cost"}:
            check_expression(value)
        elif external_reference(value, key):
            raise ValueError(f"external path or executable in declaration: {key}")


def check_vf_program(raw):
    program = raw["program"]
    fields(
        program,
        {"words", "sha256", "entry_pc", "function"},
        {"words", "sha256", "entry_pc", "function"},
    )
    words = program["words"]
    if (
        not isinstance(words, list)
        or not 1 <= len(words) <= 16384
        or any(
            not isinstance(word, str) or not re.fullmatch("0x[0-9a-fA-F]{8}", word)
            for word in words
        )
    ):
        raise ValueError("expected existing inline uint32 instruction words")
    encoded = b"".join(int(word, 16).to_bytes(4, "little") for word in words)
    if hashlib.sha256(encoded).hexdigest() != program["sha256"]:
        raise ValueError("fixed VF program SHA256 mismatch")
    pc = program["entry_pc"]
    if type(pc) is not int or pc < 0 or pc % 32:
        raise ValueError("invalid fixed VF entry")
    if pc + len(encoded) > 2**32 or not re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_.]{0,95}\.vector\.thread", program["function"]
    ):
        raise ValueError("invalid fixed VF entry")


def checked_stream(raw, variant):
    fields(
        raw,
        {
            "schema",
            "scope",
            "operation",
            "mode",
            "timing_backend",
            "target_family",
            "program",
            "workload",
            "max_events",
        },
        {
            "schema",
            "scope",
            "operation",
            "mode",
            "target_family",
            "program",
            "workload",
        },
    )
    if (raw["schema"], raw["operation"], raw["scope"], raw["mode"]) != (
        "opmodel.vf-instruction-stream/2",
        "predict",
        "single_vf_full",
        "strict",
    ) or raw.get("timing_backend", "finite_queue") != "finite_queue":
        raise ValueError("requires one fixed strict finite_queue prediction")
    if variant not in HARDWARE or raw["target_family"] != "950":
        raise ValueError("VF hardware family differs from the checked 950 SKU")
    if "max_events" in raw and (
        type(raw["max_events"]) is not int or not 1 <= raw["max_events"] <= 100000
    ):
        raise ValueError("invalid fixed stream event budget")
    check_vf_program(raw)

    fields(
        raw["workload"],
        {"scalar_registers", "memory_regions", "alignment_states"},
        {"scalar_registers", "memory_regions", "alignment_states"},
    )
    if not all(
        isinstance(raw["workload"][key], (dict, list)) for key in raw["workload"]
    ):
        raise ValueError("invalid bound VF workload")
    checked_declaration(raw["workload"])


def check_physical_events(work):
    for event_id, entry in work["events"].items():
        fields(
            entry,
            {"pid", "tid", "dag_id", "occurrence", "kind"},
            {"pid", "tid", "dag_id", "occurrence", "kind"},
        )
        if not isinstance(event_id, str) or not re.fullmatch(
            r"g[0-9]+:(AIC|AIV):[0-9]+", entry["pid"]
        ):
            raise ValueError("invalid physical trace event identity")
        if (
            type(entry["occurrence"]) is not int
            or entry["occurrence"] < 0
            or entry["kind"] != "service"
        ):
            raise ValueError("trace mapping currently accepts service records only")


def checked_physical(work, variant):
    fields(work["definition"], DEFINITIONS, {"operator", "dag", "split"})
    definition, case = work["definition"], work["case"]
    operator = definition["operator"]
    if "physical_execution" not in operator or operator.get("hardware") != variant:
        raise ValueError(
            "a fixed physical_execution model with the matching hardware is required"
        )
    if operator.get("run", {}).get("split_strategy", {}).get("rule") != "by_field":
        raise ValueError("fixed physical model requires owner assignment by_field")
    if operator.get("run", {}).get("split_strategy", {}).get("field") != "owner":
        raise ValueError("the by_field split must use the declared owner")
    if set(operator.get("physical_execution", {})) - {
        "invocation_key",
        "task_key",
        "programs",
        "execution",
        "event_sets",
        "synchronization",
        "storage",
    }:
        raise ValueError("unknown physical execution entry")
    for program in operator["physical_execution"]["programs"].values():
        if not all(
            isinstance(stage, str) and stage in definition["dag"]["kernels"]
            for stage in program["stages"]
        ):
            raise ValueError("every physical stage must be an inline DAG stage")
    checked_declaration(definition)
    checked_declaration(case)
    if not work["assignment"] or not work["params"] or not work["events"]:
        raise ValueError(
            "physical simulation requires expected assignment, parameters and trace mapping"
        )
    check_physical_events(work)

    if work["backend"] not in {"simpy", "replay", "both"}:
        raise ValueError("expected fixed SimPy, Replay or both")


def hardware(variant):
    import yaml
    from accel_model.kernel.config_core import hardware_yaml_path

    if variant not in HARDWARE:
        raise ValueError(f"no reviewed OpModel hardware profile for {variant}")
    file = Path(hardware_yaml_path(variant))
    config = yaml.safe_load(file.read_text(encoding="utf-8"))
    if config["name"] not in {variant, HARDWARE[variant]}:
        raise ValueError("unexpected OpModel hardware content identity")
    return config, {
        "variant": config["name"],
        "sha256": file_hash(file),
        "clock_ghz": config["clock_ghz"],
    }


def probe():
    from accel_model.kernel.resources.pipeline import CycleModel
    from accel_model.app.case.native_case import run_native_case
    from accel_model.plugins import vfmodel

    profiles = {variant: hardware(variant)[1] for variant in sorted(HARDWARE)}
    present = hasattr(vfmodel, "predict_stream")
    signature = str(inspect.signature(vfmodel.predict_stream)) if present else None
    stream = present and list(inspect.signature(vfmodel.predict_stream).parameters) == [
        "request",
        "accept_estimated",
        "timeout",
        "base",
        "refresh",
        "binding",
    ]
    native_identity = None
    if stream:
        from accel_model.plugins.vfmodel.stream_adapter import verify_runtime

        native_identity = verify_runtime()
    sample = CycleModel(hardware("ascend_950PR")[0]).mmad_cycles(
        16, 128, 32, ("bf16", "bf16")
    )
    return {
        "version": version("opmodel"),
        "profiles": profiles,
        "cube_service_probe_cycles": sample,
        "physical": "derive" in inspect.signature(run_native_case).parameters
        and sample > 0,
        "vf_stream": stream,
        "vf_signature": signature,
        "vf_native_runtime_sha256": native_identity,
    }


def cost_service(work, hw):
    from accel_model.kernel.resources.pipeline import CycleModel

    estimator = CycleModel(hw)
    if work["kind"] == "matmul":
        m, n, k = work["shape"]
        k_block = work["k_block"]
        # Every call uses the caller's physical K lengths, including the physical tail.
        pieces = [k_block] * (k // k_block) + ([k % k_block] if k % k_block else [])
        detail = [
            {
                "k": piece,
                "cycles": estimator.mmad_cycles(m, piece, n, tuple(work["dtype"][:2])),
            }
            for piece in dict.fromkeys(pieces)
        ]
        values = {row["k"]: row["cycles"] for row in detail}
        return {
            "cycles": sum(values[piece] for piece in pieces),
            "engine": "MAD",
            "clock_ghz": hw["clock_ghz"],
            "blocks": [{**row, "count": pieces.count(row["k"])} for row in detail],
        }
    src, dst = work["route"]
    pipe, _ = estimator.mov_params(src, dst, work.get("tier"))
    engine = {"MTE2_AIC": "MTE2", "MTE2_AIV": "MTE2", **ENGINES}.get(pipe)
    if engine not in {"MTE2", "MTE1", "MTE3", "FIXP"}:
        raise ValueError(f"unsupported move route: {src}->{dst} ({pipe})")
    value = estimator.mov_cycles(src, dst, work["bytes"], work.get("tier"))
    return {
        "cycles": value,
        "engine": engine,
        "clock_ghz": hw["clock_ghz"],
        "pipe": pipe,
    }


def check_execution_result(result, result_path, work):
    if result["evaluation"]["evaluation"]["context"]["scope"] != "all_physical_engines":
        raise ValueError("ordinary or key-core trace cannot establish complete scope")
    gates = (
        "assignment_coverage",
        "capacity",
        "region_coverage",
        "quantity",
        "runtime",
    )
    if not result["passed"] or any(
        result["validation"].get(gate, {}).get("status") != "passed" for gate in gates
    ):
        raise ValueError("fixed physical gate did not pass")
    assignment = read_json(result_path / "assignment.json")
    if (
        assignment != work["assignment"]
        or read_json(result_path / "params.json") != work["params"]
    ):
        raise ValueError("OpModel changed the fixed assignment or effective parameters")


def mapped_events(trace, work):
    if trace.get("timestamp_unit") not in {"cycles", "cycle"}:
        raise ValueError("unreviewed physical trace timestamp unit")
    observed = {key: event for _, key, event, _ in service_catalog(trace)}
    normalized, seen = {}, set()
    for event_id, select in work["events"].items():
        key = (select["pid"], select["tid"], select["dag_id"], select["occurrence"])
        if key in seen or key not in observed:
            raise ValueError(f"{event_id}: repeated or absent trace event {key}")
        seen.add(key)
        event = observed[key]
        normalized[event_id] = {
            **select,
            "start": event["ts"],
            "duration": event["dur"],
        }
    return normalized, seen, observed


def physical(work, variant, output):
    from accel_model.app.case.native_case import run_native_case

    checked_physical(work, variant)
    model = output / "definition"
    model.mkdir(parents=True)
    for key, item in work["definition"].items():
        (model / (key + ".yaml")).write_text(
            json.dumps(item, ensure_ascii=False), encoding="utf-8"
        )
    result_path = output / "result"
    result = run_native_case(
        output,
        work["case"],
        output_dir=result_path,
        derive=False,
        backend=work["backend"],
        export_trace=True,
    )
    check_execution_result(result, result_path, work)

    trace = read_json(result_path / "trace.json")
    normalized, seen, observed = mapped_events(trace, work)

    return {
        "scope": "all_physical_engines",
        "clock_ghz": trace["clock_ghz"],
        "cycles": result["total_cycles"],
        "attributed_events": normalized,
        "mapped": len(seen),
        "trace_events": len(observed),
        "validation": {
            name: item.get("status") for name, item in result["validation"].items()
        },
        "model_calibrated": result["model_calibrated"],
        "provenance": result["provenance"],
        "unpriced_notifications": not result["evaluation"]["notifications"][
            "cost_complete"
        ],
        "execution_contract": result["evaluation"]["execution_contract"],
    }


def predict(work, variant):
    from accel_model.plugins.vfmodel import predict_stream

    checked_stream(work["stream"], variant)
    result = dataclasses.asdict(
        predict_stream(work["stream"], accept_estimated=True, timeout=15.0)
    )
    if type(result["cycles"]) is not int or result["cycles"] < 0:
        raise ValueError(
            f"fixed VF prediction missing cycle result: {result['status']}"
        )
    return result


def main():
    if sys.argv[1] == "probe":
        result = probe()
    else:
        data = json.loads(sys.stdin.buffer.read())
        row = data["row"]
        work = row["work"]
        variant = row["hardware"]["variant"]
        if work["kind"] == "vf_stream":
            result = predict(work, variant)
        elif work["kind"] == "physical":
            result = physical(work, variant, Path(data["output"]))
        else:
            result = cost_service(work, hardware(variant)[0])
    json.dump(result, sys.stdout, ensure_ascii=False, allow_nan=False)
    sys.stdout.writelines(["\n"])


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        logging.error("%s: %s", type(error).__name__, error)
        sys.exit(1)
