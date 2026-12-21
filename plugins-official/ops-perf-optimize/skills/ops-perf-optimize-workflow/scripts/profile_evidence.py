#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Register independent profiling samples with the original execution identities.

Sample semantics and raw evidence are verified by the reporting entry.
Precision is checked once per frozen implementation.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPORT_SCRIPTS = Path(__file__).resolve().parents[2] / "ops-profiling-report/scripts"
sys.path.insert(0, str(REPORT_SCRIPTS))
from profile_report import positive
import report_contract

from receipts import check_receipt, read, receipt
from prepare_case_sets import case_ids_from_collection
from validate_execution_identity import validate_document

KIND = report_contract.COMPARISON_KIND


def require(value, message):
    if not value:
        raise ValueError(message)


def timestamp(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(result.tzinfo is not None, "timestamps require a timezone")
    return result


def bind(value):
    require(
        isinstance(value, dict)
        and (
            set(value) == {"path", "sha256"}
            or (set(value) == {"path", "sha256", "kind"} and value["kind"] == "file")
        )
        and Path(value["path"]).is_absolute(),
        "canonical absolute artifact receipt required",
    )
    return Path(check_receipt(value)["path"])


def document(value):
    return read(bind(value))


def validate_order(order, variants, samples):
    require(
        isinstance(order, list),
        "all registered slots required",
    )
    seen = {variant: [] for variant in variants}
    for slot, row in enumerate(order):
        require(
            set(row) == {"slot", "variant", "sample_index"}
            and row["slot"] == slot
            and row["variant"] in seen
            and type(row["sample_index"]) is int,
            "slot order/index differs from registration",
        )
        seen[row["variant"]].append(row["sample_index"])
    require(
        all(
            len(indices) >= samples and sorted(indices) == list(range(len(indices)))
            for indices in seen.values()
        ),
        "each variant must cover every registered sample index once",
    )


def execution(identity, soc):
    doc = document(identity["execution_identity"])
    validate_document(
        {"configuration": {"target_socs": [soc]}, "inputs": {"code": doc["source"]}},
        doc,
    )
    generated = identity.get("generated", [])
    for item in generated:
        bind(item)
    runner = identity.get("runner")
    require(
        isinstance(runner, list)
        and runner
        and all(isinstance(x, str) for x in runner)
        and Path(runner[0]).is_absolute(),
        "frozen absolute runner argv required",
    )
    runtime = doc["targets"][0]["runtime"]
    # The original runtime receipt identifies the executable even when the
    # linked worktree was removed after the build files were archived.
    loaded = read(runtime["evidence"]["path"])["loaded_artifacts"]
    launcher = identity.get("launcher")
    if launcher is not None:
        require(
            bind(launcher) == Path(runner[0]).resolve(),
            "launcher path differs from runner",
        )
    else:
        require(
            any(item["path"] == str(Path(runner[0]).resolve()) for item in loaded),
            "launcher receipt required for interpreter or wrapper",
        )
    require(Path(identity.get("cwd", "")).is_absolute(), "frozen runner cwd required")
    return doc


def measurement_standard(plan):
    from summarize_performance_effects import standard_for_manifest

    standard = standard_for_manifest(plan["manifest"]["path"])
    require(
        standard["samples_per_variant"] == plan["samples_per_variant"],
        "sample count differs from current performance standard",
    )
    report_contract.check_standard(plan, standard)
    return standard


def validate_plan(plan_path):
    plan = read(plan_path)
    require(
        plan.get("schema_version") == 1 and plan.get("kind") == KIND,
        "unknown profiling plan",
    )
    count = plan.get("samples_per_variant")
    require(
        type(count) is int and count > 0,
        "independent report protocol differs from registration",
    )
    require(
        type(plan.get("physical_device")) is int
        and plan["physical_device"] >= 0
        and type(plan.get("logical_device")) is int
        and plan["logical_device"] >= 0,
        "physical/logical device identity required",
    )
    frequency = plan.get("frequency_policy", "rated")
    require(
        frequency in ("rated", "record_only"),
        "unknown frequency policy",
    )
    if frequency == "rated":
        require(
            positive(plan.get("rated_frequency_mhz")),
            "positive rated frequency required",
        )
    manifest = document(plan["manifest"])
    require(
        plan["soc"] in manifest["configuration"]["target_socs"],
        "SoC not frozen in manifest",
    )
    if manifest.get("request"):
        bind(manifest["request"])
    bind(plan["tool"])
    report_contract.validate_measurement(plan)
    require(
        isinstance(plan.get("environment"), dict)
        and Path(plan["environment"].get("ASCEND_HOME_PATH", "")).is_absolute(),
        "frozen CANN environment required",
    )
    collection = manifest["collections"][plan["collection"]]
    bind({k: collection[k] for k in ["path", "sha256"]})
    require(
        plan["effect_case_id"] in case_ids_from_collection(collection),
        "case is not frozen",
    )
    # Bind every frozen input file, not just the JSON describing it.
    snapshot = document(plan["snapshot"])
    require(
        snapshot
        and all(isinstance(k, str) and isinstance(v, str) for k, v in snapshot.items()),
        "snapshot must map absolute file paths to SHA256 values",
    )
    for path, digest in snapshot.items():
        bind({"path": path, "sha256": digest})
    policy = document(plan["precision_policy"])
    require(
        policy.get("basis") == "original_comparator",
        "original precision policy required",
    )
    bind(policy["comparator"])
    variants = [plan.get("baseline_variant")]
    if "candidate_variant" in plan:
        variants.append(plan["candidate_variant"])
    require(
        all(isinstance(v, str) and v for v in variants)
        and len(set(variants)) == len(variants)
        and set(plan["identities"]) == set(variants),
        "variant identity coverage mismatch",
    )
    docs = {}
    for variant in variants:
        identity = plan["identities"][variant]
        docs[variant] = execution(identity, plan["soc"])
        precision = document(identity["precision"])
        require(
            precision.get("status") in ["pass", "strict_pass"]
            and precision.get("case_id") == plan["effect_case_id"]
            and precision.get("source") == docs[variant]["source"]
            and precision.get("input_snapshot") == plan["snapshot"]
            and precision.get("execution_identity") == identity["execution_identity"]
            and precision.get("policy") == plan["precision_policy"]
            and precision.get("returncode") == 0,
            "precision is not bound to this source/input/runner",
        )
        bind(precision["comparison_log"])
        payload = precision["actual_output"]
        if payload.get("encoding") == "gzip":
            bind({k: payload[k] for k in ("path", "sha256")})
            # An unchanged compressed file is only decompressed at registration.
            if "uncompressed_sha256" not in payload:
                raise ValueError("missing original digest")
        else:
            bind(payload)
    original = manifest["inputs"]["code"]
    baseline = docs[variants[0]]["source"]
    same_git_tree = (
        baseline.get("identity_method")
        == original.get("identity_method")
        == "git-tree-v1"
        and baseline["sha256"] == original["sha256"]
        and baseline.get("git", {}).get("head_commit")
        == original.get("git", {}).get("head_commit")
    )
    if baseline != original and not same_git_tree:
        mapping = document(plan["identities"][variants[0]]["source_archive"])
        require(
            mapping.get("manifest") == plan["manifest"]
            and mapping.get("original_source") == original
            and mapping.get("original_snapshot") == baseline
            and {k: v for k, v in baseline.items() if k != "path"}
            == {k: v for k, v in original.items() if k != "path"},
            "baseline must preserve original frozen source",
        )
    validate_order(plan.get("order"), variants, count)
    require(
        plan.get("retry_policy") == "failed_without_published_report_only",
        "failure-only retry policy required",
    )
    return plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument(
        "--register", type=Path, help="write a new immutable pre-capture registration"
    )
    args = parser.parse_args()
    try:
        plan = validate_plan(args.plan)
        measurement_standard(plan)
        if args.register:
            for identity in plan["identities"].values():
                output = read(identity["precision"]["path"])["actual_output"]
                if output.get("encoding") == "gzip":
                    from profile_payload import restore

                    restore(output)
            args.register.parent.mkdir(parents=True, exist_ok=True)
            with args.register.open("x") as stream:
                json.dump(
                    {
                        "issued_at": datetime.now(timezone.utc).isoformat(),
                        "artifacts": [receipt(args.plan)],
                    },
                    stream,
                    indent=2,
                )
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(
            json.dumps({"status": "invalid", "reason": str(error)}, ensure_ascii=False)
        )
        return 2
    print(json.dumps({"status": "valid", "plan": str(args.plan.resolve())}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
