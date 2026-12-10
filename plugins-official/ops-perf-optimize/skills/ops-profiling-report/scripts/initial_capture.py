# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""First-task capture using the existing profiler CLIs and raw parsers."""

from collections import Counter, defaultdict
import fcntl
import json
import os
from pathlib import Path
import subprocess

import device_context
from report_common import kernel_family, check_receipt, positive, receipt, require


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def capture(folder, argv, cwd, runner):
    recovered = folder / "recovered"
    manual = recovered / "command.json"
    if manual.is_file():
        # A manual repair may use an equivalent file-based launcher, for example
        # when a profiler mishandles python -c. Preserve the acquisition options.
        cmd = json.loads(manual.read_text())
        prefix = [
            f"--output={recovered / 'raw'}" if arg.startswith("--output=") else arg
            for arg in argv[: -len(runner)]
        ]
        actual = cmd.get("argv", [])
        require(
            cmd.get("returncode") == 0
            and cmd.get("cwd") == str(cwd)
            and cmd.get("basis")
            and isinstance(actual, list)
            and all(isinstance(a, str) and a for a in actual)
            and actual[: len(prefix)] == prefix
            and len(actual) > len(prefix)
            and not actual[len(prefix)].startswith("-")
            and (recovered / "run.log").is_file()
            and (recovered / "raw").is_dir(),
            f"invalid recovered stage: {manual}",
        )
        return recovered
    folder.mkdir(exist_ok=True)
    state = folder / "command.json"
    if state.exists():
        old = json.loads(state.read_text())
        require(old["argv"] == argv, f"command changed: {state}")
        if old.get("returncode") == 0:
            return folder
        require(
            "returncode" in old,
            f"interrupted {folder.name}; inspect {folder} before manual recovery",
        )
        # Keep each failed run and its raw output for investigation.
        archived = folder.with_name(folder.name + "-failed-1")
        n = 1
        while archived.exists():
            n += 1
            archived = folder.with_name(f"{folder.name}-failed-{n}")
        folder.rename(archived)
        folder.mkdir()
    save(state, {"argv": argv, "cwd": str(cwd)})
    log = folder / "run.log"
    with log.open("w") as stream:
        code = subprocess.run(
            argv, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT
        ).returncode
    save(state, {"argv": argv, "cwd": str(cwd), "returncode": code})
    require(code == 0, f"{folder.name} failed ({code}); see {log} and {state}")
    return folder


def detail_records(records, blocks):
    symbols = defaultdict(set)
    for symbol, _, pairs in blocks:
        names = [value for key, value in pairs if key == "Op Name"]
        if len(names) == 1:
            symbols[names[0]].add(symbol)
    detail = []
    for r in records:
        path = Path(r["source"]["path"])
        aliases = symbols[r["op_name"]]
        ordinal = path.parent.name
        runtime = path.parent.parent.name if ordinal.isdecimal() else None
        if not runtime and len(aliases) == 1:
            runtime = next(iter(aliases))
        detail.append(
            dict(
                runtime=runtime or r["op_name"],
                name=r["op_name"],
                type=r.get("op_type"),
                family=kernel_family(r.get("op_type")),
                duration_us=r["duration_us"],
                occurrence=int(ordinal) if ordinal.isdecimal() else None,
                source=str(path),
                line=r["line"],
                device=r["device_id"],
                pid=r["pid"],
                current_frequency_mhz=r.get("current_frequency_mhz"),
                rated_frequency_mhz=r.get("rated_frequency_mhz"),
            )
        )
    return detail


