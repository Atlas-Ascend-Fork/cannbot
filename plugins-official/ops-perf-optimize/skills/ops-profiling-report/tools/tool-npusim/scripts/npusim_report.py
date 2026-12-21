# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline NPUSim publication and verification. No application or CLI is launched here."""

from pathlib import Path
import re
import sqlite3

from pipeline_metrics import analyze, trace_parts
from render_pipeline_trace import core_ids
from replay_evidence import phase_summary
from report_common import (
    check_receipt,
    check_report_output as protect_capture,
    read_json_with_receipt,
    receipt,
    require,
)
from select_simulator_db import inspect_db

PROTOCOL = {"profiler": "npusim", "purpose": "simulation_diagnostics"}


def read_capture(path):
    if not path:
        return {}, None
    path = Path(path).resolve(strict=True)
    if (path / "record-receipt.json").is_file():
        path = path / "record-receipt.json"
    if path.is_file():
        data, _ = read_json_with_receipt(path)
        require(
            data.get("kind") == "npusim_record"
            and data.get("provider") == "npusim"
            and data.get("source") == "Simulation",
            "expected an NPUSim record receipt",
        )
        for item in data["evidence"]:
            check_receipt(item)
        return data, Path(data["collection_root"]).resolve(strict=True)
    return {}, path / "record" if (path / "record").is_dir() else path


def check_report_output(value, out):
    root = Path(value["collection_root"])
    # Protect the entire archive (including npusim.log), not just record/*.db.
    archive = (
        root.parent
        if root.name == "record" and root.parent.name.startswith("npusim_")
        else root
    )
    for root in (
        archive,
        value.get("report_root"),
        Path(value["report_receipt"]["path"]).parent,
    ):
        if root:
            protect_capture({"collection_root": str(root)}, Path(out).resolve())


def validate_report(value):
    try:
        checked = build_report(Path(value["report_receipt"]["path"]))
    except (sqlite3.Error, TypeError, KeyError, AttributeError) as error:
        raise ValueError(f"invalid NPUSim evidence: {error}") from error
    require(value == checked, "NPUSim diagnostics differ from raw evidence")


def _validation(run, capture, root, refs):
    marker = capture.get("golden_marker")
    status = "unknown"
    if marker:
        log = root.parent / "npusim.log"
        with log.open(errors="replace") as stream:
            status = (
                "PASS" if any(line.strip() == marker for line in stream) else "FAIL"
            )
        refs.append(receipt(log))
    if run.get("golden"):
        ref = check_receipt(run["golden"])
        data, actual = read_json_with_receipt(ref["path"])
        require(
            actual == ref and data["case_id"] == run["case_id"], "golden case mismatch"
        )
        require(
            data["status"] in ("PASS", "FAIL", "unknown") and data.get("evidence"),
            "missing golden evidence",
        )
        require(
            status == "unknown" or status == data["status"], "conflicting output checks"
        )
        refs.extend([ref, *[check_receipt(r) for r in data["evidence"]]])
        status = data["status"]
    return status


def _phases(run, capture, root, refs):
    phases = {"output_validation": {"status": _validation(run, capture, root, refs)}}
    if root:
        log = root.parent / "npusim.log"
        if log.is_file():
            with log.open(errors="replace") as stream:
                modes = {
                    m[1].lower()
                    for line in stream
                    if (m := re.search(r"\bsim_type=(CA|PV)\b", line))
                }
            require(
                not modes or modes == {run["model"]},
                "requested model differs from sim_type in npusim.log",
            )
            refs.append(receipt(log))
        helper = root / "cannsim_helper.log"
        if helper.is_file():
            refs.append(receipt(helper))
            with helper.open(errors="replace") as stream:
                flushes = [
                    dict(re.findall(r"(\w+)=(\w+)", line))
                    for line in stream
                    if "instruction handler flush:" in line
                ]
            phases["db_persistence"] = {"status": "unknown", "helper_flushes": flushes}
        marker = root / ".soc-version"
        if marker.is_file():
            value, ref = read_json_with_receipt(marker)
            require(
                value["soc_version"] == run["sim_soc"],
                "record model differs from requested SoC",
            )
            refs.append(ref)
    if capture:
        code = capture["returncode"]
        phases["preparation"] = {"status": "PASS"}
        phases["record"] = {
            "status": "PASS" if code == 0 else "FAIL",
            "returncode": code,
        }
        log = Path(capture["log"]["path"]).read_text(errors="replace")
        failed = re.search(r"USER_APP failed .*?\(exit=(-?\d+)\)", log)
        if failed:
            phases["user_exit"] = {"status": "FAIL", "returncode": int(failed[1])}
        elif "USER_APP executed successfully" in log:
            phases["user_exit"] = {"status": "PASS", "returncode": 0}
    if "returncode" in run:
        phases["report"] = {"status": "PASS", "returncode": run["returncode"]}
    return phases


