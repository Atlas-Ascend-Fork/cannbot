# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Select existing engines for a single frozen declaration."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .records import (
    canonical,
    cycles,
    digest,
    fields,
    number,
    read_json,
    signature,
    write_json,
)
from .sources import PYPI, SCRIPT, VECTOR_FILES, command, message
from .opmodel_backend import checked_declaration, checked_physical, checked_stream

WORK_FIELDS = {"kind", "dtype", "layout", "partition", "charge_id"}
DTYPE = re.compile(r"[a-z][a-z0-9_]{0,39}")
MOVES = {
    ("GM", "L1"),
    ("GM", "UB"),
    ("L1", "L0A"),
    ("L1", "L0B"),
    ("L0C", "UB"),
    ("L0C", "GM"),
    ("UB", "GM"),
    ("UB", "L1"),
}


def work_fields(work, optional, required):
    fields(
        work,
        WORK_FIELDS | optional,
        {"kind", "dtype", "layout", "partition"} | required,
    )
    if not isinstance(work["layout"], str) or not work["layout"]:
        raise ValueError("a physical layout is required")
    if not isinstance(work["partition"], str) or not work["partition"]:
        raise ValueError("a fixed partition and full/tail designation are required")
    if "charge_id" in work and (
        not isinstance(work["charge_id"], str) or not work["charge_id"]
    ):
        raise ValueError("charge_id must be nonempty")
    dtypes = work["dtype"] if isinstance(work["dtype"], list) else [work["dtype"]]
    if not dtypes or not all(isinstance(t, str) and DTYPE.fullmatch(t) for t in dtypes):
        raise ValueError("expected explicit physical data types")


def vector_instructions(stream):
    if not isinstance(stream, list) or not stream:
        raise ValueError("a fixed nonempty instruction list is required")
    for instruction in stream:
        fields(
            instruction,
            {"op", "dtype", "src_dtype", "dst_dtype", "elements", "count"},
            {"op", "elements"},
        )
        if not isinstance(instruction["op"], str) or not re.fullmatch(
            r"[A-Za-z][0-9a-zA-Z_]{0,60}", instruction["op"]
        ):
            raise ValueError("invalid instruction name")
        for key in ("dtype", "src_dtype", "dst_dtype"):
            if key in instruction and not DTYPE.fullmatch(instruction[key]):
                raise ValueError("invalid instruction dtype")
        for key in ("elements", "count"):
            value = instruction.get(key, 1)
            if type(value) is not int or not 0 < value <= 2**40:
                raise ValueError(f"instruction {key} must be a positive physical count")
        if (
            "dtype" not in instruction
            and not {"src_dtype", "dst_dtype"} <= instruction.keys()
        ):
            raise ValueError("missing instruction dtype(s)")


def validate_physical(work, scope, row):
    spec = {
        "definition",
        "case",
        "assignment",
        "params",
        "events",
        "backend",
        "plan_sha256",
    }
    work_fields(work, spec, spec)
    if scope not in {"window", "plan"} or not re.fullmatch(
        "[a-f0-9]{64}", work["plan_sha256"]
    ):
        raise ValueError(
            "physical request requires window/plan scope and a fixed plan digest"
        )
    checked_physical(work, row["hardware"]["variant"])


def validate_vector(kind, work, row):
    if kind == "vf_stream":
        work_fields(
            work,
            {
                "stream",
                "rv_frequency_mhz",
                "rv_clock_source",
                "fallback_instructions",
            },
            {"stream"},
        )
        checked_stream(work["stream"], row["hardware"]["variant"])
        if "rv_frequency_mhz" in work:
            number(work["rv_frequency_mhz"], "RV clock", True)
            if (
                not isinstance(work.get("rv_clock_source"), str)
                or not work["rv_clock_source"].strip()
            ):
                raise ValueError("RV frequency requires its source")
        if "fallback_instructions" in work:
            vector_instructions(work["fallback_instructions"])
    else:
        work_fields(work, {"instructions"}, {"instructions"})
        vector_instructions(work["instructions"])


