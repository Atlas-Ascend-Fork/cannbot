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

"""Compute bandwidth, 128B packet, arithmetic-intensity and VF-size diagnostics.

All outputs are diagnostic only. They do not replace camodel/trace measurements
and must not be used as an acceptance gate.
"""

import argparse
import json
import logging
import math
import sys
from pathlib import Path

LOGGER = logging.getLogger(__name__)
# 数据输出专用 logger：带宽/tiling 诊断表格走 stdout，诊断走 stderr（G.LOG.02）。
DATA_LOGGER = logging.getLogger(__name__ + ".data")
DATA_LOGGER.addHandler(logging.StreamHandler(sys.stdout))
DATA_LOGGER.handlers[0].setFormatter(logging.Formatter("%(message)s"))
DATA_LOGGER.propagate = False
DATA_LOGGER.setLevel(logging.INFO)


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error


def as_float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def div(numerator, denominator):
    if numerator is None or denominator in (None, 0):
        return None
    return numerator / denominator


def gbps(bytes_per_cycle, freq_mhz):
    if bytes_per_cycle is None or freq_mhz is None:
        return None
    return bytes_per_cycle * freq_mhz / 1000.0


def fmt(value, digits=3):
    if value is None:
        return "-"
    return f"{value:.{digits}f}"


def _pick(case, defaults, name):
    value = case.get(name)
    return value if value is not None else defaults.get(name)


def _bandwidth_values(case, defaults):
    """带宽相关的原始中间值。"""
    bytes_read = as_float(case.get("bytes_read"))
    bytes_write = as_float(case.get("bytes_write"))
    total_bytes = as_float(case.get("total_bytes"))
    if total_bytes is None and (bytes_read is not None or bytes_write is not None):
        total_bytes = (bytes_read or 0) + (bytes_write or 0)

    cycles = as_float(case.get("cycles"))
    task_total = as_float(case.get("task_total_cycles"))
    if task_total is None:
        task_total = cycles
    return {
        "bytes_read": bytes_read,
        "bytes_write": bytes_write,
        "total_bytes": total_bytes,
        "cycles": cycles,
        "task_total_cycles": task_total,
        "npu_freq_mhz": as_float(_pick(case, defaults, "npu_freq_mhz")),
        "ddr_bandwidth_gbps": as_float(_pick(case, defaults, "ddr_bandwidth_gbps")),
        "bus_latency_cycles": as_float(_pick(case, defaults, "bus_latency_cycles")),
        "tile_bytes": as_float(case.get("tile_bytes")),
    }


def _bandwidth_metrics(case, values):
    """由中间值派生带宽/包数/时延上界指标。"""
    total_bytes = values.get("total_bytes")
    cycles = values.get("cycles")
    task_total = values.get("task_total_cycles")
    freq = values.get("npu_freq_mhz")
    ddr = values.get("ddr_bandwidth_gbps")
    latency = values.get("bus_latency_cycles")
    tile_bytes = values.get("tile_bytes")

    byte_per_cycle = div(total_bytes, cycles)
    avg_byte_per_cycle = div(total_bytes, task_total)
    instant_gbps = gbps(byte_per_cycle, freq)
    avg_gbps = gbps(avg_byte_per_cycle, freq)
    ddr_util = None
    if instant_gbps is not None and ddr:
        ddr_util = instant_gbps / ddr * 100.0

    packets = None
    packets_per_request = None
    latency_bound_bpc = None
    latency_bound_gbps = None
    if total_bytes is not None:
        packets = math.ceil(total_bytes / 128)
    if tile_bytes is not None:
        packets_per_request = math.ceil(tile_bytes / 128)
    if packets_per_request is not None and latency:
        latency_bound_bpc = packets_per_request * 128 / latency
        latency_bound_gbps = gbps(latency_bound_bpc, freq)

    compute_ops = as_float(case.get("compute_ops"))
    return {
        "bytes_per_cycle": byte_per_cycle,
        "instant_gbps": instant_gbps,
        "average_gbps": avg_gbps,
        "ddr_util_pct": ddr_util,
        "packets_128b": packets,
        "packets_per_request": packets_per_request,
        "latency_bound_bytes_per_cycle": latency_bound_bpc,
        "latency_bound_gbps": latency_bound_gbps,
        "compute_ops": compute_ops,
        "arithmetic_intensity": div(total_bytes, compute_ops),
    }


