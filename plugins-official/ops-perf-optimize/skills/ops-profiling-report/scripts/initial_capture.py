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

import fcntl
import json
import os
import subprocess
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

import device_context
import device_lease
from report_common import (
    account,
    check_receipt,
    kernel_family,
    positive,
    receipt,
    require,
    timed,
)


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    tmp.replace(path)


def _recovery_hint(folder):
    recovery = folder if folder.name == "recovered" else folder / "recovered"
    return f"inspect {folder}/run.log, import {recovery}/ or capture in a new directory"


def _parse_status(folder, status, **details):
    # The acquisition command is frozen evidence. Parsing can be repeated.
    save(
        folder / "parse-status.json",
        dict(command=receipt(folder / "command.json"), status=status, **details),
    )


class _MissingOutput(ValueError):
    """A required export has no rows, even though the profiler exited normally."""


def _check_output(folder):
    if not any(
        p.is_file() and p.stat().st_size for p in (folder / "raw").rglob("*.csv")
    ):
        reason = "profiler exited 0 without CSV output"
        _parse_status(folder, "missing_output", reason=reason)
        raise ValueError(f"missing_output: {reason}. {_recovery_hint(folder)}")


@contextmanager
def _parse_stage(folder, pattern):
    try:
        with timed("parse_seconds"):
            yield
    except (OSError, ValueError, KeyError) as error:
        missing = isinstance(error, _MissingOutput) or not any(
            (folder / "raw").rglob(pattern)
        )
        status = "missing_output" if missing else "parse_failed"
        _parse_status(folder, status, reason=str(error))
        raise ValueError(f"{status}: {error}. {_recovery_hint(folder)}") from error
    _parse_status(folder, "parsed")


def _check_recovery(manual, argv, cwd, runner):
    recovered = manual.parent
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


def _launch(state, argv, cwd, device):
    folder = state.parent
    with device_lease.lease(device, folder.parent / "device.jsonl"):
        command = {"argv": argv, "cwd": str(cwd)}
        save(state, command)
        log = folder / "run.log"
        start = time.monotonic()
        account(capture_count=1)
        try:
            with log.open("x") as stream:
                command["returncode"] = subprocess.run(
                    argv, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT
                ).returncode
        except (OSError, ValueError) as error:
            command["launch_error"] = str(error)
            raise ValueError(
                f"launch failed: {error}. {_recovery_hint(folder)}"
            ) from error
        finally:
            elapsed = time.monotonic() - start
            account(capture_seconds=elapsed, tool_elapsed_seconds=elapsed)
            save(state, dict(command, capture_seconds=elapsed))
    code = command["returncode"]
    require(code == 0, f"{folder.name} failed ({code}); see {log} and {state}")


def capture(folder, argv, cwd, runner, device=None, *, expect_csv=True):
    recovered = folder / "recovered"
    manual = recovered / "command.json"
    if manual.is_file():
        _check_recovery(manual, argv, cwd, runner)
        if expect_csv:
            _check_output(recovered)
        account(reused_count=1)
        return recovered
    folder.mkdir(exist_ok=True)
    state = folder / "command.json"
    if state.exists():
        old = json.loads(state.read_text())
        require(old["argv"] == argv, f"command changed: {state}")
        if "launch_error" in old:
            raise ValueError(
                f"launch failed: {old['launch_error']}. {_recovery_hint(folder)}"
            )
        if old.get("returncode") == 0:
            if expect_csv:
                _check_output(folder)
            account(reused_count=1)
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
        account(retry_count=1)
        folder.rename(archived)
        folder.mkdir()
    _launch(state, argv, cwd, device)
    if expect_csv:
        _check_output(folder)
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
        # Some MIX AIV exports put the engine suffix in msopprof only.
        # Never strip arbitrary suffixes or associate repeated/competing symbols.
        suffix = f"{symbol}_mix_aiv"
        alias = (
            task["type"] == "KERNEL_MIX_AIV"
            and symbol not in (None, "", "N/A", "NA")
            and counts[symbol] == 1
            and not counts[suffix]
            and not candidates
            and len(by_symbol[suffix]) == 1
            and detail[by_symbol[suffix][0]]["type"] == "vector"
        )
        if alias:
            candidates = by_symbol[suffix]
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
                basis="unique KERNEL_MIX_AIV and _mix_aiv vector symbol"
                if alias
                else "runtime symbol and occurrence"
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