def _launch_directories(root):
    if (root / "results").is_dir():
        root = root / "results"
    pattern = r"(?:kernel_)?(\d{4,})_(.+)_reports"
    paths = (
        [root] if re.fullmatch(pattern, root.name) else sorted(root.glob("*_reports"))
    )
    for path in paths:
        match = re.fullmatch(pattern, path.name)
        if match and path.is_dir():
            require(not path.is_symlink(), "unexpected launch symlink")
            yield path, int(match[1]), match[2]


def _targets(run, root, directories, refs):
    if root is None:
        require(
            not run["selected"] and len(directories) == 1,
            "supply a single NPUSim launch report directory",
        )
        directory, launch_id, name = directories[0]
        yield None, {"name": name, "launch_id": launch_id}, directory
        return
    selected = run["selected"]
    require(
        selected and len(set(selected)) == len(selected),
        "choose unique target DB basenames",
    )
    seen = set()
    for filename in selected:
        require(
            Path(filename).name == filename and filename.endswith(".db"),
            "invalid target DB basename",
        )
        path = root / filename
        row = inspect_db(path)
        refs.append(receipt(path))
        meta = dict(row["kernel_info"] or [])
        require(
            meta.get("name") and str(meta.get("launch_id")).isdigit(),
            f"missing launch identity: {filename}",
        )
        launch = int(meta["launch_id"])
        require(
            launch not in seen and str(meta.get("chip_id", 0)) == "0",
            "duplicate or multi-chip launch",
        )
        seen.add(launch)
        name = re.sub(r"[^\w.\-+=:@]+", "_", meta["name"].strip())
        matches = [
            d
            for d, i, label in directories
            if launch == i and label in (name[:240], name[:200])
        ]
        require(len(matches) <= 1, f"ambiguous report for launch {launch}")
        meta["executed_rows"] = row["executed_instructions"]
        yield path, meta, matches[0] if matches else None


def _traces(directory, cores):
    selected = core_ids(cores)
    paths = {}
    for path in sorted(directory.glob("core_*/trace_core*.json*")):
        match = re.fullmatch(r"trace_core(\d+)(?:_\d+)?\.json(?:\.gz)?", path.name)
        if not match:
            continue
        core = int(match[1])
        require(
            path.parent.name == f"core_{core}"
            and not path.parent.is_symlink()
            and not path.is_symlink(),
            "unexpected NPUSim trace path",
        )
        if selected is None or core in selected:
            paths.setdefault(core, path)
    return {core: trace_parts(path) for core, path in paths.items()}


