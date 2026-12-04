#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Build source-bound execution plans and measured costs from marked msprof launches."""

import sys

import argparse
import csv
from dataclasses import asdict
from decimal import Decimal
import json
from math import isfinite
from pathlib import Path
import shutil
from statistics import median


# Importing plugin_paths makes the bundled packages available to standalone scripts.
try:
    from scripts import plugin_paths
except ImportError:  # Direct execution places scripts/ on the import path.
    import plugin_paths

from campaign_foundation.config import CampaignConfig
from campaign_foundation.profiled_alternative import PROFILED_STAGES
from campaign_foundation.realization import source_hashes
from campaign_foundation.state import _digest
from cost_model.cli_output import write_json_line
from cost_model import (
    Buffer,
    CasePlan,
    CostModel,
    OperatorPlan,
    Phase,
    Primitive,
    Profile,
    Record,
    Step,
    WorkGroup,
)
from cost_model.contracts import read_campaign
from cost_model.graph import DTYPE_BYTES
from cost_model.profile import (
    CSV_SCHEMA,
    SCHEMA as PROFILE_SCHEMA,
    digest,
    file_digest,
    write_manifest,
)
from scripts.prepare_reference import reference_document


MARKER = "aclnnArgMax_ArgMaxV2AiCore_ArgMaxV2"
MARKER_CAST = "aclnnArgMax_CastAiCore_Cast"
CORE_TYPES = {
    "AI_CORE": "Cube",
    "AI_VECTOR_CORE": "Vector",
    "MIX_AIC": "Cube",
    "MIX_AIV": "Vector",
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        stream.write("\n")


def load_capture(directory, campaign):
    manifest = read_json(directory / "manifest.json")
    if (
        manifest["case_ids"] != list(campaign.case_ids)
        or manifest["identity"] != campaign.identity
        or manifest["task_hashes"] != campaign.task_hashes
    ):
        raise ValueError("capture uses different benchmark cases")
    return read_capture(
        directory, manifest, manifest["marker"], manifest["marker_auxiliary"]
    )


def _has_valid_marker_manifest(marker, auxiliary, manifest):
    if not isinstance(marker, str) or not marker:
        return False
    if not isinstance(auxiliary, list) or any(
        (
            not isinstance(symbol, str) or not symbol or symbol == marker
            for symbol in auxiliary
        )
    ):
        return False
    return not (type(manifest["samples"]) is not int or manifest["samples"] < 2)


def read_capture(directory, manifest, marker, auxiliary):
    if not _has_valid_marker_manifest(marker, auxiliary, manifest):
        raise ValueError("capture has invalid marker or sample metadata")
    if file_digest(Path(manifest["extension"])) != manifest["extension_sha256"]:
        raise ValueError("captured runtime extension changed")
    csv_files = sorted(
        directory.glob("PROF_*/mindstudio_profiler_output/op_summary*.csv")
    )
    if len({file_digest(path) for path in csv_files}) != 1:
        raise ValueError(f"expected one unique op_summary capture in {directory}")
    with csv_files[0].open(newline="", encoding="utf-8-sig") as stream:
        rows = sorted(
            csv.DictReader(stream),
            key=lambda row: Decimal(row["Task Start Time(us)"].strip()),
        )
    mode = manifest.get("marker_mode", "start")
    if mode not in {"start", "paired"}:
        raise ValueError("unsupported capture marker mode")
    blocks = []
    active = False
    for row in rows:
        name = row["Op Name"]
        if name == marker:
            active = mode == "start" or not active
            if active:
                blocks.append([])
        elif active and name not in auxiliary:
            blocks[-1].append(row)
    expected = len(manifest["case_ids"]) * manifest["samples"]
    if len(blocks) != expected or (mode == "paired" and active):
        raise ValueError(f"{directory}: expected {expected} markers, got {len(blocks)}")
    return manifest, csv_files[0], blocks


def load_legacy_capture(directory, campaign):
    if campaign.identity["operator"] != "GroupedMatmul":
        raise ValueError("legacy captures require GroupedMatmul")
    manifest = read_json(directory / "manifest.json")
    prefix = campaign.identity["rel_path"] + "_"
    expected = [case_id.removeprefix(prefix) for case_id in campaign.case_ids]
    if (
        manifest["case_ids"] != expected
        or manifest["task_sha256"] != campaign.identity["case_manifest_sha256"]
    ):
        raise ValueError("capture uses different benchmark cases")
    return read_capture(directory, manifest, MARKER, [MARKER_CAST])


def topology_cases(data, campaign, excluded, *, legacy=False):
    prefix = campaign.identity["rel_path"] + "_"
    cases = {}
    for row in data["case_runs"]:
        case = str(row["case_id"])
        if not case.startswith(prefix):
            case = prefix + case
        if case in cases:
            raise ValueError(f"duplicate topology for {case}")
        seq = row["target_kernel_sequence"]
        if (
            not isinstance(seq, list)
            or not seq
            or any(
                not isinstance(symbol, str) or not symbol or symbol in excluded
                for symbol in seq
            )
        ):
            raise ValueError(
                f"{case}: topology requires nonempty launches distinct from the marker"
            )
        reservations = row.get("ub_buffers", [{} for _ in seq])
        if (
            not isinstance(reservations, list)
            or len(reservations) != len(seq)
            or any(
                not isinstance(item, dict)
                or any(
                    not key or type(size) is not int or size < 1
                    for key, size in item.items()
                )
                for item in reservations
            )
        ):
            raise ValueError(
                f"{case}: specify audited UB buffers in bytes for each launch"
            )
        cases[case] = seq, reservations
    expected = set(campaign.case_ids)
    if not expected <= cases.keys() or (not legacy and expected != cases.keys()):
        raise ValueError("topology cases differ from the campaign")
    return cases


def _verify_capture_sources(campaign, source, legacy, manifest, name):
    operator = campaign.identity["operator"]
    pins = source_hashes(source, operator)
    if legacy:
        captured_pins = source_hashes(Path(manifest["runtime"]), operator)
    else:
        captured_pins = manifest["source_hashes"]
        if _digest(source) != manifest["source_sha256"]:
            raise ValueError(f"{name}: capture uses a different source snapshot")
        if (
            "runtime" in manifest
            and source_hashes(Path(manifest["runtime"]), operator) != captured_pins
        ):
            raise ValueError(f"{name}: captured runtime source changed")
    if captured_pins != pins:
        raise ValueError(
            f"{name}: profiled binary and intended source tree have different sources"
        )
    return operator, pins


def _capture_topology(topology, legacy, manifest, campaign):
    topology_data = read_json(topology)
    excluded = (
        {MARKER, MARKER_CAST}
        if legacy
        else {manifest["marker"], *manifest["marker_auxiliary"]}
    )
    expected = topology_cases(topology_data, campaign, excluded, legacy=legacy)
    core_types = {**CORE_TYPES, **topology_data.get("core_types", {})}
    if set(core_types.values()) - {"Vector", "Cube"}:
        raise ValueError("topology core types must be Vector or Cube")
    return expected, core_types


def _archive_capture(output, name, raw, manifest, topology, pins):
    evidence = output / "captures"
    evidence.mkdir(exist_ok=True)
    dest = evidence / f"{name}-op_summary.csv"
    shutil.copyfile(raw, dest)
    refs = ((f"raw/{name}-op_summary.csv", file_digest(dest)),)
    measurement = {
        "manifest": manifest,
        "raw_sha256": file_digest(dest),
        "topology_sha256": file_digest(topology),
        "source_hashes": pins,
        "cases": {},
    }
    return refs, measurement


def _verify_launch_signatures(case_rows, expected, case_id, name):
    signature = [
        (row["Op Name"], row["Task Type"], row["Block Num"]) for row in case_rows[0]
    ]
    expected_symbols, reservations = expected[case_id]
    if [kernel for kernel, _, _ in signature] != expected_symbols:
        raise ValueError(
            f"{name}/{case_id}: captured launches differ from the source-bound topology"
        )
    if any(
        [(row["Op Name"], row["Task Type"], row["Block Num"]) for row in sample]
        != signature
        for sample in case_rows
    ):
        raise ValueError(
            f"{name}/{case_id}: observed launch signatures vary between samples"
        )
    # Launch durations are opaque and keyed by the entire case and symbol.
    return signature, reservations


def _launch_dtype(campaign, pos):
    dtypes = campaign.rows[pos][1] or []
    if isinstance(dtypes, str):
        dtypes = [dtypes]
    dtype = next(
        (item for item in dtypes if isinstance(item, str) and item in DTYPE_BYTES),
        "uint8",
    )
    return dtype


def _launch_measurements(
    task, core_types, name, case_id, kernel, count, index, case_rows
):
    if task not in core_types:
        raise ValueError(
            f"{name}/{case_id}/{kernel}: unsupported profiler task type {task}"
        )
    core = core_types[task]
    cores = int(count)
    times_ns = [
        float(sample[index]["Task Duration(us)"]) * 1000 for sample in case_rows
    ]
    if not all(isfinite(time) and time > 0 for time in times_ns):
        raise ValueError(f"{name}/{case_id}/{kernel}: invalid device timing")
    return core, cores, times_ns


def _append_launch_phase(reservations, index, phases, key, cores, core):
    buffers = tuple(
        Buffer(buffer, "uint8", size) for buffer, size in reservations[index].items()
    )
    phases.append(
        Phase(
            (WorkGroup(buffers, (Step(f"launch-{index}", key),), cores=cores),),
            core,
            launch_blocks=cores,
            includes_task_start=True,
        )
    )


def _duration_record(key, times_ns, refs):
    return Record(
        key, median(times_ns), "msprof device kernel duration median", raw_files=refs
    )


def _launch_receipt(kernel, core, cores, times_ns, reservation):
    return {
        "symbol": kernel,
        "core_type": core,
        "blocks": cores,
        "sample_ns": times_ns,
        "median_ns": median(times_ns),
        "ub_buffers": reservation or None,
    }


def build_plan(
    name, campaign, source, capture, topology, output, device, *, legacy=False
):
    reader = load_legacy_capture if legacy else load_capture
    manifest, raw, blocks = reader(capture, campaign)
    if manifest["device"] != device.soc:
        raise ValueError(f"{name}: profiler device differs from profile device")
    operator, pins = _verify_capture_sources(campaign, source, legacy, manifest, name)
    expected, core_types = _capture_topology(topology, legacy, manifest, campaign)
    refs, measurement = _archive_capture(output, name, raw, manifest, topology, pins)
    cases, records = [], []
    samples = manifest["samples"]
    for pos, case_id in enumerate(campaign.case_ids):
        case_rows = blocks[pos * samples: (pos + 1) * samples]
        signature, reservations = _verify_launch_signatures(
            case_rows, expected, case_id, name
        )
        dtype = _launch_dtype(campaign, pos)
        phases, launches = [], []
        for index, (kernel, task, count) in enumerate(signature):
            core, cores, times_ns = _launch_measurements(
                task, core_types, name, case_id, kernel, count, index, case_rows
            )
            case_key = (
                case_id.removeprefix(campaign.identity["rel_path"] + "_")
                if legacy
                else case_id
            )
            key = Primitive(
                f"Ascend:{operator}Kernel",
                dtype,
                dtype,
                f"{core}/{name}/case-{case_key}/launch-{index}/{kernel}",
                32,
                cores,
            )
            _append_launch_phase(reservations, index, phases, key, cores, core)
            records.append(_duration_record(key, times_ns, refs))
            launches.append(
                _launch_receipt(kernel, core, cores, times_ns, reservations[index])
            )
        measurement["cases"][case_id] = launches
        cases.append(CasePlan(case_id, tuple(phases)))
    return OperatorPlan(name, tuple(cases)), records, measurement


def _plan_argument_parser(legacy):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in (
        "campaign",
        "device-profile",
        "output",
        "baseline-source",
        "baseline-capture",
        "baseline-topology",
    ):
        parser.add_argument(f"--{key}", required=True, type=Path)
    for key in ("alternative-source", "alternative-capture", "alternative-topology"):
        parser.add_argument(f"--{key}", required=legacy, type=Path)
    parser.add_argument("--alternative-name", default="alternative")
    parser.add_argument(
        "--extra-alternative",
        action="append",
        default=[],
        nargs=4,
        metavar=("NAME", "SOURCE", "CAPTURE", "TOPOLOGY"),
    )
    parser.add_argument("--proposal-metadata", type=Path)
    parser.add_argument(
        "--stage",
        choices=("math", "dataflow", "tiling"),
        help="write a ready-to-use profiled-alternative manifest using proposal metadata",
    )
    return parser


def _alternative_inputs(args, parser):
    alternative = (
        args.alternative_source,
        args.alternative_capture,
        args.alternative_topology,
    )
    if any(alternative) and not all(alternative):
        parser.error("supply source, capture and topology together for an alternative")
    variants = [(args.alternative_name, *alternative)] if all(alternative) else []
    variants.extend(
        (row[0], *(Path(path) for path in row[1:])) for row in args.extra_alternative
    )
    if args.stage and (not variants or not args.proposal_metadata):
        parser.error("--stage requires alternatives and --proposal-metadata")
    names = [row[0] for row in variants]
    if len(set(names)) != len(names) or any(
        not name
        or name == "baseline"
        or not all(ch.isalnum() or ch == "-" for ch in name)
        for name in names
    ):
        raise ValueError(
            "alternative names must be unique and contain only letters, numbers and hyphens"
        )
    if any(
        args.output.resolve().is_relative_to(path.resolve(strict=True))
        for path in (args.baseline_source, *(row[1] for row in variants))
    ):
        raise ValueError("plan output must be outside the pinned source snapshots")
    return variants


def _build_profiled_variants(campaign, args, device, legacy, variants):
    baseline, first, baseline_receipt = build_plan(
        "baseline",
        campaign,
        args.baseline_source,
        args.baseline_capture,
        args.baseline_topology,
        args.output,
        device,
        legacy=legacy,
    )
    plans = [(baseline, baseline_receipt)]
    records = list(first)
    for name, source, capture, topology in variants:
        plan, costs, receipt = build_plan(
            name,
            campaign,
            source,
            capture,
            topology,
            args.output,
            device,
            legacy=legacy,
        )
        plans.append((plan, receipt))
        records.extend(costs)
    return baseline, baseline_receipt, plans, records


def _write_profile_bundle(device, records, args, plans, config):
    identity = {
        "schema": PROFILE_SCHEMA,
        "csv_schema": CSV_SCHEMA,
        "device": asdict(device),
        "grid": [asdict(row.key) for row in records],
        "overheads": [],
    }
    bundle = args.output / digest(identity)
    bundle.mkdir()
    (args.output / "captures").rename(bundle / "raw")
    profile_path = bundle / "profile.json"
    write_manifest(profile_path, identity, records)
    model = CostModel(Profile.load(profile_path))
    estimates = model.evaluate_plans(
        tuple(plan for plan, _ in plans), device_id=config.soc
    )
    if any(row.score_ns is None for row in estimates.variants):
        raise ValueError("a profiled plan has incomplete or unsupported launch costs")
    return profile_path, estimates


def _read_proposal_metadata(args, config):
    metadata = {}
    if args.proposal_metadata:
        declared = read_json(args.proposal_metadata)
        if declared.get("operator", config.operator) != config.operator:
            raise ValueError("proposal metadata names a different operator")
        baseline_pin = declared.get("baseline_source_sha256")
        if baseline_pin and _digest(args.baseline_source) != baseline_pin:
            raise ValueError("proposal metadata names a different baseline source")
        metadata = {row["id"]: row for row in declared["proposals"]}
        if len(metadata) != len(declared["proposals"]):
            raise ValueError("duplicate IDs in proposal metadata")
    return metadata


def _write_measured_plan(args, plan, campaign, receipt):
    write_json(
        args.output / f"{plan.name}-plan.json",
        {
            "schema": "device-execution-plan-v1",
            "case_ids": campaign.case_ids,
            "variants": [asdict(plan)],
        },
    )
    write_json(args.output / f"{plan.name}-measurement.json", receipt)


def _validate_proposal_source(metadata, plan, receipt, sources):
    item = metadata.get(plan.name, {})
    if (
        item.get("topology_sha256", receipt["topology_sha256"])
        != receipt["topology_sha256"]
    ):
        raise ValueError(f"{plan.name}: topology differs from the proposal")
    source = sources[plan.name]
    source_pin = _digest(source)
    if item.get("source_sha256", source_pin) != source_pin:
        raise ValueError(f"{plan.name}: source differs from the proposal")
    return item, source, source_pin


def _write_alternative_proposal(args, plan, legacy, config, item, campaign):
    proposal = args.output / f"{plan.name}.json"
    write_json(
        proposal,
        {
            "id": "profiled-direct-launch-alternative"
            if legacy and plan.name == "alternative"
            else plan.name,
            "title": f"Profiled {config.operator} {plan.name}",
            "expected_mechanism": item.get(
                "expected_mechanism",
                "Change the device launch schedule and measured device time.",
            ),
            "affected_case_ids": campaign.case_ids,
            "cases": [asdict(case) for case in plan.cases],
        },
    )
    return proposal


def _stage_handoff(item, args, plan, prepared, source, source_pin, proposal):
    stage = item.get("stage", args.stage)
    if stage not in PROFILED_STAGES:
        raise ValueError(f"{plan.name}: invalid stage {stage!r}")
    checks = item.get("source_checks", [])
    if {check["kind"] for check in checks} != {
        "graph",
        "tiling",
        "allocation",
        "synchronization",
    }:
        raise ValueError(
            f"{plan.name}: manifest generation requires all four source check kinds"
        )
    prepared.append(
        {
            "source": str(source),
            "source_sha256": source_pin,
            "proposal": proposal.name,
            "proposal_sha256": file_digest(proposal),
            "source_checks": checks,
            "stage": stage,
        }
    )


def _summarize_profile_plan(profile_path, campaign, records, estimates):
    write_json_line(
        {
            "profile": str(profile_path.resolve()),
            "cases": len(campaign.case_ids),
            "cube_costs": sum(
                record.key.path.startswith("Cube/") for record in records
            ),
            "vector_costs": sum(
                record.key.path.startswith("Vector/") for record in records
            ),
            "modeled_ns": {row.name: row.score_ns for row in estimates.variants},
        },
        sys.stdout,
        indent=2,
    )


def main(*, legacy=False):
    parser = _plan_argument_parser(legacy)
    args = parser.parse_args()
    config = CampaignConfig.load(args.campaign)
    config.verify_sources()
    campaign = read_campaign(args.campaign)
    device = Profile.load(args.device_profile).device
    variants = _alternative_inputs(args, parser)
    args.output.mkdir()
    baseline, baseline_receipt, plans, records = _build_profiled_variants(
        campaign, args, device, legacy, variants
    )
    profile_path, estimates = _write_profile_bundle(
        device, records, args, plans, config
    )
    metadata = _read_proposal_metadata(args, config)
    prepared = []
    sources = {name: source.resolve() for name, source, _, _ in variants}
    for plan, receipt in plans:
        _write_measured_plan(args, plan, campaign, receipt)
        if plan.name == "baseline":
            continue
        item, source, source_pin = _validate_proposal_source(
            metadata, plan, receipt, sources
        )
        proposal = _write_alternative_proposal(
            args, plan, legacy, config, item, campaign
        )
        if args.stage:
            _stage_handoff(item, args, plan, prepared, source, source_pin, proposal)
    write_json(
        args.output / "reference.json",
        reference_document(campaign, baseline, baseline_receipt["source_hashes"]),
    )
    if args.stage:
        write_json(
            args.output / "profiled-alternative.json",
            {
                "operator": config.operator,
                "case_ids": campaign.case_ids,
                "stage": args.stage,
                "baseline_source_sha256": _digest(args.baseline_source),
                "alternatives": prepared,
            },
        )
    _summarize_profile_plan(profile_path, campaign, records, estimates)


if __name__ == "__main__":
    main()