def initialize(context, root, backend, analysis=None, *, inventory_only=False):
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return run(context, root, backend, analysis, inventory_only=inventory_only)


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
    window = min(len(tasks), 5000) if tasks else 2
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
    # Only a purely AI CPU inventory can lack all AI Core BasicInfo rows.
    need_basic = not tasks or any(kernel_family(t["type"]) != "AI_CPU" for t in tasks)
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
        second = capture(second, argv, cwd, runner, device, expect_csv=need_basic)
        with _parse_stage(second, "OpBasicInfo*.csv"):
            raw = second / "raw"
            records = op.inspect_collection(raw)["records"] if raw.is_dir() else []
            if need_basic and not records:
                raise _MissingOutput("msopprof exported no BasicInfo rows")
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


def review_inventory(root, report, analysis):
    rows = report["kernel_alignment"]
    if analysis:
        reviewed = apply_review(rows, analysis)
        require(
            all(row.get("msprof") and row.get("msopprof") is None for row in reviewed),
            "expected one role per msprof launch",
        )
        # Retain execution order even if the review lists roles in a different order.
        roles = {(r["msprof"]["source"], r["msprof"]["line"]): r for r in reviewed}
        for item in rows:
            task = item["msprof"]
            role = roles[task["source"], task["line"]]
            item.update(scope=role["scope"], basis=role["basis"])
    count = sum(row["scope"] == "target" for row in rows)
    resolved = bool(count) and all(r["scope"] != "unassigned" for r in rows)
    layout = None
    if resolved:
        layout = (
            "single"
            if len(rows) == 1
            else ("one_of_many" if count == 1 else "multi_kernel")
        )
    report.update(
        status="ready",
        target_layout=layout,
        performance_eligible=False,
        reviewed=resolved,
        target_count=count,
        launch_count=len(rows),
        measurement=("kernel_timing" if count == 1 else "invocation_timing")
        if resolved
        else None,
        next_action={
            None: "identify target, setup and excluded launches",
            "single": "prepare single-kernel timing",
            "one_of_many": "select the exact target symbol and occurrence, excluding non-target tasks",
            "multi_kernel": "time the complete invocation with the recorded target sequence",
        }[layout],
    )
    path = root / "kernel-inventory.json"
    if analysis or not path.exists():
        save(path, report)
    return report


def _review_saved_inventory(ctx, root, backend, analysis):
    # Review the recorded invocation without probing the current machine.
    saved = json.loads((root / "kernel-inventory.json").read_text())
    check_receipt(saved["identity"])
    original = json.loads(Path(saved["identity"]["path"]).read_text())
    require(
        {
            k: v
            for k, v in original.items()
            if k not in ("device", "environment", "runner_files")
        }
        == ctx,
        "inventory context changed",
    )
    for item in saved["evidence"]:
        check_receipt(item)
    with timed("parse_seconds"):
        tasks = backend({"provider": "msprof"}).tools.launch_inventory(
            Path(saved["collection_root"]), original["device"]
        )
        require(
            tasks == [r["msprof"] for r in saved["kernel_alignment"]],
            "launch inventory changed",
        )
    account(reused_count=1)
    return review_inventory(root, saved, analysis)


def _capture_inventory(backend, root, runner, cwd, device, evidence):
    prof = backend({"provider": "msprof"}).tools
    first = root / "msprof"
    first = capture(
        first,
        prof.build_command(prof.find_tool(), runner, first / "raw"),
        cwd,
        runner,
        device,
    )
    with _parse_stage(first, "task_time*.csv"):
        tasks = prof.launch_inventory(first / "raw", device)
        if not tasks:
            raise _MissingOutput(f"msprof found no kernel launches: {first}")
    evidence.update([first / "run.log", first / "command.json"])
    evidence.update(Path(t["source"]) for t in tasks)
    evidence.update((first / "raw").rglob("op_summary*.csv"))
    return tasks, first