def validate_matmul(work):
    work_fields(work, {"shape", "k_block"}, {"shape", "k_block"})
    shape = work["shape"]
    if not isinstance(shape, list) or len(shape) != 3:
        raise ValueError(
            "shape must be physical [M,N,K] and specify a valid fixed K block"
        )
    if (
        any(type(x) is not int or not 0 < x <= 2**20 for x in [*shape, work["k_block"]])
        or work["k_block"] > shape[2]
    ):
        raise ValueError(
            "shape must be physical [M,N,K] and specify a valid fixed K block"
        )
    if not isinstance(work["dtype"], list) or work["dtype"] not in (
        ["bf16", "bf16", "fp32"],
        ["fp16", "fp16", "fp32"],
    ):
        raise ValueError("reviewed MAD service supports BF16/FP16 to FP32 only")


def validate(row):
    work, scope = row["work"], row["scope"]
    if not isinstance(work, dict):
        raise ValueError("missing fixed work object")
    kind = work.get("kind")
    if kind == "formula":
        work_fields(
            work, {"formula", "inputs", "outputs"}, {"formula", "inputs", "outputs"}
        )
        checked_declaration(work)
        if scope != "formula":
            raise ValueError("formula request requires formula scope")
        return
    if kind == "physical":
        validate_physical(work, scope, row)

        return
    if scope != "service":
        raise ValueError("local work requires service scope")
    if kind in {"vector", "vf_stream"}:
        validate_vector(kind, work, row)

    elif kind == "matmul":
        validate_matmul(work)

    elif kind == "move":
        work_fields(work, {"route", "bytes", "tier"}, {"route", "bytes"})
        if (
            tuple(work["route"]) not in MOVES
            or type(work["bytes"]) is not int
            or work["bytes"] <= 0
        ):
            raise ValueError("unreviewed move route or invalid physical byte count")
        if work.get("tier") not in {None, "HBM", "L2"}:
            raise ValueError("unreviewed memory tier")
        if isinstance(work["dtype"], list) and len(set(work["dtype"])) != 1:
            raise ValueError(
                "route model only covers same-dtype movement; use physical FIX for conversion"
            )
    else:
        raise ValueError(f"unknown work kind: {kind}")


def raw_reference(chain, row, tool, raw, output=None):
    key = signature(row, tool)
    path = chain.root / "cost-cache/raw" / (key + ".json")
    write_json(path, raw)
    ref = {"path": f"cost-cache/raw/{key}.json", "sha256": digest(raw)}
    if output is not None:
        ref["artifacts"] = {
            name: str((output / "result" / name).relative_to(chain.root))
            for name in ("trace.json", "assignment.json", "params.json", "result.json")
        }
    return ref


def record(
    row, tool, engine, raw, value, unit, clock, evidence, includes, excludes, **extra
):
    ref = row["hardware"]["reference_frequency_mhz"]
    if (
        "snapshot" in row["hardware"]
        and row["hardware"]["snapshot"] != tool["hardware"]["sha256"]
    ):
        raise ValueError(
            "requested hardware snapshot does not match the selected engine"
        )
    return {
        "source": tool["source"],
        "version": tool["version"],
        "engine": engine,
        "evidence": evidence,
        "source_unit": unit,
        "source_value": str(value),
        "source_frequency_mhz": clock,
        "reference_frequency_mhz": ref,
        "service_cycles": str(cycles(value, unit, clock, ref)),
        "includes": includes,
        "excludes": excludes,
        "coverage": "local service",
        "raw": raw,
        "work_signature": digest(
            {k: v for k, v in row["work"].items() if k != "charge_id"}
        ),
        **extra,
    }