def _burst_values(case):
    """burst 长度与 128B/32B 对齐。"""
    burst_len = as_float(case.get("burst_len_bytes"))
    return {
        "burst_len_bytes": burst_len,
        "burst_align_128b": None if burst_len is None else (burst_len % 128 == 0),
        "burst_align_32b": None if burst_len is None else (burst_len % 32 == 0),
    }


def _head_tail_values(case, task_total):
    """头尾周期与占比。"""
    head = as_float(case.get("head_cycles"))
    tail = as_float(case.get("tail_cycles"))
    head_tail_pct = None
    if task_total and (head is not None or tail is not None):
        head_tail_pct = ((head or 0) + (tail or 0)) / task_total * 100.0
    return {
        "head_cycles": head,
        "tail_cycles": tail,
        "head_tail_pct": head_tail_pct,
    }


def _vf_model_values(case, defaults, vf_map):
    """实测 IPC 与理论模型的输入值。"""
    measured = vf_map.get(str(case.get("case"))) or {}
    summary = measured.get("summary") if isinstance(measured, dict) else {}
    summary = summary or {}
    instr = as_float(case.get("instr_num"))
    instr_source = "input"
    if instr is None:
        instr = as_float(summary.get("ex_instr"))
        instr_source = "vf-ipc.ex_instr" if instr is not None else "unavailable"
    ipc_max = as_float(case.get("ipc_max"))
    if ipc_max is None:
        ipc_max = as_float(defaults.get("ipc_max"))
    vf_latency = as_float(case.get("vf_latency_cycles"))
    if vf_latency is None:
        vf_latency = as_float(defaults.get("vf_latency_cycles"))
    return {
        "instr_num": instr,
        "instr_source": instr_source,
        "ipc_measured": as_float(summary.get("ipc_vf")),
        "vf_cycles_measured": as_float(summary.get("vf_cycles")),
        "ipc_max": ipc_max,
        "vf_latency_cycles": vf_latency,
    }


def _ipc_model_metrics(values):
    """理论 IPC_vf 模型与偏差。"""
    instr = values.get("instr_num")
    ipc_max = values.get("ipc_max")
    vf_latency = values.get("vf_latency_cycles")
    ipc_model = None
    vf_cycles_model = None
    instr_ready = instr is not None and vf_latency is not None
    ipc_ready = ipc_max and ipc_max > 0
    if instr_ready and ipc_ready:
        vf_cycles_model = instr / ipc_max + vf_latency
        ipc_model = div(instr, vf_cycles_model)
    ipc_delta_pct = None
    if values.get("ipc_measured") is not None and ipc_model:
        ipc_delta_pct = (values.get("ipc_measured") - ipc_model) / ipc_model * 100.0
    return {
        "vf_cycles_model": vf_cycles_model,
        "ipc_model": ipc_model,
        "ipc_delta_pct": ipc_delta_pct,
    }


def _vf_size(instr):
    """VF 规模分档；无指令数返回 None。"""
    if instr is None:
        return None
    if instr < 100:
        return "small"
    if instr >= 140:
        return "good"
    return "medium"


def _scalar_bound(scalar_loop, mte2_loop, vector_loop):
    """scalar 每循环开销是否大于 MTE2/VECTOR。"""
    if scalar_loop is None:
        return None
    if mte2_loop is None and vector_loop is None:
        return None
    return scalar_loop > max(mte2_loop or 0, vector_loop or 0)


