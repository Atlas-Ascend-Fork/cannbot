# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Validate class-specific cross-SoC factors and materialize a portable CRC profile."""

import argparse
import json
import shutil
import sys
from collections import defaultdict
from dataclasses import replace
from math import isfinite
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory

from cost_model.cli_output import write_json_line
from cost_model.graph import DTYPE_BYTES
from cost_model.operations import PIPES, TRANSFERS
from cost_model.profile import Primitive, Profile, digest, write_manifest


def transfer_class(key):
    if key.op in TRANSFERS:
        size = key.elements * DTYPE_BYTES[key.dtype]
        return f"{key.op}/{'short' if size <= 4096 else 'stream'}"
    if key.op == "MMAD":
        return "Cube"
    if PIPES.get(key.op) == "Vector":
        return "Vector"
    return None


def _matches_transfer_target(samples, target, profile, source):
    if samples["unit"] != "ns" or target != profile.device.soc:
        return False
    if not source or source == target or source != profile.modeled_soc:
        return False
    return samples["profile_fingerprint"] == profile.fingerprint


def _is_valid_transfer_sample(key, seen, group, r, source, ns, sample):
    if key in seen or group is None or r is None:
        return False
    if not r.ns or r.modeled_soc != source:
        return False
    if type(ns) not in (float, int) or not isfinite(ns) or ns <= 0:
        return False
    return isinstance(sample.get("source"), str) and bool(sample["source"].strip())


def _can_transfer_record(info, r, source):
    if not (info.get("accepted") and r.ns and (r.modeled_soc == source)):
        return False
    return r.issue_interval_ns is None and info["min_ns"] <= r.ns <= info["max_ns"]


def _group_transfer_samples(samples, profile, source):
    groups, seen = defaultdict(list), set()
    for sample in samples["records"]:
        key, ns = Primitive(**sample["key"]), sample["ns"]
        r = profile.records.get(key)
        group = transfer_class(key)
        if not _is_valid_transfer_sample(key, seen, group, r, source, ns, sample):
            raise ValueError(
                "expected unique borrowed signatures and positive measured target costs with provenance"
            )
        seen.add(key)
        groups[group].append((r.ns, ns))
    return groups


def _fit_transfer_groups(groups):
    report = {}
    for group, pairs in sorted(groups.items()):
        info = {"signatures": len(pairs), "accepted": False}
        report[group] = info
        # Every held-out signature is predicted exclusively from other signatures.
        if len(pairs) < 4:
            continue
        ratios = [actual / raw for raw, actual in pairs]
        errors = [
            abs(raw * median(ratios[:i] + ratios[i + 1:]) - actual)
            for i, (raw, actual) in enumerate(pairs)
        ]
        before = [abs(raw - actual) for raw, actual in pairs]
        worst = max(err / actual for err, (_, actual) in zip(errors, pairs))
        info.update(
            mae_ns=mean(errors),
            baseline_mae_ns=mean(before),
            worst_relative_error=worst,
        )
        if mean(errors) < mean(before) and worst <= 0.25:
            info.update(
                accepted=True,
                factor=median(ratios),
                min_ns=min(x for x, _ in pairs),
                max_ns=max(x for x, _ in pairs),
            )
    return report


def calibrate(profile, samples):
    source, target = samples["source_soc"], samples["soc"]
    if not _matches_transfer_target(samples, target, profile, source):
        raise ValueError(
            "transfer data must match source SoC, target SoC, unit and base profile"
        )
    groups = _group_transfer_samples(samples, profile, source)
    report = _fit_transfer_groups(groups)
    records, changed = [], 0
    for r in profile.records.values():
        info = report.get(transfer_class(r.key), {})
        if _can_transfer_record(info, r, source):
            r = replace(
                r,
                ns=r.ns * info["factor"],
                source=f"{r.source}; class transfer {source} to {target}",
            )
            changed += 1
        records.append(r)
    return records, {
        "source_soc": source,
        "target_soc": target,
        "classes": report,
        "adjusted_records": changed,
    }


def _copy_raw_samples(records, folder, source_path):
    for raw in {p for r in records for p, _ in r.raw_files}:
        out = folder / raw
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_path.parent / raw, out)


def _publish_transferred_profile(destination, records, source_path, identity, base):
    with TemporaryDirectory(dir=destination.parent) as tmp:
        folder = Path(tmp) / destination.name
        folder.mkdir()
        _copy_raw_samples(records, folder, source_path)
        write_manifest(
            folder / "profile.json", identity, records, modeled_soc=base.modeled_soc
        )
        Profile.load(folder / "profile.json")
        try:
            folder.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise


def export_profile(source_path, sample_path, cache):
    base = Profile.load(source_path)
    samples = json.loads(sample_path.read_text(encoding="utf-8"))
    records, report = calibrate(base, samples)
    if not report["adjusted_records"]:
        return {**report, "profile": str(source_path)}
    manifest = json.loads(source_path.read_text(encoding="utf-8"))
    identity = dict(
        manifest["content"]["identity"],
        class_transfer={
            "version": 1,
            "base_manifest": manifest["sha256"],
            "measurements": samples,
            "validation": report,
        },
    )
    cache.mkdir(parents=True, exist_ok=True)
    fingerprint = digest(identity)
    destination = cache / fingerprint
    if not destination.exists():
        _publish_transferred_profile(destination, records, source_path, identity, base)
    Profile.load(destination / "profile.json")
    return {**report, "profile": str(destination / "profile.json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("profile", "measurements", "cache"):
        parser.add_argument("--" + arg, type=Path, required=True)
    args = parser.parse_args()
    try:
        write_json_line(
            export_profile(args.profile, args.measurements, args.cache),
            sys.stdout,
            indent=2,
            allow_nan=False,
        )
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.exit(2, f"transfer calibration failed: {exc}\n")


if __name__ == "__main__":
    main()
