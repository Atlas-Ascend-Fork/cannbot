# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Markdown renderers for PMU analysis and before/after comparison results."""

import json

_DOMAIN_TABLE_HEADER = (
    "| 域 | 均值耗时(us) | 最大耗时(us) | 核间不均(max/mean) | 最高 Pipe | "
    "全部 Pipe 占比之和 | 各 Pipe 详情 |",
    "| --- | ---: | ---: | ---: | --- | ---: | --- |",
)

_HIERARCHY_SECTION_HEADER = (
    "",
    "## 多级存储通路搬运量汇总（全核累计）",
    "",
    "| 存储通路 | 实测搬运量 (MiB) | 聚合有效带宽 (GiB/s) | 说明 |",
    "| --- | ---: | ---: | --- |",
)

# (report label, memory-hierarchy key, description)
_MEMORY_PATH_ROWS = (
    ("GM 总流量 (Read+Write)", "gm_total_bytes", "片外主存/L2 总搬运"),
    ("  └ GM → L1 (AIC MTE2)", "gm_to_l1_bytes", "Cube 侧输入搬入 L1"),
    ("  └ GM → UB (AIV MTE2)", "gm_to_ub_bytes", "Vector 侧输入搬入 UB"),
    ("  └ UB → GM (AIV MTE3)", "ub_to_gm_bytes", "Vector 侧写回 GM"),
    ("  └ L0C → GM (FixPipe)", "l0c_to_gm_bytes", "Cube 结果直写 GM"),
    ("L1 读出总流量 (L1 Read)", "l1_read_bytes", "应约等于 L1→L0A + L1→L0B"),
    ("L1 写入总流量 (L1 Write)", "l1_write_bytes", "写入 L1 缓冲"),
    ("L1 → L0A (MTE1)", "l1_to_l0a_bytes", "左矩阵搬入 L0A"),
    ("L1 → L0B (MTE1)", "l1_to_l0b_bytes", "右矩阵搬入 L0B"),
    ("L1 → L0 合计 (MTE1)", "l1_to_l0_total_bytes", "MTE1 搬运总量"),
    ("L0A → Cube", "l0a_to_cube_bytes", "Cube 读 L0A"),
    ("L0B → Cube", "l0b_to_cube_bytes", "Cube 读 L0B"),
    ("Cube → L0C (写累加器)", "cube_to_l0c_bytes", "Cube 写 L0C"),
    ("L0C → Cube (读累加器)", "l0c_to_cube_bytes", "Cube 读回 L0C 累加"),
    (
        "FixPipe 总写出 (L0C→UB/L1/GM)",
        "fixpipe_total_bytes",
        "由 active_bw × fixpipe_time 精确还原",
    ),
    (
        "  └ 推算 L0C → UB (C→V 交接)",
        "l0c_to_ub_inferred_bytes",
        "FixPipe 总量减去 L0C→GM/L1",
    ),
    ("UB → Vector (读)", "ub_to_vector_bytes", "Vector 指令读 UB"),
    ("Vector → UB (写)", "vector_to_ub_bytes", "Vector 指令写 UB"),
)


def _markdown_header(result, ident, diagnosis) -> list:
    return [
        "# PMU & Top-Down 瓶颈分析报告",
        "",
        (
            f"- 状态: `{result['status']}` | 来源: `{ident.get('source_format')}` "
            f"| 主瓶颈: `{diagnosis['primary_bottleneck']}`"
        ),
        (
            f"- 算子: `{ident.get('op_name')}` | 类型: `{ident.get('op_type')}` "
            f"| Task Duration: `{ident.get('task_duration_us')}` us "
            f"| BlockDim: `{ident.get('block_dim')}` "
            f"(Mix: `{ident.get('mix_block_dim')}`)"
        ),
        (
            f"- 升级建议: `PipeTimeline={diagnosis['upgrade_to_pipeline_trace']}`, "
            f"`npu-objdump --sass={diagnosis['inspect_sass_disassembly']}`"
        ),
        "",
        "## 各计算域流水占比汇总",
        "",
        _DOMAIN_TABLE_HEADER[0],
        _DOMAIN_TABLE_HEADER[1],
    ]


def _markdown_domain_row(dname, summary) -> str:
    detail = ", ".join(
        f"{key}:{value * 100:.1f}%"
        for key, value in summary["pipe_ratios_mean"].items()
    )
    if summary["pipe_ratio_sum_mean"] is not None:
        pipe_sum = f"{summary['pipe_ratio_sum_mean'] * 100:.1f}%"
    else:
        pipe_sum = "NA"
    if summary["imbalance_max_over_mean"] is not None:
        imbalance = f"{summary['imbalance_max_over_mean']:.3f}"
    else:
        imbalance = "NA"
    if summary["top_pipe"]:
        top = f"{summary['top_pipe']} ({(summary['top_pipe_ratio'] or 0) * 100:.1f}%)"
    else:
        top = "NA"
    return (
        f"| {dname.upper()} | {summary['time_us_mean']:.2f} "
        f"| {summary['time_us_max']:.2f} | {imbalance} | {top} | {pipe_sum} "
        f"| {detail} |"
    )


def _markdown_domain_rows(domains) -> list:
    return [_markdown_domain_row(dname, ds) for dname, ds in domains.items()]