def _tiling_flags(case, values, model_values, burst):
    """VF 规模/双缓冲/scalar bound 判定与 flags、missing 列表。"""
    scalar_loop = as_float(case.get("scalar_cycle_per_loop"))
    mte2_loop = as_float(case.get("mte2_cycle_per_loop"))
    vector_loop = as_float(case.get("vector_cycle_per_loop"))
    scalar_bound = _scalar_bound(scalar_loop, mte2_loop, vector_loop)
    vf_size = _vf_size(model_values.get("instr_num"))

    ub_bytes = as_float(case.get("ub_bytes"))
    tile_bytes = values.get("tile_bytes")
    ub_fit = None
    if tile_bytes is not None and ub_bytes:
        ub_fit = tile_bytes * 2 <= ub_bytes

    flags = []
    if scalar_bound:
        flags.append("scalar_bound")
    if vf_size == "small":
        flags.append("vf_small")
    if burst.get("burst_align_128b") is False:
        flags.append("burst_not_128B")
    if ub_fit is False:
        flags.append("ub_double_buffer_pressure")

    missing = []
    for name, value in [
        ("bytes_read", values.get("bytes_read")),
        ("bytes_write", values.get("bytes_write")),
        ("cycles", values.get("cycles")),
        ("npu_freq_mhz", values.get("npu_freq_mhz")),
        ("instr_num", model_values.get("instr_num")),
        ("tile_bytes", tile_bytes),
    ]:
        if value is None:
            missing.append(name)
    return {
        "scalar_cycle_per_loop": scalar_loop,
        "mte2_cycle_per_loop": mte2_loop,
        "vector_cycle_per_loop": vector_loop,
        "scalar_bound": scalar_bound,
        "vf_size": vf_size,
        "ub_bytes": ub_bytes,
        "ub_double_buffer_fit": ub_fit,
        "flags": flags,
        "missing_fields": missing,
    }


def _case_row(case, values, bw, burst, head_tail):
    """结果行前半：case/带宽/搬运指标。"""
    return {
        "case": str(case.get("case")),
        "shape": case.get("shape"),
        "bytes_read": values.get("bytes_read"),
        "bytes_write": values.get("bytes_write"),
        "total_bytes": values.get("total_bytes"),
        "packets_128b": bw.get("packets_128b"),
        "tile_bytes": values.get("tile_bytes"),
        "packets_per_request": bw.get("packets_per_request"),
        "cycles": values.get("cycles"),
        "task_total_cycles": values.get("task_total_cycles"),
        "npu_freq_mhz": values.get("npu_freq_mhz"),
        "bytes_per_cycle": bw.get("bytes_per_cycle"),
        "instant_gbps": bw.get("instant_gbps"),
        "average_gbps": bw.get("average_gbps"),
        "ddr_bandwidth_gbps": values.get("ddr_bandwidth_gbps"),
        "ddr_util_pct": bw.get("ddr_util_pct"),
        "bus_latency_cycles": values.get("bus_latency_cycles"),
        "latency_bound_bytes_per_cycle": bw.get("latency_bound_bytes_per_cycle"),
        "latency_bound_gbps": bw.get("latency_bound_gbps"),
        "compute_ops": bw.get("compute_ops"),
        "arithmetic_intensity": bw.get("arithmetic_intensity"),
        **burst,
        **head_tail,
    }


def _case_row_model(case, model_values, model, tiling):
    """结果行后半：VF/IPC 模型与 tiling 指标。"""
    return {
        "instr_num": model_values.get("instr_num"),
        "instr_source": model_values.get("instr_source"),
        "ipc_measured": model_values.get("ipc_measured"),
        "ipc_max": model_values.get("ipc_max"),
        "vf_latency_cycles": model_values.get("vf_latency_cycles"),
        "vf_cycles_model": model.get("vf_cycles_model"),
        "ipc_model": model.get("ipc_model"),
        "ipc_delta_pct": model.get("ipc_delta_pct"),
        "vf_cycles_measured": model_values.get("vf_cycles_measured"),
        "scalar_cycle_per_loop": tiling.get("scalar_cycle_per_loop"),
        "mte2_cycle_per_loop": tiling.get("mte2_cycle_per_loop"),
        "vector_cycle_per_loop": tiling.get("vector_cycle_per_loop"),
        "scalar_bound": tiling.get("scalar_bound"),
        "vf_size": tiling.get("vf_size"),
        "ub_bytes": tiling.get("ub_bytes"),
        "ub_double_buffer_fit": tiling.get("ub_double_buffer_fit"),
        "trace_status": case.get("trace_status"),
        "trace_scope": case.get("trace_scope"),
        "flags": tiling.get("flags"),
        "missing_fields": tiling.get("missing_fields"),
    }


