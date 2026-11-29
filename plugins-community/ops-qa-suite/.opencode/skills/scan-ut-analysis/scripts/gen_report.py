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

import os
import json
import argparse
from datetime import datetime, timezone


_UT_TYPES = ("infershape", "tiling", "kernel", "api")

_PRIORITY_ITEMS = (
    ("1", "kernel", ("涉及实际计算逻辑", "计算正确性最关键")),
    ("2", "api", ("涉及参数校验和接口测试",)),
    ("3", "infershape", ("部分可能为纯模板调用",)),
    ("4", "tiling", ("部分可能为极简实现",)),
)

_ANALYSIS_NOTE_LINES = (
    "## 分析说明",
    "",
    "### 分析方法",
    "",
    "本报告采用**基础分析模式**，仅检查目录结构：",
    "",
    "- 对比源文件目录与 UT 文件目录",
    "- 有源文件则必须有对应 UT",
    "- 不深入分析源文件实现逻辑",
    "",
    "### 可能误判的场景",
    "",
    "基础分析可能误判以下情况：",
    "",
    "1. **infershape 纯模板调用**",
    "   - 源文件行数 <= 25 行",
    "   - 无自定义 InferDataType 函数",
    "   - 只调用公共模板函数（InferShape4Elewise 等）",
    "   - 此类 infershape 不需要独立 UT",
    "",
    "2. **tiling 极简实现**",
    "   - 源文件行数 < 60 行",
    "   - 无实际 tiling 计算逻辑",
    "   - 仅做简单参数传递",
    "",
    "### 详细分析建议",
    "",
    "如需精确判断 infershape/tiling 是否真的需要独立 UT，建议：",
    "",
    "- 深入分析源文件实现逻辑",
    "- 检查源文件行数",
    "- 检查是否调用公共模板函数",
    "- 检查是否有自定义计算逻辑",
    "",
    "---",
    "",
)


def get_category_sort_key(cat, categories_order):
    if not categories_order:
        return (2, 999, cat)

    if cat.startswith("experimental/"):
        subcat = cat.split("/")[1]
        base_order = (
            categories_order.index(subcat) if subcat in categories_order else 999
        )
        return (1, base_order, cat)
    elif cat in categories_order:
        return (0, categories_order.index(cat), cat)
    else:
        return (2, 999, cat)


def generate_report(json_file, output_file):
    with open(json_file, "r", encoding="utf-8") as f:
        data = json.load(f)

    stats = data["stats"]
    category_stats = data["category_stats"]
    results = data["results"]
    repo_type = data.get("repo_type", "unknown")

    categories_order = sorted(category_stats.keys())
    missing_ops = [r for r in results if r["missing"]]
    report = _build_report_header(repo_type)

    _append_summary_and_categories(report, stats, category_stats, categories_order)
    _append_missing_details(report, missing_ops, categories_order)
    report.extend(_ANALYSIS_NOTE_LINES)
    _append_priority_suggestions(report, stats)
    _append_report_footer(report, json_file, output_file)

    output_dir = os.path.dirname(output_file)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    with open(output_file, "w", encoding="utf-8") as f:
        f.write("\n".join(report))

    print(f"报告已生成: {output_file}")
    print(f"报告共 {len(report)} 行")


def _build_report_header(repo_type):
    analysis_date = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    return [
        f"# {repo_type} UT 缺失分析报告（基础分析）",
        "",
        f"**分析日期**: {analysis_date}",
        "",
        f"**仓库类型**: {repo_type}",
        "",
        "**分析方法**: 基础分析（仅检查目录结构）",
        "",
        "---",
        "",
    ]