def align(tasks, records, blocks):
    detail = detail_records(records, blocks)
    by_symbol = defaultdict(list)
    for i, row in enumerate(detail):
        by_symbol[row["runtime"]].append(i)
    counts = Counter(t["runtime"] for t in tasks)
    streams = defaultdict(set)
    for task in tasks:
        streams[task["runtime"]].add(task["stream"])
    seen = Counter()
    used = set()
    rows = []
    for task in tasks:
        symbol = task["runtime"]
        candidates = (
            by_symbol.get(symbol, []) if symbol not in ("N/A", "NA", "") else []
        )
        occurrence = seen[symbol]
        seen[symbol] += 1
        if (
            len(candidates) == counts[symbol]
            and len(streams[symbol]) == 1
            and len(candidates) > 1
        ):
            candidates = [
                i for i in candidates if detail[i]["occurrence"] == occurrence
            ]
        elif counts[symbol] != 1:
            candidates = []
        hit = candidates[0] if len(candidates) == 1 else None
        if hit is not None:
            used.add(hit)
        rows.append(
            dict(
                msprof=task,
                msopprof=detail[hit] if hit is not None else None,
                scope="unassigned",
                basis="runtime symbol and occurrence"
                if hit is not None
                else "unresolved",
            )
        )
    rows.extend(
        dict(msprof=None, msopprof=d, scope="unassigned", basis="unresolved")
        for i, d in enumerate(detail)
        if i not in used
    )
    return rows


def apply_review(rows, path):
    # The agent references raw evidence; it cannot replace measured values.
    reviewed = json.loads(path.read_text())["kernel_alignment"]
    require(isinstance(reviewed, list), "expected launch alignment rows")
    for side in ("msprof", "msopprof"):
        indexes = {
            (r[side]["source"], r[side]["line"]): r[side] for r in rows if r[side]
        }
        used = set()
        for row in reviewed:
            require(isinstance(row, dict), "invalid alignment row")
            ref = row.get(side)
            if ref is not None:
                require(
                    isinstance(ref, dict)
                    and isinstance(ref.get("source"), str)
                    and type(ref.get("line")) is int,
                    f"expected source and line for {side}",
                )
                key = (ref["source"], ref["line"])
                require(
                    key in indexes and key not in used,
                    f"invalid or repeated {side} reference: {key}",
                )
                used.add(key)
                row[side] = indexes[key]
            require(
                row.get("basis")
                and row.get("scope") in ("target", "setup", "excluded", "unassigned"),
                "review needs scope and basis",
            )
        require(used == indexes.keys(), f"review omitted {side} evidence")
    require(
        all(r.get("msprof") or r.get("msopprof") for r in reviewed),
        "empty alignment row",
    )
    return reviewed


def initialize(context, root, backend, analysis=None):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return run(context, root, backend, analysis)


def freeze_identity(ctx, root):
    runner = ctx["runner"]
    require(
        isinstance(runner, list)
        and runner
        and all(isinstance(a, str) and a for a in runner),
        "runner argv required",
    )
    require(
        isinstance(ctx["case_id"], str) and ctx["case_id"].strip(), "case_id required"
    )
    require(Path(runner[0]).is_absolute(), "absolute runner executable required")
    cwd = Path(ctx["cwd"]).resolve(strict=True)
    binding = device_context.probe(ctx["application_device"], dict(os.environ))
    device = binding["physical_device"]
    identity = {
        **ctx,
        "device": device,
        "environment": device_context.snapshot(os.environ),
        "runner_files": [
            receipt((cwd / a).resolve()) for a in runner if (cwd / a).is_file()
        ],
    }
    frozen = root / "identity.json"
    if frozen.exists():
        require(
            json.loads(frozen.read_text()) == identity,
            f"initialization identity changed: {frozen}",
        )
    else:
        save(frozen, identity)
    return runner, cwd, device, frozen


def capture_details(op, tasks, ctx, root, device, runner, cwd):
    window = min(len(tasks), 5000)
    expected = Counter()
    for task in tasks:
        symbol = task["runtime"]
        if kernel_family(task["type"]) == "AI_CORE" and symbol not in (
            "N/A",
            "NA",
            "",
            None,
        ):
            expected[symbol] += 1
    previous_missing = None
    while True:
        second = root / f"msopprof-{window}"
        argv = op.build_command(
            op.find_tool(),
            runner,
            second / "raw",
            metrics="BasicInfo",
            warmup=ctx.get("warmup", 3),
            replay_mode="kernel",
            launch_count=window,
        )
        second = capture(second, argv, cwd, runner)
        data = op.inspect_collection(second / "raw")
        records = data["records"]
        require(
            len({r["pid"] for r in records}) <= 1,
            f"multiple profiled processes: {second}",
        )
        require(
            all(r["device_id"] == device for r in records),
            f"unexpected device: {second}",
        )
        log = (second / "run.log").read_text(errors="replace")
        rows = align(tasks, records, op.analysis_blocks(log))
        marker = f"Start profiling on device {device}, kernel: "
        started = [
            line.split(marker, 1)[1].strip()
            for line in log.splitlines()
            if marker in line
        ]
        observed = Counter(
            started or [r["msopprof"]["runtime"] for r in rows if r["msopprof"]]
        )
        missing = expected - observed
        if not missing or previous_missing == missing:
            break
        if sum(observed.values()) < window or window == 5000:
            break
        previous_missing = missing
        window = min(5000, 2 * window)
    return second, window, records, rows, log