def case_metrics(case, defaults, vf_map):
    values = _bandwidth_values(case, defaults)
    bw = _bandwidth_metrics(case, values)
    burst = _burst_values(case)
    head_tail = _head_tail_values(case, values.get("task_total_cycles"))
    model_values = _vf_model_values(case, defaults, vf_map)
    model = _ipc_model_metrics(model_values)
    tiling = _tiling_flags(case, values, model_values, burst)
    return {
        **_case_row(case, values, bw, burst, head_tail),
        **_case_row_model(case, model_values, model, tiling),
    }


def _yn_flag(value):
    """三态布尔渲染：True→Y，False→N，None→-。"""
    return "Y" if value else ("N" if value is False else "-")


def _fmt_bandwidth_row(item):
    a128 = item.get("burst_align_128b")
    a32 = item.get("burst_align_32b")
    align = "-" if a128 is None else f"{'Y' if a128 else 'N'}/{'Y' if a32 else 'N'}"
    return (
        "| {case} | {shape} | {br} | {bw} | {total} | {pkt} | {tile} | {ppr} | {cycles} | {freq} "
        "| {bpc} | {ig} | {ag} | {ddr} | {ai} | {burst} | {align} | {trace} |".format(
            case=item.get("case"),
            shape=item.get("shape") or "-",
            br=fmt(item.get("bytes_read"), 0),
            bw=fmt(item.get("bytes_write"), 0),
            total=fmt(item.get("total_bytes"), 0),
            pkt=fmt(item.get("packets_128b"), 0),
            tile=fmt(item.get("tile_bytes"), 0),
            ppr=fmt(item.get("packets_per_request"), 0),
            cycles=fmt(item.get("cycles"), 0),
            freq=fmt(item.get("npu_freq_mhz"), 1),
            bpc=fmt(item.get("bytes_per_cycle"), 3),
            ig=fmt(item.get("instant_gbps"), 3),
            ag=fmt(item.get("average_gbps"), 3),
            ddr=fmt(item.get("ddr_util_pct"), 1),
            ai=fmt(item.get("arithmetic_intensity"), 3),
            burst=fmt(item.get("burst_len_bytes"), 0),
            align=align,
            trace=item.get("trace_status") or "-",
        )
    )


def _fmt_tiling_row(item):
    return (
        "| {case} | {tile} | {instr} | {src} | {measured} | {imax} | {vlat} | {imodel} | {delta} "
        "| {scalar} | {mte2} | {vec} | {sbound} | {vfsize} | {ht} | {ub} | {flags} |".format(
            case=item.get("case"),
            tile=fmt(item.get("tile_bytes"), 0),
            instr=fmt(item.get("instr_num"), 0),
            src=item.get("instr_source"),
            measured=fmt(item.get("ipc_measured"), 3),
            imax=fmt(item.get("ipc_max"), 3),
            vlat=fmt(item.get("vf_latency_cycles"), 1),
            imodel=fmt(item.get("ipc_model"), 3),
            delta=fmt(item.get("ipc_delta_pct"), 1),
            scalar=fmt(item.get("scalar_cycle_per_loop"), 0),
            mte2=fmt(item.get("mte2_cycle_per_loop"), 0),
            vec=fmt(item.get("vector_cycle_per_loop"), 0),
            sbound=_yn_flag(item.get("scalar_bound")),
            vfsize=item.get("vf_size") or "-",
            ht=fmt(item.get("head_tail_pct"), 1),
            ub=_yn_flag(item.get("ub_double_buffer_fit")),
            flags=",".join(item.get("flags") or []) or "-",
        )
    )