def evaluate_vector(path, profile, instructions):
    spec = importlib.util.spec_from_file_location(
        "cann_vector_estimation", path / VECTOR_FILES[0]
    )
    model = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(model)
    inputs = {
        "case_id": "fixed_service",
        "hardware_variant": profile,
        "active_vector_cores": 1,
        "tile_count": 1,
        "launch_floor_model": "none",
        "vector": {"instructions": instructions},
    }
    result = model.evaluate_case(
        inputs, read_json(path / VECTOR_FILES[1]), read_json(path / VECTOR_FILES[2])
    )
    if (
        result["hardware_variant"] != profile
        or result["active_vector_cores"] != 1
        or result["launch_floor_us"]
    ):
        raise ValueError("Vector changed active cores, hardware or launch scope")
    return result


def vector_adapter(chain, row, instructions, reasons=()):
    source = chain.vector()
    if not source:
        raise ValueError("CANN Vector snapshot unavailable")
    path, identity = source
    variant = row["hardware"]["variant"]
    aliases = {"ascend_950PR": "ascend950pr_9589"}
    profile = aliases.get(variant, variant)
    if profile not in identity["variants"]:
        raise ValueError(f"Vector snapshot does not cover {variant}")
    entry = identity["variants"][profile]
    tool = {k: v for k, v in identity.items() if k != "variants"}
    tool["hardware"] = {
        **tool["hardware"],
        "variant": profile,
        "frequency": entry["frequency"],
        "core_counts": entry["core_counts"],
    }
    tool["adapter"] = "single-AIV instructions"

    def run():
        result = evaluate_vector(path, profile, instructions)

        return record(
            row,
            tool,
            "VF",
            raw_reference(chain, row, tool, result),
            result["vector_time_us"],
            "us",
            entry["frequency"]["vector_freq_mhz"],
            "lower_bound",
            ["single AIV instruction resource and issue throughput"],
            [
                "instruction dependency latency",
                "GM/UB transfers",
                "host launch",
                "cross-core synchronization",
            ],
            assumptions=["isolated instruction throughput"],
            fallback=list(reasons),
        )

    return tool, run


def vf_record(chain, row, tool, result, work):
    raw = raw_reference(chain, row, tool, result)
    raw_clock = result["provenance"].get("rv_frequency_mhz")
    clock = work.get("rv_frequency_mhz", raw_clock)
    if clock is None:
        raise ValueError(
            f"RV clock is unknown; source RV cycles {result['cycles']}; raw {raw['path']}"
        )
    number(clock, "RV clock frequency", True)
    if raw_clock is not None and number(raw_clock, "native RV clock", True) != number(
        clock, "RV clock", True
    ):
        raise ValueError("native RV clock differs from requested evidence")
    return record(
        row,
        tool,
        "VF",
        raw,
        result["cycles"],
        "cycle",
        clock,
        "proxy",
        ["fixed VF call head, body and tail according to RV model"],
        [
            "device timing",
            "outer kernel launch",
            "inter-core waits",
            "other engine resources",
        ],
        assumptions=[work.get("rv_clock_source", "RV frequency reported by predictor")],
    )


def physical_record(chain, row, tool, result, work, clock, output):
    coverage_fields = ("scope", "mapped", "trace_events", "unpriced_notifications")
    return {
        "source": tool["source"],
        "version": tool["version"],
        "evidence": "analytical" if result["model_calibrated"] else "proxy",
        "source_value": str(result["cycles"]),
        "source_unit": "cycle",
        "source_frequency_mhz": clock,
        "elapsed_reference_cycles": str(
            cycles(
                result["cycles"],
                "cycle",
                clock,
                row["hardware"]["reference_frequency_mhz"],
            )
        ),
        "coverage": {name: result[name] for name in coverage_fields},
        "attributed_events": result["attributed_events"],
        "plan_sha256": work["plan_sha256"],
        "work_signature": digest({k: v for k, v in work.items() if k != "charge_id"}),
        "raw": raw_reference(chain, row, tool, result, output),
        "includes": ["fixed physical execution and trace"],
        "excludes": [
            "device timing",
            "uncalibrated services or notifications as indicated by coverage",
        ],
    }