def _markdown_path_row(label, value, desc, task_us) -> str:
    mib = value / (1024.0 * 1024.0)
    if task_us and task_us > 0:
        bw = (value / (1024.0**3)) / (task_us * 1e-6)
    else:
        bw = 0.0
    return f"| {label} | {mib:.2f} | {bw:.1f} | {desc} |"


def _markdown_hierarchy_section(result, task_us) -> list:
    hierarchy = (result.get("extra") or {}).get("memory_hierarchy")
    if not hierarchy:
        return []
    lines = list(_HIERARCHY_SECTION_HEADER)
    for label, key, desc in _MEMORY_PATH_ROWS:
        value = hierarchy.get(key)
        if value is None or value <= 0:
            continue
        lines.append(_markdown_path_row(label, value, desc, task_us))
    if hierarchy.get("reuse_ratios"):
        ratios = ", ".join(
            f"`{key}={value}x`" for key, value in hierarchy["reuse_ratios"].items()
        )
        lines.append(f"\n- 片上复用比: {ratios}")
    return lines


def _markdown_sol_section(sol) -> list:
    if not sol:
        return []
    return [
        "",
        "## 理论下界与 SOL",
        "",
        f"```json\n{json.dumps(sol, ensure_ascii=False, indent=2)}\n```",
    ]


def _markdown_findings_section(diagnosis) -> list:
    lines = ["", "## Top-Down 诊断结论", ""]
    if not diagnosis["findings"]:
        lines.append(
            "- 未触发显式高置信度阈值；建议补充 "
            "Memory/MemoryL0/L2Cache/ResourceConflictRatio 或理论字节数元数据。"
        )
    for finding in diagnosis["findings"]:
        lines.append(
            f"- **[{finding['severity'].upper()}] `{finding['category']}`**: "
            f"{finding['summary']} → {finding['next_action']}"
        )
    return lines


def _markdown_handoff_section(result) -> list:
    return [
        "",
        "## 可写入 query.json 的客观指标摘要",
        "",
        f"> {result['query_handoff']['objective_metrics_summary']}",
    ]


def format_markdown(result: dict) -> str:
    ident = result["identity"]
    diagnosis = result["top_down_diagnosis"]
    task_us = ident.get("task_duration_us")
    lines = _markdown_header(result, ident, diagnosis)
    lines.extend(_markdown_domain_rows(result["domains"]))
    lines.extend(_markdown_hierarchy_section(result, task_us))
    lines.extend(_markdown_sol_section(result["sol"]))
    lines.extend(_markdown_findings_section(diagnosis))
    lines.extend(_markdown_handoff_section(result))
    return "\n".join(lines)


def _compare_header_lines(before, after, delta) -> list:
    return [
        "# PMU 改前 vs 改后对比报告",
        "",
        (
            f"- 总耗时: `{before['total_duration_us']} us` "
            f"({before['kernel_count']} kernel) → "
            f"`{after['total_duration_us']} us` "
            f"({after['kernel_count']} kernel) | "
            f"加速比: **`{delta['speedup']}x`**"
        ),
        (
            f"- 总 GM 流量: `{before['total_gm_mb']} MiB` → "
            f"`{after['total_gm_mb']} MiB` "
            f"(比例: `{delta['gm_mb_ratio_after_over_before']}`)"
        ),
    ]


# (compare label, totals key, delta ratio key)
_COMPARE_TRAFFIC_ROWS = (
    ("L1→L0 流量", "total_l1_to_l0_mb", "l1_to_l0_ratio_after_over_before"),
    ("FixPipe 写出", "total_fixpipe_mb", "fixpipe_ratio_after_over_before"),
    ("UB↔Vector 流量", "total_ub_vec_mb", "ub_vec_ratio_after_over_before"),
)


def _compare_traffic_lines(before, after, delta) -> list:
    lines = []
    for label, total_key, ratio_key in _COMPARE_TRAFFIC_ROWS:
        if before.get(total_key) is None and after.get(total_key) is None:
            continue
        lines.append(
            f"- {label}: `{before.get(total_key)} MiB` → "
            f"`{after.get(total_key)} MiB` (比例: `{delta.get(ratio_key)}`)"
        )
    return lines


def _compare_kernel_rows(after) -> list:
    total = after["total_duration_us"] or 1.0
    lines = []
    for kernel in after["kernels"]:
        share = kernel["task_duration_us"] / total * 100.0
        lines.append(
            f"| `{kernel['op_name']}` | {kernel['task_duration_us']:.2f} | "
            f"{share:.1f}% | {kernel['gm_total_mb']} | "
            f"{kernel.get('l1_to_l0_mb')} | {kernel.get('fixpipe_mb')} | "
            f"`{kernel['primary_bottleneck']}` |"
        )
    return lines


def format_compare_markdown(comp: dict) -> str:
    before, after, delta = comp["before"], comp["after"], comp["delta"]
    lines = _compare_header_lines(before, after, delta)
    lines.extend(_compare_traffic_lines(before, after, delta))
    lines.extend(
        [
            f"- 机制判定: **`{delta['verdict']}`** — {delta['note']}",
            "",
            "## 改后子核拆解",
            "",
            "| Kernel | 耗时(us) | 占比 | GM(MiB) | L1→L0(MiB) | FixPipe(MiB) | 主瓶颈 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    lines.extend(_compare_kernel_rows(after))
    return "\n".join(lines)