_BW_NOTES = [
    "",
    "## 口径与限制",
    "",
    "- 带宽、包数、AI 均来自输入 case 数据；缺字段输出 `-`，不得猜测。",
    "- `IPC_vf` 仅 RegBase/VF-style 适用；MemBase/无 VF 记 `ipc_unavailable`。",
    "- 资料中的平台参数（频率、DDR 带宽、总线/ VF 延迟、scalar 开销、IPC 上限）必须按目标 SoC 校准。",
    "- 本表仅用于瓶颈解释、方案预测和证伪条件，不参与 PASS/FAIL。",
    "",
]


def render_md(doc, cases):
    lines = [
        "# 带宽与 Tiling / VF 规模诊断",
        "",
        "> 仅作诊断，不作为 PASS/FAIL 门禁；理论值不得替代 camodel/trace 实测。",
        "",
        "## 配置",
        "",
    ]
    for key in (
        "soc",
        "npu_freq_mhz",
        "ddr_bandwidth_gbps",
        "bus_latency_cycles",
        "vf_latency_cycles",
        "ipc_max",
    ):
        if doc.get(key) is not None:
            lines.append(f"- {key}: `{doc.get(key)}`")
    lines += [
        "",
        "## 1. 数据搬运与有效带宽",
        "",
        "| case | shape | 读 bytes | 写 bytes | 总 bytes | 128B 包数 | tile bytes | 包/请求 | cycles "
        "| NPU MHz | B/cycle | 瞬时 GB/s | 平均 GB/s | DDR% | AI | burst_len | 128B/32B 对齐 | trace |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for item in cases:
        lines.append(_fmt_bandwidth_row(item))
    lines += [
        "",
        "## 2. Tiling / VF 规模",
        "",
        "| case | tile bytes | VF 指令数 | 来源 | 实测 IPC_vf | IPC_max | vf_latency | 理论 IPC_vf "
        "| 偏差% | 每循环 SCALAR | 每循环 MTE2 | 每循环 VECTOR | scalar bound | VF 规模 | 头尾占比% "
        "| UB 双缓冲 | flags |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---|---|",
    ]
    for item in cases:
        lines.append(_fmt_tiling_row(item))
    lines += _BW_NOTES
    return "\n".join(lines)


def _load_inputs(args, doc):
    """解析输入 doc，返回 (defaults, cases)；输入非法时抛 ValueError。"""
    raw_cases = doc.get("cases") if isinstance(doc, dict) else doc
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("cases must be a nonempty list")
    defaults = doc if isinstance(doc, dict) else {}
    vf_map = {}
    if args.vf_ipc:
        vf_doc = load_json(args.vf_ipc)
        for item in vf_doc.get("cases", []):
            if isinstance(item, dict) and item.get("case") is not None:
                vf_map[str(item.get("case"))] = item
    cases = []
    for case in raw_cases:
        if isinstance(case, dict):
            cases.append(case_metrics(case, defaults, vf_map))
    if not cases:
        raise ValueError("no valid cases")
    return defaults, cases


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases", required=True, help="JSON with platform defaults and cases"
    )
    parser.add_argument("--vf-ipc", help="optional compute_vf_ipc.py JSON output")
    parser.add_argument("--out-md", required=True)
    parser.add_argument("--out-json", required=True)
    args = parser.parse_args()

    try:
        doc = load_json(args.cases)
        defaults, cases = _load_inputs(args, doc)
        result = {
            "soc": defaults.get("soc"),
            "npu_freq_mhz": defaults.get("npu_freq_mhz"),
            "ddr_bandwidth_gbps": defaults.get("ddr_bandwidth_gbps"),
            "bus_latency_cycles": defaults.get("bus_latency_cycles"),
            "vf_latency_cycles": defaults.get("vf_latency_cycles"),
            "ipc_max": defaults.get("ipc_max"),
            "cases": cases,
        }
        Path(args.out_md).write_text(render_md(defaults, cases), encoding="utf-8")
        Path(args.out_json).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        DATA_LOGGER.info("wrote %s and %s", args.out_md, args.out_json)
        return 0
    except (OSError, ValueError) as error:
        LOGGER.error("error: %s", error)
        return 2


if __name__ == "__main__":
    sys.exit(main())