def select_opmodel(row, chain):
    work = row["work"]
    capability = "vf_stream" if work["kind"] == "vf_stream" else "physical"
    source = chain.opmodel(capability)
    if not source:
        raise ValueError(f"reviewed OpModel {capability} capability unavailable")
    python, probe = source
    profile = probe["profiles"].get(row["hardware"]["variant"])
    if not profile:
        raise ValueError("OpModel hardware profile not covered")
    if (
        "snapshot" in row["hardware"]
        and row["hardware"]["snapshot"] != profile["sha256"]
    ):
        raise ValueError("requested hardware snapshot does not match OpModel")
    tool = {
        "source": "OpModel "
        + (
            "predict_stream"
            if capability == "vf_stream"
            else ("run_native_case" if work["kind"] == "physical" else "CycleModel")
        ),
        "version": probe["version"],
        "hardware": profile,
        "release": PYPI + "/opmodel/" + probe["version"] + "/json",
        "capability": capability,
    }
    if capability == "vf_stream":
        tool["vf_native_runtime_sha256"] = probe["vf_native_runtime_sha256"]
    return work, capability, python, profile, tool


def cycle_record(chain, row, tool, result, clock):
    return record(
        row,
        tool,
        result["engine"],
        raw_reference(chain, row, tool, result),
        result["cycles"],
        "cycle",
        clock,
        "analytical",
        ["fixed resource service"],
        [
            "queueing",
            "inter-core waits",
            "shared contention",
            "outer launch",
            "dtype conversion startup and layout effects outside the route model",
        ],
    )


def linux_op_adapter(chain, row):
    work, capability, python, profile, tool = select_opmodel(row, chain)

    def run():
        output = None
        if work["kind"] == "physical":
            root = chain.root / "cost-cache/physical"
            root.mkdir(parents=True, exist_ok=True)
            output = Path(tempfile.mkdtemp(prefix="fixed-", dir=root))
        try:
            result = json.loads(
                command(
                    [python, "-EsB", SCRIPT / "opmodel_backend.py", "run"],
                    90,
                    canonical({"row": row, "output": str(output)}),
                ).stdout
            )
            if capability == "vf_stream":
                return vf_record(chain, row, tool, result, work)

            clock = float(
                number(result["clock_ghz"], "OpModel source clock", True) * 1000
            )
            if clock != float(
                number(profile["clock_ghz"], "snapshot clock", True) * 1000
            ):
                raise ValueError("trace clock differs from the selected hardware")
            if work["kind"] == "physical":
                return physical_record(chain, row, tool, result, work, clock, output)

            return cycle_record(chain, row, tool, result, clock)

        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            if output is not None:
                shutil.rmtree(output)
            raise

    return tool, run


def estimate(chain, row, cached):
    kind = row["work"]["kind"]
    if kind == "formula":
        raise ValueError(
            "paired OpModel lower-bound standalone script unavailable; VEC and whole-formula cost unknown"
        )
    if kind == "vector":
        remote = getattr(chain, "remote_results", {}).get(row["request_id"])
        if remote is not None:
            if remote["status"] != "ok" and "request_id" not in remote:
                raise ValueError(remote["reason"])
            return remote
        return cached(row, *vector_adapter(chain, row, row["work"]["instructions"]))
    try:
        if os.name == "nt":
            report = chain.remote_results[row["request_id"]]
            if report["status"] == "ok":
                return report
            raise ValueError(report["reason"])
        return cached(row, *linux_op_adapter(chain, row))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        fallback = row["work"].get("fallback_instructions")
        if not fallback or not getattr(chain, "allow_fallback", True):
            raise ValueError(message(error)) from error
        if os.name == "nt" and not chain.vector():
            raise ValueError(message(error)) from error
        return cached(row, *vector_adapter(chain, row, fallback, [message(error)]))