def _review_warnings(known, rows, log):
    review = known is None and any(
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
    return review, cache_warnings


def run(ctx, root, backend, analysis, *, inventory_only=False):
    if inventory_only and (root / "kernel-inventory.json").is_file():
        return _review_saved_inventory(ctx, root, backend, analysis)
    with timed("prepare_seconds"):
        runner, cwd, device, frozen = freeze_identity(ctx, root)
    previous = root / "profile-report.json"
    published = json.loads(previous.read_text()) if previous.exists() else {}
    for item in published.get("evidence", []):
        check_receipt(item)
    known = ctx.get("known_target")
    require(
        not (inventory_only and known is not None),
        "inventory discovery cannot assume a known target",
    )
    inventory = root / "kernel-inventory.json"
    inventory_reviewed = None
    if inventory.exists():
        saved = json.loads(inventory.read_text())
        for item in saved["evidence"]:
            check_receipt(item)
        inventory_reviewed = saved.get("reviewed")
    tasks, evidence = [], set()
    if known is None:
        tasks, first = _capture_inventory(backend, root, runner, cwd, device, evidence)
        if inventory_only:
            return review_inventory(
                root,
                dict(
                    case_id=ctx["case_id"],
                    identity=receipt(frozen),
                    collection_root=str(first / "raw"),
                    kernel_alignment=align(tasks, [], []),
                    evidence=[receipt(f) for f in sorted(evidence)],
                ),
                analysis,
            )
    else:
        require(
            ctx.get("measurement") == "kernel_timing"
            and isinstance(known, dict)
            and known.get("report_op_name")
            and known.get("basis"),
            "known_target requires a single kernel, exact report_op_name and basis",
        )
    op = backend({"provider": "msopprof"}).tools
    second, window, records, rows, log = capture_details(
        op, tasks, ctx, root, device, runner, cwd
    )
    if known is not None:
        require(
            len(records) == 1
            and records[0]["op_name"] == known["report_op_name"]
            and all(
                records[0][k] == known[k]
                for k in ("block_dim", "mix_block_dim")
                if k in known
            ),
            "known target mismatch; inspect the launch inventory in a new directory",
        )
        rows[0].update(scope="target", basis=known["basis"])
    evidence.update([second / "run.log", second / "command.json"])
    evidence.update(Path(r["source"]["path"]) for r in records)
    evidence = [receipt(p) for p in sorted(evidence)]
    # Keep any partial role assignments when re-reading the same evidence.
    if not analysis and published.get("evidence") == evidence:
        return _detail_receipt(published, previous, inventory_reviewed)
    if analysis:
        require(known is None, "use full discovery to change target attribution")
        rows = apply_review(rows, analysis)
    review, cache_warnings = _review_warnings(known, rows, log)
    report = dict(
        cache_warnings=cache_warnings,
        identity=receipt(frozen),
        status="needs_review" if review else "ready",
        case_id=ctx["case_id"],
        x=len(tasks) if known is None else len(records),
        launch_count=window,
        kernel_alignment=rows,
        detail_log=str(second / "run.log"),
        performance_eligible=False,
        reviewed=any(row["scope"] == "target" for row in rows)
        and all(row["scope"] != "unassigned" for row in rows),
        evidence=evidence,
    )
    write_alignment_table(root, rows)
    save(root / "profile-report.json", report)
    return _detail_receipt(report, previous, inventory_reviewed)


def _detail_receipt(report, path, inventory_reviewed):
    # Reviewing the l0 inventory does not review a later BasicInfo alignment.
    return {
        "status": report["status"],
        "report": str(path),
        "reviewed": report.get("reviewed", False),
        "inventory_reviewed": inventory_reviewed,
        "performance_eligible": False,
    }