def _append_summary_and_categories(report, stats, category_stats, categories_order):
    report.extend(
        [
            "## 统计摘要",
            "",
            "| UT 类型 | 有源文件 | 缺失 UT | 缺失比例 |",
            "|---------|----------|---------|----------|",
        ]
    )
    for ut_type in _UT_TYPES:
        s = stats[ut_type]
        ratio = s["missing"] / s["has_source"] * 100 if s["has_source"] > 0 else 0
        report.append(
            f"| {ut_type} | {s['has_source']} | {s['missing']} | {ratio:.1f}% |"
        )

    report.extend(["", "---", "", "## 按分类统计", ""])
    report.append("| 分类 | UT 类型 | 有源文件 | 缺失 UT | 缺失比例 |")
    report.append("|------|---------|----------|---------|----------|")

    categories = sorted(
        category_stats.keys(), key=lambda x: get_category_sort_key(x, categories_order)
    )
    for cat in categories:
        for ut_type in _UT_TYPES:
            s = category_stats[cat].get(ut_type, {"has_source": 0, "missing": 0})
            if s["has_source"] > 0:
                ratio = s["missing"] / s["has_source"] * 100
                report.append(
                    f"| {cat} | {ut_type} | {s['has_source']} | {s['missing']} | {ratio:.1f}% |"
                )

    report.extend(["", "---", ""])


def _append_missing_details(report, missing_ops, categories_order):
    report.extend(
        [
            "## 缺失详情",
            "",
            f"**共 {len(missing_ops)} 个算子有 UT 缺失**",
            "",
            "| 序号 | 分类 | 算子 | 路径 | 缺失类型 |",
            "|------|------|------|------|----------|",
        ]
    )

    sorted_missing = sorted(
        missing_ops,
        key=lambda x: (
            get_category_sort_key(x["category"], categories_order),
            x["name"],
        ),
    )
    for idx, item in enumerate(sorted_missing, 1):
        missing_str = ", ".join(item["missing"])
        report.append(
            f"| {idx} | {item['category']} | {item['name']} | `{item['path']}` | {missing_str} |"
        )

    report.extend(["", "---", ""])


def _append_priority_suggestions(report, stats):
    report.extend(["## 建议", "", "### 优先级排序", ""])
    total_missing = sum(s["missing"] for s in stats.values())
    if total_missing > 0:
        report.append(
            f"共缺失 {total_missing} 个 UT，根据缺失数量和重要性，建议按以下优先级补充 UT："
        )
    else:
        report.append(f"共缺失 {total_missing} 个 UT，当前无需补充 UT。")
    report.append("")

    for index, ut_type, notes in _PRIORITY_ITEMS:
        s = stats.get(ut_type, {"has_source": 0, "missing": 0})
        if s["missing"] <= 0:
            continue
        ratio = s["missing"] / s["has_source"] * 100 if s["has_source"] > 0 else 0
        report.append(f"{index}. **{ut_type} UT（缺失 {s['missing']} 个）**")
        for note in notes:
            report.append(f"   - {note}")
        report.append(f"   - 缺失比例 {ratio:.1f}%")


def _append_report_footer(report, json_file, output_file):
    report.extend(
        [
            "",
            "---",
            "",
            "**报告生成完成**",
            "",
            f"- JSON 数据文件: {json_file}",
            f"- Markdown 报告: {output_file}",
        ]
    )


def main():
    parser = argparse.ArgumentParser(description="UT 缺失报告生成脚本")
    parser.add_argument("--input", required=True, help="输入 JSON 文件路径")
    parser.add_argument(
        "--output",
        default=None,
        help="输出 Markdown 文件路径（默认 reports/{date}/{repo}/ut-analysis-guide_report_{time}.md）",
    )

    args = parser.parse_args()

    if args.output:
        output_file = args.output
    else:
        import re

        match = re.search(r"reports/(\d{8})/([^/]+)/", args.input)
        if match:
            date_str, repo = match.groups()
            time_str = datetime.now(tz=timezone.utc).strftime("%H%M%S")
            output_file = (
                f"reports/{date_str}/{repo}/ut-analysis-guide_report_{time_str}.md"
            )
        else:
            output_file = args.input.replace(".json", ".md")

    generate_report(args.input, output_file)


if __name__ == "__main__":
    main()