def _launch(path, meta, directory, cores, refs, notes):
    label = f"{meta['launch_id']} · {meta['name']}"
    item = {
        "kernel_info": meta,
        "db": str(path) if path else None,
        "report": str(directory) if directory else None,
        "traces": [],
    }
    traces = {}
    if directory:
        traces = _traces(directory, cores)
        summary = directory / "summary.json"
        if summary.is_file():
            require(not summary.is_symlink(), "unexpected summary link")
            data, summary_ref = read_json_with_receipt(summary)
            require(
                isinstance(data, dict)
                and isinstance(data.get("kernel_info"), dict)
                and data["kernel_info"].get("kernel_total_clocks"),
                "expected NPUSim kernel summary",
            )
            item["summary"] = data
            for key, attr in (
                ("kernel_total_clocks", "exec_time_ticks"),
                ("kernel_instructions_executed", "instrs_exec_num"),
            ):
                if meta.get(attr) is not None and key in data["kernel_info"]:
                    require(
                        int(meta[attr]) == int(data["kernel_info"][key]),
                        "summary differs from selected DB",
                    )
    if not traces:
        notes.append(f"{label} 没有请求核的指令流水。")
    if "summary" not in item:
        notes.append(f"{label} 缺少 summary.json。")
    metrics = []
    if path:
        try:
            metrics.append(analyze(path, kind="npusim"))
        except ValueError as error:
            notes.append(f"{label} 的 DB 不足以分析流水，{error}。")
    from_db = bool(metrics)
    for core, parts in traces.items():
        try:
            trace = analyze(parts[0], kind="npusim")
            require(
                trace["status"] == "available" and trace["cores"] == [core],
                "missing core activity",
            )
        except (ValueError, OSError, EOFError) as error:
            notes.append(f"{label} 的核 {core} trace 不可用，{error}。")
            refs.extend(receipt(p) for p in parts)
            continue
        refs.extend(trace["evidence"])
        item["traces"].append({"core": core, "parts": trace["evidence"]})
        if not from_db:
            metrics.append(trace)
    if "summary" in item:
        refs.append(summary_ref)
    item["pipeline_metrics"] = metrics
    for row in metrics:
        notes.extend(row["limitations"])
        refs.extend(row["evidence"])
    item["observed_cores"] = sorted({c for row in metrics for c in row["cores"]})
    item["reported_cores"] = sorted(t["core"] for t in item["traces"])
    missing = set()
    if from_db:
        require(
            set(traces) <= set(item["observed_cores"]),
            "reported trace core outside DB coverage",
        )
        requested = core_ids(cores)
        missing = set(item["observed_cores"]) - set(traces)
        if requested is not None:
            missing &= requested
        if missing:
            notes.append(
                f"{label} 已录到核 {sorted(missing)} 的指令，但未生成所请求的流水。"
            )
    item["status"] = (
        "available"
        if (
            metrics
            and traces
            and len(item["traces"]) == len(traces)
            and "summary" in item
            and all(row["status"] == "available" for row in metrics)
            and not missing
            and (not path or meta["executed_rows"])
        )
        else "incomplete"
    )
    return item