def write_alignment_table(root, rows):
    table = [
        "|范围|类型（msprof / msopprof）|msprof / 运行时符号|参考 µs|msopprof|首样本 µs|依据|原件|",
        "|---|---|---|---:|---|---:|---|---|",
    ]
    for row in rows:
        m, o = row.get("msprof") or {}, row.get("msopprof") or {}
        refs = " · ".join(f"[L{r['line']}](<{r['source']}>)" for r in (m, o) if r)
        table.append(
            f"|{row['scope']}|{m.get('type', '')} / {o.get('type') or '—'}|"
            f"{m.get('op') or ''} / {m.get('runtime', '')}|"
            f"{m.get('reference_us', '')}|{o.get('name', '')}|{o.get('duration_us', '')}|{row['basis']}|{refs}|"
        )
    markdown = root / "性能分析报告.tmp"
    markdown.write_text("\n".join(table) + "\n")
    markdown.replace(root / "性能分析报告.md")


def run(ctx, root, backend, analysis):
    runner, cwd, device, frozen = freeze_identity(ctx, root)
    previous = root / "profile-report.json"
    published = json.loads(previous.read_text()) if previous.exists() else {}
    for item in published.get("evidence", []):
        check_receipt(item)
    prof = backend({"provider": "msprof"}).tools
    op = backend({"provider": "msopprof"}).tools
    first = root / "msprof"
    first = capture(
        first, prof.build_command(prof.find_tool(), runner, first / "raw"), cwd, runner
    )
    tasks = prof.launch_inventory(first / "raw", device)
    require(tasks, f"msprof found no kernel launches: {first}")
    second, window, records, rows, log = capture_details(
        op, tasks, ctx, root, device, runner, cwd
    )
    evidence = {
        first / "run.log",
        second / "run.log",
        first / "command.json",
        second / "command.json",
    }
    evidence.update(Path(t["source"]) for t in tasks)
    evidence.update((first / "raw").rglob("op_summary*.csv"))
    evidence.update(Path(r["source"]["path"]) for r in records)
    evidence = [receipt(p) for p in sorted(evidence)]
    if published:
        if (
            not analysis
            and published.get("reviewed")
            and published.get("evidence") == evidence
        ):
            return {"status": published["status"], "report": str(previous)}
    if analysis:
        rows = apply_review(rows, analysis)
    review = any(
        (not r["msprof"] or not r["msopprof"])
        and not (r["msprof"] and kernel_family(r["msprof"]["type"]) == "AI_CPU")
        and r["scope"] not in ("setup", "excluded")
        for r in rows
    )
    review = review or any(
        r["msopprof"] and not positive(r["msopprof"]["duration_us"]) for r in rows
    )
    cache_warnings = []
    for line in log.splitlines():
        message = line.lower()
        if "l2" in message and any(
            word in message for word in ("warn", "fail", "error")
        ):
            cache_warnings.append(line)
    review = review or bool(cache_warnings)
    report = dict(
        cache_warnings=cache_warnings,
        identity=receipt(frozen),
        status="needs_review" if review else "ready",
        case_id=ctx["case_id"],
        x=len(tasks),
        launch_count=window,
        kernel_alignment=rows,
        detail_log=str(second / "run.log"),
        performance_eligible=False,
        reviewed=bool(analysis),
        evidence=evidence,
    )
    write_alignment_table(root, rows)
    save(root / "profile-report.json", report)
    return {"status": report["status"], "report": str(root / "profile-report.json")}