def build_report(receipt_path):
    """Recompute every published observation from the capture and upstream artifacts."""
    run, bound = read_json_with_receipt(receipt_path)
    require(
        run["kind"] == "npusim_report"
        and run["provider"] == "npusim"
        and run["source"] == "Simulation"
        and (
            run["status"] == "ok"
            or (run["status"] == "failed" and run.get("returncode"))
        ),
        "invalid NPUSim report receipt",
    )
    refs = [bound, *[check_receipt(r) for r in run["evidence"]]]
    root = Path(run["collection_root"]) if run.get("collection_root") else None
    capture = {}
    if run.get("capture"):
        ref = check_receipt(run["capture"])
        capture, original = read_capture(Path(ref["path"]))
        require(
            original == root
            and all(
                capture[k] == run[k]
                for k in ("case_id", "target_soc", "sim_soc", "model")
            ),
            "record identity mismatch",
        )
        refs.extend([ref, *capture["evidence"]])
    phases = _phases(run, capture, root, refs)
    output_status = phases["output_validation"]["status"]
    notes = ["仿真结果只用于诊断，不参与板上计时、加速比或正式验收。"]
    observations = [
        f"{run['target_soc']} 使用 {run['sim_soc']} 模型，{run['model'].upper()} 仿真，输出校验 {output_status}。"
    ]
    launches = []
    if run["model"] == "pv":
        notes.append("PV 只验证功能，无精确时序。")
        valid = bool(capture) and output_status == "PASS"
    else:
        require(run["model"] == "ca", "unknown NPUSim model")
        report_root = Path(run["report_root"])
        directories = list(_launch_directories(report_root))
        for path, meta, directory in _targets(run, root, directories, refs):
            item = _launch(path, meta, directory, run["cores"], refs, notes)
            launches.append(item)
            observations.append(
                f"Launch {meta['launch_id']} 的 {meta['name']}，"
                f"流水分析覆盖核 {item['observed_cores']}，逐核图覆盖 {item['reported_cores']}。"
            )
        for name in (
            "sync_instruction_detection_report.txt",
            "data_race_detection_report.txt",
        ):
            if (report_root / name).is_file():
                refs.append(receipt(report_root / name))
        valid = bool(launches) and all(
            item["status"] == "available" for item in launches
        )
        if root:
            nonempty = all(item["kernel_info"]["executed_rows"] for item in launches)
            persistence = phases.setdefault("db_persistence", {})
            failed = any(
                row.get("write_failed", "0") != "0" or row.get("status", "ok") != "ok"
                for row in persistence.get("helper_flushes", [])
            )
            persistence["status"] = "PASS" if nonempty and not failed else "FAIL"
            if failed:
                notes.append("采集库报告写入失败，请核对 cannsim_helper.log。")
            phases["target_execution"] = {"status": "PASS" if nonempty else "unknown"}
        if not valid:
            phases["report"] = {**phases.get("report", {}), "status": "FAIL"}
    if not capture:
        notes.append("离线导入未提供录制收据，程序退出及采集选项按未知处理。")
    if output_status == "unknown":
        notes.append("缺少原用例的输出校验证据。")
    summary = phase_summary(phases)
    if summary["status"] == "FAIL" or capture.get("status", "ok") != "ok":
        valid = False
    return {
        "schema_version": 1,
        "provider": "npusim",
        "source": "Simulation",
        "diagnostic_only": True,
        "performance_eligible": False,
        "measurements": [],
        "case_id": run["case_id"],
        "status": "diagnostic_valid" if valid else "incomplete",
        "collection_root": run.get("collection_root") or run["report_root"],
        "report_root": run.get("report_root"),
        "report_receipt": bound,
        "identity": {
            "target_soc": run["target_soc"],
            "sim_soc": run["sim_soc"],
            **(
                {"runner_identity": capture["identity"]}
                if "identity" in capture
                else {}
            ),
            "runner": capture.get("runner"),
            "basis": run.get("basis"),
        },
        "protocol": dict(PROTOCOL),
        "conditions": {
            "model": run["model"],
            "output_status": output_status,
            "recorded_cores": capture.get("cores", "unknown"),
            "reported_cores": run["cores"],
            "record_features": capture.get("features"),
            "report_features": run["features"],
        },
        "diagnostics": {"launches": launches, "replay": summary},
        "tool_elapsed_seconds": {
            s: data["tool_elapsed_seconds"]
            for s, data in (("record", capture), ("report", run))
            if "tool_elapsed_seconds" in data
        },
        "evidence": list({ref["path"]: ref for ref in refs}.values()),
        "observations": observations,
        "limitations": list(dict.fromkeys(notes)),
    }


def markdown(data):
    """Link the observed launch, its trace shards and its recorded intervals."""
    yield "# NPUSim 仿真诊断"
    yield ""
    yield f"用例 `{data['case_id']}`，状态 {data['status']}。"
    yield ""
    for text in data["observations"] + data["limitations"]:
        yield f"- {text}"
    for launch in data["diagnostics"]["launches"]:
        meta = launch["kernel_info"]
        yield ""
        yield f"## Launch {meta['launch_id']} · `{meta['name']}`"
        yield ""
        if launch["db"]:
            yield f"- [原始数据库](<{launch['db']}>)"
        if "summary" in launch:
            ticks = launch["summary"]["kernel_info"]["kernel_total_clocks"]
            yield f"- [仿真汇总](<{launch['report']}/summary.json>)记录了 {ticks} 个模型周期。"
        for trace in launch["traces"]:
            links = [f"[{Path(r['path']).name}](<{r['path']}>)" for r in trace["parts"]]
            yield f"- 核 {trace['core']} · " + "、".join(links)
        for metrics in launch["pipeline_metrics"]:
            yield ""
            yield f"下表按流水统计活动区间并集，时间单位为 {metrics['time_unit']}。"
            yield ""
            yield "| 核 | 子核 | 流水 | 活动时间 | 内部空档 |"
            yield "|---:|---|---|---:|---:|"
            for lane in metrics["pipelines"]:
                gap = lane["internal_gap_time"]
                yield (
                    f"| {lane['core']} | {lane['subcore']} | {lane['pipeline']} "
                    f"| {lane['busy_time']:.7g} | {'—' if gap is None else format(gap, '.7g')} |"
                )
