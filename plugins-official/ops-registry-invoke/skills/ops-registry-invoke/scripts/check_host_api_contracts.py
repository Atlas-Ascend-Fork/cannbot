#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Static contract checks for Host InferShape/Tiling, ACLNN op_api, OpDef/REG_OP, and ops-info."""

from __future__ import annotations

import argparse
import ast
from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Dict, Iterator, List, Optional, Sequence, Set, Tuple

LOGGER = logging.getLogger(__name__)

BARE_OP_LOGE_RE = re.compile(r"\bOP_LOGE\s*\(")
STRUCTURED_GE_ERR_RE = re.compile(
    r"\b(?:OP_LOGE_FOR_INVALID_\w+|REPORT_(?:INPUT|INNER|CALL)_ERROR)\s*\("
)
SELF_REPORTING_OP_CHECK_MACROS = (
    "OP_CHECK_NULL",
    "OP_CHECK_DTYPE_NOT_SUPPORT",
    "OP_CHECK_DTYPE_NOT_MATCH",
    "OP_CHECK_DTYPE_NOT_SAME",
    "OP_CHECK_RESULT_DTYPE_CAST_FAILED",
    "OP_CHECK_BROADCAST",
    "OP_CHECK_BROADCAST_WITH_SHAPE",
    "OP_CHECK_BROADCAST_AND_INFER_SHAPE",
    "OP_CHECK_SHAPE_NOT_EQUAL",
    "OP_CHECK_SHAPE_AND_SCALAR_EQUAL",
    "OP_CHECK_SHAPE_NOT_EQUAL_WITH_EXPECTED_SIZE",
    "OP_CHECK_WRONG_DIMENSION",
    "OP_CHECK_MAX_DIM",
    "OP_CHECK_MIN_DIM",
    "OP_CHECK_COMM_INPUT",
    "OP_CHECK_ADD_TO_LAUNCHER_LIST_AICORE",
    "OP_CHECK_INFERSHAPE",
    "OP_CHECK_TENSORLIST_SIZE_EQUAL",
    "OP_CHECK_NULL_WITH_CONTEXT",
    "OP_CHECK_NOTNULL",
)
REPORT_CALL_RE = re.compile(
    r"\b(?:OP_LOGE|OP_LOGE_FOR_INVALID_\w+|CHECK_COND|CHECK_RET_CODE|"
    + "|".join(SELF_REPORTING_OP_CHECK_MACROS)
    + r"|REPORT_(?:INPUT|INNER|CALL)_ERROR)\s*\("
)
OP_CHECK_CALL_RE = re.compile(r"\b(OP_CHECK|OP_CHECK_IF)\s*\(")
CHECK_COND_CALL_RE = re.compile(r"\bCHECK_COND\s*\(")
IF_CALL_RE = re.compile(r"\bif\s*\(")
_TMPL_ARGS_PAT = r"<[^;{}()<>]*(?:<[^;{}()<>]*>[^;{}()<>]*)*>"
FUNC_DEF_RE = re.compile(
    r"(?:^[ \t]*|\bnamespace\s*\{\s*)((?:[\w:]+(?:" + _TMPL_ARGS_PAT + r")?[\s*&]+)+)"
    r"(?:[A-Za-z_]\w*::)*([A-Za-z_]\w*)\s*\(([^;{}]*)\)\s*(?:const\s*)?\{",
    re.MULTILINE,
)
ANON_NS_RE = re.compile(r"\bnamespace\s*\{")
CONTROL_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "else", "namespace", "class", "struct"})
IDENT_CALL_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
STATUS_LITERAL_PAT = r"(?:nullptr|NULL|true|false|0|(?:ge::)?GRAPH_SUCCESS|ACLNN_SUCCESS)"
DIRECT_VAR_CMP_RE = re.compile(
    rf"^(?:([A-Za-z_]\w*)\s*(?:==|!=)\s*{STATUS_LITERAL_PAT}|"
    rf"{STATUS_LITERAL_PAT}\s*(?:==|!=)\s*([A-Za-z_]\w*))$"
)
FAIL_VAR_COND_RE = re.compile(
    r"(?:!\s*(?<!->)(?<!\.)\b([A-Za-z_]\w*)\b(?!\s*(?:->|\.))|"
    r"(?<!->)(?<!\.)\b([A-Za-z_]\w*)\s*(?:==\s*(?:false|nullptr|NULL|0)|!=\s*(?:true|ACLNN_SUCCESS|0))\b|"
    r"\b(?:(?:false|nullptr|NULL|0)\s*==|(?:true|ACLNN_SUCCESS|0)\s*!=)\s*([A-Za-z_]\w*)\b(?!\s*(?:->|\.)))"
)
BB_BEFORE_BOUNDARY_RE = re.compile(
    r"\b(?:return|break|continue|goto)\b|\bcase\b(?:[^:;{}]|::)*:|\bdefault\s*:"
)
BB_AFTER_BOUNDARY_RE = re.compile(
    r"\b(?:return|break|continue|goto|if|else|for|while|switch|case|default|OP_CHECK|OP_CHECK_IF)\b"
)
GUARDED_STMT_RE = re.compile(r"^(?:if|else|for|while|switch|OP_CHECK|OP_CHECK_IF)\b")
STD_GET_VAR_RE = re.compile(r"^(?:std::)?get\s*<[^>]+>\s*\(\s*([A-Za-z_]\w*)\s*\)$")
OPDEF_CLASS_RE = re.compile(r"\bclass\s+([A-Za-z_]\w*)\s*:\s*public\s+(?:ops::)?OpDef\s*\{")
OPDEF_INPUT_RE = re.compile(r'this->Input\s*\(\s*"([^"]+)"\s*\)')
OPDEF_OUTPUT_RE = re.compile(r'this->Output\s*\(\s*"([^"]+)"\s*\)')
OPDEF_NON_REQUIRED_RE = re.compile(r"\.ParamType\s*\(\s*(?:ops::)?(?:OPTIONAL|DYNAMIC)\s*\)")
OPDEF_PARAM_TYPE_RE = re.compile(r"\.ParamType\s*\(\s*(?:ops::)?(REQUIRED|OPTIONAL|DYNAMIC)\s*\)")
REG_OP_BLOCK_RE = re.compile(
    r"\bREG_OP\s*\(\s*([A-Za-z_]\w*)\s*\)([\s\S]*?)\.OP_END_FACTORY_REG\s*\(\s*([A-Za-z_]\w*)\s*\)"
)
REG_OP_PORT_RE = re.compile(
    r"\.(INPUT|OPTIONAL_INPUT|DYNAMIC_INPUT|OUTPUT|OPTIONAL_OUTPUT|DYNAMIC_OUTPUT)\s*\(\s*([A-Za-z_]\w*)\s*,"
)
REG_OP_INPUT_RE = re.compile(r"\.(?:INPUT|OPTIONAL_INPUT|DYNAMIC_INPUT)\s*\(\s*([A-Za-z_]\w*)\s*,")
TILING_PARSE_BIND_RE = re.compile(r"\.TilingParse\s*(?:<[^>]+>)?\s*\(\s*(?:[A-Za-z_]\w*::)*([A-Za-z_]\w*)\s*\)")
TILING_PARSE_NAME_RE = re.compile(r"^Tiling(?:Parse|Prepare)[A-Za-z0-9_]*$")
COMPILE_INFO_GET_RE = re.compile(r"\b([A-Za-z_]\w*)\s*=\s*[^;{}]*?\bGetCompile(?:d)?Info\s*(?:<[^>]+>)?\s*\(")
PLATFORM_SCALAR_QUERY_RE = re.compile(r"\b(?:GetCoreNumAiv|GetCoreNumAic)\s*\(")
PLATFORM_MEM_QUERY_RE = re.compile(
    r"\bGetCoreMemSize\s*\([^,]+,\s*&?\s*([A-Za-z_]\w*(?:\s*(?:->|\.)\s*[A-Za-z_]\w*)?)\s*\)"
)
INFERSHAPE_BIND_RE = re.compile(r"\.InferShape\s*\(\s*(?:[A-Za-z_]\w*::)*([A-Za-z_]\w*)\s*\)")
INFERSHAPE_MACRO_RE = re.compile(r"\bIMPLEMT_(?:COMMON_)?INFERFUNC\s*\([^)]*\)\s*\{")
UNKNOWN_RANK_CALL_RE = re.compile(r"\b(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\(")
UNKNOWN_RANK_TOKEN_RE = re.compile(
    r"\b(?:UNKNOWN_DIM_NUM|SetUnknownRank\w*|SetUnknownDimNum|IsUnknownRank\w*|IsUnknownDimNum)\b"
)
UNKNOWN_RANK_DIM_CMP_RE = re.compile(r"\bGetDim\s*\(\s*0\s*\)\s*==\s*(?:ge::UNKNOWN_DIM_NUM|-2)\b")
UNKNOWN_RANK_BOOL_DECL_RE = re.compile(
    r"\b([A-Za-z_]\w*)\s*=\s*[^;{}]*?(?:\b(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\(|\bUNKNOWN_DIM_NUM\b)"
)
FIXED_DIM_NUM_NE_RE = re.compile(
    r"\bGetDimNum\s*\(\s*\)\s*(?:!=\s*(?!1\b)(?:[A-Za-z_]\w*|\d+)|<\s*(?:[2-9]|\d{2,})\b)"
)
FIXED_DIM_NUM_EQ_RE = re.compile(
    r"\bGetDimNum\s*\(\s*\)\s*(?:==\s*(?!1\b)(?:[A-Za-z_]\w*|\d+)|>=\s*(?:[2-9]|\d{2,})\b)"
)
TENSOR_TYPE_LIST_RE = re.compile(r"TensorType\s*\(\s*\{([^}]*)\}\s*\)")
DTYPE_TOKEN_RE = re.compile(r"\b(?:ge::)?(DT_[A-Z0-9_]+)\b")
OPDEF_CFG_VAR_RE = re.compile(r"\bOpAICoreConfig\s+([A-Za-z_]\w*)\b")
OPDEF_FLAG_RE = re.compile(
    r"\.(DynamicShapeSupportFlag|DynamicRankSupportFlag|DynamicCompileStaticFlag|DynamicFormatFlag)"
    r"\s*\(\s*(true|false)\s*\)"
)
ADD_CONFIG_RE = re.compile(r'\.AddConfig\s*\(\s*"([^"]+)"\s*(?:,\s*([A-Za-z_]\w*))?\s*\)')
SINGLE_DTYPE_NE_RE = re.compile(
    r"(?:\b([A-Za-z_]\w*)\s*(->|\.)\s*GetDataType\s*\(\s*\)\s*!=\s*(?:ge::)?(DT_[A-Z0-9_]+)\b"
    r"|\b(?:ge::)?(DT_[A-Z0-9_]+)\s*!=\s*([A-Za-z_]\w*)\s*(->|\.)\s*GetDataType\s*\(\s*\))"
)
SINGLE_DTYPE_EQ_RE = re.compile(
    r"(?:\b([A-Za-z_]\w*)\s*(->|\.)\s*GetDataType\s*\(\s*\)\s*==\s*(?:ge::)?(DT_[A-Z0-9_]+)\b"
    r"|\b(?:ge::)?(DT_[A-Z0-9_]+)\s*==\s*([A-Za-z_]\w*)\s*(->|\.)\s*GetDataType\s*\(\s*\))"
)
INLINE_INPUT_DTYPE_NE_RE = re.compile(
    r"(?:\b[A-Za-z_]\w*\s*(?:->|\.)\s*(Get(?:Optional|Required|Dynamic)?Input(?:Desc|Tensor))"
    r"\s*\(\s*(\d+)[uUlL]*(?:\s*,[^)]*)?\)\s*(->|\.)\s*GetDataType\s*\(\s*\)\s*!=\s*(?:ge::)?(DT_[A-Z0-9_]+)\b"
    r"|\b(?:ge::)?(DT_[A-Z0-9_]+)\s*!=\s*[A-Za-z_]\w*\s*(?:->|\.)\s*"
    r"(Get(?:Optional|Required|Dynamic)?Input(?:Desc|Tensor))\s*\(\s*(\d+)[uUlL]*(?:\s*,[^)]*)?\)\s*"
    r"(->|\.)\s*GetDataType\s*\(\s*\))"
)
INLINE_INPUT_DTYPE_EQ_RE = re.compile(
    r"(?:\b[A-Za-z_]\w*\s*(?:->|\.)\s*(Get(?:Optional|Required|Dynamic)?Input(?:Desc|Tensor))"
    r"\s*\(\s*(\d+)[uUlL]*(?:\s*,[^)]*)?\)\s*(->|\.)\s*GetDataType\s*\(\s*\)\s*==\s*(?:ge::)?(DT_[A-Z0-9_]+)\b"
    r"|\b(?:ge::)?(DT_[A-Z0-9_]+)\s*==\s*[A-Za-z_]\w*\s*(?:->|\.)\s*"
    r"(Get(?:Optional|Required|Dynamic)?Input(?:Desc|Tensor))\s*\(\s*(\d+)[uUlL]*(?:\s*,[^)]*)?\)\s*"
    r"(->|\.)\s*GetDataType\s*\(\s*\))"
)
LOCAL_DTYPE_NE_RE = re.compile(
    r"(?:\b([A-Za-z_]\w*)\s*!=\s*(?:ge::)?(DT_[A-Z0-9_]+)\b|\b(?:ge::)?(DT_[A-Z0-9_]+)\s*!=\s*([A-Za-z_]\w*)\b)"
)
LOCAL_DTYPE_EQ_RE = re.compile(
    r"(?:\b([A-Za-z_]\w*)\s*==\s*(?:ge::)?(DT_[A-Z0-9_]+)\b|\b(?:ge::)?(DT_[A-Z0-9_]+)\s*==\s*([A-Za-z_]\w*)\b)"
)
RHS_VAR_GET_DTYPE_RE = re.compile(
    r"^\s*(?:static_cast\s*<[^>]+>\s*\(\s*)?\(?\s*([A-Za-z_]\w*)\s*(?:->|\.)\s*GetDataType\s*\(\s*\)\s*\)?\s*\)?\s*$"
)
RHS_INLINE_GET_DTYPE_RE = re.compile(
    r"^\s*(?:static_cast\s*<[^>]+>\s*\(\s*)?\(?\s*[A-Za-z_]\w*\s*(?:->|\.)\s*"
    r"(Get(?:Optional|Required|Dynamic)?Input(?:Desc|Tensor))\s*\(\s*(\d+)[uUlL]*(?:\s*,[^)]*)?\)\s*"
    r"(?:->|\.)\s*GetDataType\s*\(\s*\)\s*\)?\s*\)?\s*$"
)
TYPE_OR_NS_HEAD_RE = re.compile(r"\b(?:namespace|class|struct|union|extern)\b")
NS_QUAL_TAIL_RE = re.compile(r"(?:\b[A-Za-z_]\w*::)+$")
LOCAL_DECL_LEAD_RE = re.compile(
    r"(?:^|[;{}])\s*(?:const\s+|volatile\s+|static\s+)*"
    r"(?:auto|bool|int\w*|uint\w*|size_t|(?:[A-Za-z_]\w*::)*[A-Za-z_]\w*)\s*(?:const\s*)?[*&]?\s*$"
)
FAIL_CALL_AFTER_RE = re.compile(r"^\s*(?:==\s*(?:false|nullptr|NULL|0)|!=\s*(?:true|ACLNN_SUCCESS|0))\b")
FAIL_CALL_BEFORE_RE = re.compile(r"\b(?:(?:false|nullptr|NULL|0)\s*==|(?:true|ACLNN_SUCCESS|0)\s*!=)\s*$")
INPUT_GETTER_RE = re.compile(
    r"\b(Get(?:Optional|Required|Dynamic)?Input(?:Desc|Tensor))\s*\(\s*(\d+)[uUlL]*(?:\s*,[^)]*)?\)"
)
OUTPUT_GETTER_RE = re.compile(r"\bGet(?:Optional|Required|Dynamic)?Output(?:Desc|Tensor)\s*\(")
REJECT_EXIT_RE = re.compile(r"\b(?:GRAPH_FAILED|OP_LOGE\w*|REPORT_\w+_ERROR)\b|return\s+false\b")
OPS_INFO_PATCH_RE = re.compile(r"ops-info\.(?:json|ini)", re.IGNORECASE)
CMAKE_CMD_RE = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
CMAKE_FILE_WRITE_RE = re.compile(r"^\s*(?:WRITE|APPEND|GENERATE|CONFIGURE)\b", re.IGNORECASE)
CMAKE_STR_REPLACE_RE = re.compile(r"^\s*(?:REGEX\s+)?REPLACE\b", re.IGNORECASE)
CMAKE_CODE_WRITE_RE = re.compile(
    r"\bfile\s*\(\s*(?:WRITE|APPEND|GENERATE|CONFIGURE)\b|\bstring\s*\(\s*(?:REGEX\s+)?REPLACE\b",
    re.IGNORECASE,
)
PY_WRITE_RE = re.compile(r"""(?:json\.dump\s*\(|write_text\s*\(|open\s*\([^)]*['"][wa])""")
PY_INLINE_CODE_RE = re.compile(r"""\s-c\s+(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)")""")
PY_OPEN_WRITE_TARGET_RE = re.compile(
    r"""(?:open\s*\(\s*([^,)]+),\s*['"][wa]|Path\s*\(\s*([^)]+)\)\s*\.write_text\s*\()"""
)
SH_SUBSHELL_RE = re.compile(r"""\b(?:bash|sh)\s+-c\s+(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)")""")
SH_INPLACE_RE = re.compile(
    r"(?:\bsed\s+[^;|&]*-[a-zA-Z]*i|\bperl\s+[^;|&]*-[a-zA-Z]*i|\bawk\s+[^;|&]*-i\s+inplace|\bsponge\b)"
)
SH_REDIR_STRIP_RE = re.compile(r"(?:\d*>>?|\d*<&?)\s*\S+")
SH_REDIRECT_TARGET_RE = re.compile(r"(?<![2&])>{1,2}\s*([^\s;&|]+)")
SH_INFO_VAR_RE = re.compile(r"\b([A-Za-z_]\w*)=[^\n;]*ops-info\.(?:json|ini)", re.IGNORECASE)
JSON_SOC_RE = re.compile(r"^aic-(.+)-ops-info\.json$", re.IGNORECASE)
SKIP_DIRS = frozenset({"build", "tests", ".git", "__pycache__"})
CAPABILITY_KEYS = (
    "dynamicShapeSupport",
    "dynamicRankSupport",
    "dynamicCompileStatic",
    "dynamicFormat",
)
FLAG_TO_JSON_KEY = {
    "DynamicShapeSupportFlag": "dynamicShapeSupport",
    "DynamicRankSupportFlag": "dynamicRankSupport",
    "DynamicCompileStaticFlag": "dynamicCompileStatic",
    "DynamicFormatFlag": "dynamicFormat",
}
CPP_COMMENT_RE = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')')


@dataclass(frozen=True)
class Finding:
    check: str
    path: str
    line: int
    message: str


@dataclass(frozen=True)
class OpDefInputIndex:
    ir_map: Dict[int, str]
    inst_map: Dict[int, str]


def strip_cpp_comments_only(source: str) -> str:
    """Replace C/C++ comments with spaces while keeping string literals and line numbers."""
    return CPP_COMMENT_RE.sub(
        lambda m: m.group(1) if m.group(1) is not None else "".join("\n" if c == "\n" else " " for c in m.group(0)),
        source,
    )


def strip_cpp_comments_and_strings(source: str) -> str:
    """Replace comments and string literals with spaces while preserving line numbers."""
    return CPP_COMMENT_RE.sub(
        lambda m: "".join("\n" if c == "\n" else " " for c in m.group(0)),
        source,
    )


def _line_number(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _find_matching(text: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _split_top_level(text: str, sep: str) -> List[str]:
    parts: List[str] = []
    depth = 0
    start = 0
    sep_len = len(sep)
    idx = 0
    while idx < len(text):
        ch = text[idx]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and text[idx:idx + sep_len] == sep:
            parts.append(text[start:idx])
            idx += sep_len
            start = idx
            continue
        idx += 1
    parts.append(text[start:])
    return parts


def _iter_pruned_files(
    root: Path, names: Optional[Set[str]] = None, suffixes: Tuple[str, ...] = ()
) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("build"))
        for fname in sorted(filenames):
            if names is not None and fname not in names:
                continue
            if suffixes and not fname.endswith(suffixes):
                continue
            yield Path(dirpath) / fname


def _rel_path(op_dir: Path, file_path: Path) -> str:
    try:
        return file_path.relative_to(op_dir).as_posix()
    except ValueError:
        return file_path.as_posix()


def _find_enclosing_if_blocks(cleaned: str) -> List[Tuple[int, str, int, int]]:
    """Return list of (if_start, cond_text, body_start, body_end) for braced `if (...) { ... }`."""
    blocks: List[Tuple[int, str, int, int]] = []
    for match in IF_CALL_RE.finditer(cleaned):
        open_p = match.end() - 1
        close_p = _find_matching(cleaned, open_p, "(", ")")
        if close_p == -1:
            continue
        after = cleaned[close_p + 1:].lstrip()
        if not after.startswith("{"):
            continue
        open_b = cleaned.find("{", close_p + 1)
        close_b = _find_matching(cleaned, open_b, "{", "}")
        if close_b != -1:
            blocks.append((match.start(), cleaned[open_p + 1:close_p], open_b, close_b))
    return blocks


def _enclosing_func_body_start(text: str, pos: int) -> int:
    """Locate opening `{` of the enclosing function body before `pos` without crossing into outer scopes."""
    depth = 0
    best = 0
    for idx in range(pos - 1, -1, -1):
        ch = text[idx]
        if ch == "}":
            depth += 1
        elif ch == "{":
            if depth > 0:
                depth -= 1
                continue
            cut = max(text.rfind(";", 0, idx), text.rfind("{", 0, idx), text.rfind("}", 0, idx))
            head = text[cut + 1:idx]
            if TYPE_OR_NS_HEAD_RE.search(head) and ")" not in head:
                break
            best = idx + 1
    return best


def _active_brace_starts(text: str, start: int, pos: int) -> Set[int]:
    """Return opening `{` indices inside [start, pos) that remain open at `pos`."""
    stack: List[int] = []
    for idx in range(start, pos):
        ch = text[idx]
        if ch == "{":
            stack.append(idx)
        elif ch == "}" and stack:
            stack.pop()
    return set(stack)


def _enclosing_open_brace(text: str, start: int, target: int) -> Optional[int]:
    stack: List[int] = []
    for idx in range(start, target):
        ch = text[idx]
        if ch == "{":
            stack.append(idx)
        elif ch == "}" and stack:
            stack.pop()
    return stack[-1] if stack else None


def _find_last_assignment(text: str, pos: int, var: str) -> Tuple[Optional[str], int]:
    """Return (rhs, assign_pos) for last visible assignment to `var` before `pos` in enclosing function."""
    escaped = re.escape(var)
    assign_re = re.compile(
        rf"(?:\b{escaped}|\bauto\s*(?:&{{1,2}}\s*)?\[[^\]]*\b{escaped}\b[^\]]*\])\s*=(?!=)\s*([^;{{}}]+);"
    )
    start = _enclosing_func_body_start(text, pos)
    active_braces = _active_brace_starts(text, start, pos)
    last_rhs: Optional[str] = None
    last_pos = -1
    for match in assign_re.finditer(text, start, pos):
        owner_b = _enclosing_open_brace(text, start, match.start())
        if owner_b is not None and owner_b not in active_braces:
            lead = text[max(start, match.start() - 64):match.start()]
            if LOCAL_DECL_LEAD_RE.search(lead):
                continue
        last_rhs = match.group(1)
        last_pos = match.start()
    return last_rhs, last_pos


def _find_last_assignment_rhs(text: str, pos: int, var: str) -> Optional[str]:
    rhs, _ = _find_last_assignment(text, pos, var)
    return rhs


def _find_enclosing_op_check_calls(cleaned: str) -> List[Tuple[int, str, str, int, int]]:
    """Return (call_start, macro_name, cond_text, log_start, log_end) for OP_CHECK[_IF] calls."""
    calls: List[Tuple[int, str, str, int, int]] = []
    for match in OP_CHECK_CALL_RE.finditer(cleaned):
        open_p = match.end() - 1
        close_p = _find_matching(cleaned, open_p, "(", ")")
        if close_p == -1:
            continue
        inner = cleaned[open_p + 1:close_p]
        args = _split_top_level(inner, ",")
        if len(args) < 2:
            continue
        log_start = open_p + 1 + len(args[0]) + 1
        log_end = log_start + len(args[1])
        calls.append((match.start(), match.group(1), args[0], log_start, log_end))
    return calls


def _is_setter_status_cond(cleaned: str, pos: int, cond: str, invert: bool = False) -> bool:
    if re.search(r"\b(?:SetOutputDataType|UpdateOutputDesc)\s*\(", cond):
        return True
    op_pat = r"==" if invert else r"!="
    status_re = re.compile(
        rf"(?:\b([A-Za-z_]\w*)\s*{op_pat}\s*(?:ge::)?GRAPH_SUCCESS\b|"
        rf"\b(?:ge::)?GRAPH_SUCCESS\s*{op_pat}\s*([A-Za-z_]\w*)\b)"
    )
    for status_m in status_re.finditer(cond):
        var = status_m.group(1) or status_m.group(2)
        last_rhs = _find_last_assignment_rhs(cleaned, pos, var)
        if last_rhs and re.search(r"\b(?:SetOutputDataType|UpdateOutputDesc)\s*\(", last_rhs):
            return True
    return False


def _has_basic_block_structured_error(cleaned: str, loge_pos: int, allow_after: bool = True) -> bool:
    before_start = max(cleaned.rfind("{", 0, loge_pos), cleaned.rfind("}", 0, loge_pos)) + 1
    seg_before = cleaned[before_start:loge_pos]
    last_bound = None
    for bound_m in BB_BEFORE_BOUNDARY_RE.finditer(seg_before):
        last_bound = bound_m
    if last_bound is not None:
        seg_before = seg_before[last_bound.end():]
    for stmt in seg_before.split(";"):
        stripped = stmt.strip()
        if stripped and not GUARDED_STMT_RE.match(stripped) and STRUCTURED_GE_ERR_RE.search(stripped):
            return True
    if not allow_after:
        return False
    next_open = cleaned.find("{", loge_pos)
    next_close = cleaned.find("}", loge_pos)
    after_end = min((p for p in (next_open, next_close) if p != -1), default=len(cleaned))
    seg_after = cleaned[loge_pos:after_end]
    after_bound = BB_AFTER_BOUNDARY_RE.search(seg_after)
    if after_bound is not None:
        seg_after = seg_after[:after_bound.start()]
    return bool(STRUCTURED_GE_ERR_RE.search(seg_after))


def _find_innermost_span(items: Sequence[Tuple], pos: int, start_idx: int, end_idx: int) -> Optional[Tuple]:
    best = None
    for item in items:
        if item[start_idx] <= pos < item[end_idx]:
            if best is None or (item[end_idx] - item[start_idx]) < (best[end_idx] - best[start_idx]):
                best = item
    return best


def _is_direct_block_child(cleaned: str, open_b: int, pos: int) -> bool:
    depth = 0
    for ch in cleaned[open_b:pos]:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
    return depth == 1


def _is_exempt_infershape_loge(
    cleaned: str,
    loge_pos: int,
    if_blocks: Sequence[Tuple[int, str, int, int]],
    op_checks: Sequence[Tuple[int, str, str, int, int]],
) -> bool:
    inner_chk = _find_innermost_span(op_checks, loge_pos, 3, 4)
    if inner_chk is not None:
        if STRUCTURED_GE_ERR_RE.search(cleaned[inner_chk[3]:inner_chk[4]]):
            return True
        if _is_setter_status_cond(cleaned, inner_chk[0], inner_chk[2], invert=(inner_chk[1] == "OP_CHECK")):
            return True
    else:
        innermost = _find_innermost_span(if_blocks, loge_pos, 2, 3)
        if innermost is not None and _is_direct_block_child(cleaned, innermost[2], loge_pos):
            if _is_setter_status_cond(cleaned, innermost[0], innermost[1]):
                return True
    check_pos = inner_chk[0] if inner_chk is not None else loge_pos
    return _has_basic_block_structured_error(cleaned, check_pos, allow_after=(inner_chk is None))


def check_infershape_bare_op_loge(op_dir: Path) -> List[Finding]:
    """Flag bare OP_LOGE(...) in InferShape / GraphInfer validation exits (triggers EZ9999 in GE)."""
    findings: List[Finding] = []
    targets: List[Path] = []
    for subdir, pattern in (("op_host", "*infershape*.cpp"), ("op_graph", "*graph_infer*.cpp")):
        base = op_dir / subdir
        if base.is_dir():
            targets.extend(sorted(base.rglob(pattern)))
    for path in targets:
        cleaned = strip_cpp_comments_and_strings(path.read_text(encoding="utf-8", errors="ignore"))
        if_blocks = _find_enclosing_if_blocks(cleaned)
        op_checks = _find_enclosing_op_check_calls(cleaned)
        rel = _rel_path(op_dir, path)
        for match in BARE_OP_LOGE_RE.finditer(cleaned):
            if _is_exempt_infershape_loge(cleaned, match.start(), if_blocks, op_checks):
                continue
            findings.append(
                Finding(
                    check="infershape_bare_op_loge",
                    path=rel,
                    line=_line_number(cleaned, match.start()),
                    message=(
                        "Bare `OP_LOGE(...)` in shape/dtype validation does not report a structured GE error code "
                        "and causes EZ9999; use `OP_LOGE_FOR_INVALID_*` or structured `REPORT_*_ERROR` macros."
                    ),
                )
            )
    return findings


def _find_anon_namespace_ranges(cleaned: str) -> List[Tuple[int, int]]:
    ranges: List[Tuple[int, int]] = []
    for match in ANON_NS_RE.finditer(cleaned):
        open_b = match.end() - 1
        close_b = _find_matching(cleaned, open_b, "{", "}")
        if close_b != -1:
            ranges.append((open_b, close_b))
    return ranges


def _extract_scoped_functions(cleaned: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    global_funcs: Dict[str, str] = {}
    local_funcs: Dict[str, str] = {}
    anon_ranges = _find_anon_namespace_ranges(cleaned)
    for match in FUNC_DEF_RE.finditer(cleaned):
        prefix, name = match.group(1), match.group(2)
        if name in CONTROL_KEYWORDS:
            continue
        open_brace = match.end() - 1
        close_brace = _find_matching(cleaned, open_brace, "{", "}")
        if close_brace == -1:
            continue
        body = cleaned[open_brace:close_brace + 1]
        is_local = bool(re.search(r"\bstatic\b", prefix)) or any(
            start < match.start(2) < end for start, end in anon_ranges
        )
        bucket = local_funcs if is_local else global_funcs
        bucket[name] = bucket.get(name, "") + "\n" + body
    return global_funcs, local_funcs


def _body_calls_reporting(
    rel: str,
    body: str,
    local_keys: Set[Tuple[Optional[str], str]],
    reporting: Set[Tuple[Optional[str], str]],
) -> bool:
    for callee in {m.group(1) for m in IDENT_CALL_RE.finditer(body)}:
        target = (rel, callee) if (rel, callee) in local_keys else (None, callee)
        if target in reporting:
            return True
    return False


def _find_scoped_reporting_functions(
    entries: Sequence[Tuple[Tuple[Optional[str], str], str, str]],
    local_keys: Set[Tuple[Optional[str], str]],
) -> Set[Tuple[Optional[str], str]]:
    reporting = {key for key, _, body in entries if REPORT_CALL_RE.search(body)}
    changed = True
    while changed:
        changed = False
        for key, rel, body in entries:
            if key not in reporting and _body_calls_reporting(rel, body, local_keys, reporting):
                reporting.add(key)
                changed = True
    return reporting


def _top_level_block_text(body: str) -> str:
    """Keep only statements at brace depth 1 (excluding nested `{...}` sub-blocks)."""
    out: List[str] = []
    depth = 0
    for ch in body:
        if ch == "{":
            depth += 1
            if depth == 1:
                out.append(ch)
        elif ch == "}":
            if depth == 1:
                out.append(ch)
            depth = max(0, depth - 1)
        elif depth == 1:
            out.append(ch)
    return "".join(out)


def _is_failed_call_at(text: str, call_m: re.Match) -> bool:
    open_p = call_m.end() - 1
    close_p = _find_matching(text, open_p, "(", ")")
    if close_p == -1:
        return False
    before = NS_QUAL_TAIL_RE.sub("", text[:call_m.start()])
    after = text[close_p + 1:]
    return bool(
        re.search(r"!\s*$", before)
        or FAIL_CALL_AFTER_RE.match(after)
        or FAIL_CALL_BEFORE_RE.search(before)
    )


def _first_reporting_callee(rhs: Optional[str], reporting: Set[str]) -> Optional[str]:
    if not rhs:
        return None
    for callee_m in IDENT_CALL_RE.finditer(rhs):
        if callee_m.group(1) in reporting:
            return callee_m.group(1)
    return None


def _rhs_reporting_callee_with_polarity(rhs: Optional[str], reporting: Set[str]) -> Tuple[Optional[str], bool]:
    """Return (callee, is_failure_flag_expr) for an assigned boolean/status RHS."""
    if not rhs:
        return None, False
    for callee_m in IDENT_CALL_RE.finditer(rhs):
        fn = callee_m.group(1)
        if fn in reporting:
            return fn, _is_failed_call_at(rhs, callee_m)
    return None, False


def _match_failed_callee_in_cond(cleaned: str, if_start: int, cond: str, reporting: Set[str]) -> Optional[str]:
    for call_m in IDENT_CALL_RE.finditer(cond):
        fn = call_m.group(1)
        if fn in reporting and _is_failed_call_at(cond, call_m):
            return fn
    for m in FAIL_VAR_COND_RE.finditer(cond):
        var = m.group(1) or m.group(2) or m.group(3)
        rhs = _find_last_assignment_rhs(cleaned, if_start, var)
        hit, is_fail_rhs = _rhs_reporting_callee_with_polarity(rhs, reporting)
        if hit and not is_fail_rhs:
            return hit
    return None


def _unwrap_checked_target(atom: str) -> Optional[str]:
    if re.fullmatch(r"[A-Za-z_]\w*", atom):
        return atom
    get_m = STD_GET_VAR_RE.fullmatch(atom)
    if get_m:
        return get_m.group(1)
    cmp_m = DIRECT_VAR_CMP_RE.fullmatch(atom)
    if cmp_m:
        return cmp_m.group(1) or cmp_m.group(2)
    for op in ("==", "!="):
        parts = _split_top_level(atom, op)
        if len(parts) == 2:
            left, right = parts[0].strip(), parts[1].strip()
            if re.fullmatch(STATUS_LITERAL_PAT, right):
                get_l = STD_GET_VAR_RE.fullmatch(left)
                return get_l.group(1) if get_l else None
            if re.fullmatch(STATUS_LITERAL_PAT, left):
                get_r = STD_GET_VAR_RE.fullmatch(right)
                return get_r.group(1) if get_r else None
    return None


def _extract_direct_checked_vars(expr: str) -> List[str]:
    vars_found: List[str] = []
    for or_part in _split_top_level(_strip_outer_parens(expr), "||"):
        for clause in _flatten_and_clauses(or_part):
            atom = _strip_outer_parens(clause)
            while atom.startswith("!"):
                atom = _strip_outer_parens(atom[1:])
            target = _unwrap_checked_target(atom)
            if target:
                vars_found.append(target)
    return vars_found


def _resolve_reporting_rhs(cleaned: str, pos: int, var: str, reporting: Set[str]) -> Optional[str]:
    rhs = _find_last_assignment_rhs(cleaned, pos, var)
    if not rhs:
        return None
    get_m = STD_GET_VAR_RE.fullmatch(rhs.strip())
    if get_m:
        rhs = _find_last_assignment_rhs(cleaned, pos, get_m.group(1))
    return _first_reporting_callee(rhs, reporting)


def _reporting_callee_in_expr(cleaned: str, pos: int, expr: str, reporting: Set[str]) -> Optional[str]:
    direct = sorted({m.group(1) for m in IDENT_CALL_RE.finditer(expr)} & reporting)
    if direct:
        return direct[0]
    for var in _extract_direct_checked_vars(expr):
        hit = _resolve_reporting_rhs(cleaned, pos, var, reporting)
        if hit:
            return hit
    return None


def _scan_macro_duplicates(
    rel: str, cleaned: str, reporting: Set[str], findings: List[Finding]
) -> None:
    for match in CHECK_COND_CALL_RE.finditer(cleaned):
        open_p = match.end() - 1
        close_p = _find_matching(cleaned, open_p, "(", ")")
        if close_p == -1:
            continue
        args = _split_top_level(cleaned[open_p + 1:close_p], ",")
        hit = _reporting_callee_in_expr(cleaned, match.start(), args[0], reporting) if args else None
        if hit:
            findings.append(
                Finding(
                    check="aclnn_duplicate_error_report",
                    path=rel,
                    line=_line_number(cleaned, match.start()),
                    message=(
                        f"`CHECK_COND` wraps `{hit}(...)` which already reports an error; "
                        "propagate via `CHECK_RET` or `OP_LOGE_WITHOUT_REPORT`."
                    ),
                )
            )
    for match in OP_CHECK_CALL_RE.finditer(cleaned):
        open_p = match.end() - 1
        close_p = _find_matching(cleaned, open_p, "(", ")")
        if close_p == -1:
            continue
        args = _split_top_level(cleaned[open_p + 1:close_p], ",")
        if len(args) < 2 or not BARE_OP_LOGE_RE.search(args[1]):
            continue
        hit = _reporting_callee_in_expr(cleaned, match.start(), args[0], reporting)
        if hit:
            findings.append(
                Finding(
                    check="aclnn_duplicate_error_report",
                    path=rel,
                    line=_line_number(cleaned, match.start()),
                    message=(
                        f"`OP_CHECK` wraps `{hit}(...)` with another `OP_LOGE`; "
                        "use `CHECK_RET` or `OP_LOGE_WITHOUT_REPORT` in the caller."
                    ),
                )
            )


def _scan_if_loge_duplicates(
    rel: str, cleaned: str, reporting: Set[str], findings: List[Finding]
) -> None:
    for if_start, cond, open_b, close_b in _find_enclosing_if_blocks(cleaned):
        callee = _match_failed_callee_in_cond(cleaned, if_start, cond, reporting)
        if not callee:
            continue
        top_body = _top_level_block_text(cleaned[open_b:close_b + 1])
        if BARE_OP_LOGE_RE.search(top_body):
            findings.append(
                Finding(
                    check="aclnn_duplicate_error_report",
                    path=rel,
                    line=_line_number(cleaned, if_start),
                    message=(
                        f"`if (...)` failure branch calls `OP_LOGE(...)` after `{callee}(...)` already reported "
                        "an error; use `OP_LOGE_WITHOUT_REPORT` or return the status directly."
                    ),
                )
            )


def check_aclnn_duplicate_error_report(op_dir: Path) -> List[Finding]:
    """Detect caller-side double error reporting across all op_api/*.cpp files."""
    api_dir = op_dir / "op_api"
    if not api_dir.is_dir():
        return []
    cleaned_files: List[Tuple[str, str]] = []
    entries: List[Tuple[Tuple[Optional[str], str], str, str]] = []
    local_names_by_file: Dict[str, Set[str]] = {}
    local_keys: Set[Tuple[Optional[str], str]] = set()
    for path in sorted(api_dir.rglob("*.cpp")):
        cleaned = strip_cpp_comments_and_strings(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        cleaned_files.append((rel, cleaned))
        g_funcs, l_funcs = _extract_scoped_functions(cleaned)
        local_names_by_file[rel] = set(l_funcs.keys())
        for name, body in g_funcs.items():
            entries.append(((None, name), rel, body))
        for name, body in l_funcs.items():
            local_keys.add((rel, name))
            entries.append(((rel, name), rel, body))
    reporting_keys = _find_scoped_reporting_functions(entries, local_keys)
    if not reporting_keys:
        return []
    global_reporting = {name for scope, name in reporting_keys if scope is None}
    findings: List[Finding] = []
    for rel, cleaned in cleaned_files:
        local_rep = {name for scope, name in reporting_keys if scope == rel}
        shadowed = local_names_by_file.get(rel, set()) - local_rep
        file_reporting = local_rep | (global_reporting - shadowed)
        if not file_reporting:
            continue
        _scan_macro_duplicates(rel, cleaned, file_reporting, findings)
        _scan_if_loge_duplicates(rel, cleaned, file_reporting, findings)
    return findings


def _merge_index_slot(target: Dict[int, Optional[str]], idx: int, name: Optional[str]) -> None:
    if name is None:
        target[idx] = None
    elif idx not in target:
        target[idx] = name
    elif target[idx] != name:
        target[idx] = None


def _collect_opdef_scope_inputs(
    scope: str,
    rel: str,
    full_text: str,
    base_offset: int,
    out: Dict[str, Tuple[Set[str], str, int]],
) -> Tuple[Dict[int, Optional[str]], Dict[int, Optional[str]]]:
    ordered_names: List[str] = []
    non_req_names: Set[str] = set()
    for match in OPDEF_INPUT_RE.finditer(scope):
        name = match.group(1)
        if name not in ordered_names:
            ordered_names.append(name)
        semi = scope.find(";", match.end())
        stmt = scope[match.start():semi if semi != -1 else len(scope)]
        if OPDEF_NON_REQUIRED_RE.search(stmt):
            non_req_names.add(name)
        dt_match = re.search(r"\.DataType\s*\(\s*\{([^}]*)\}\s*\)", stmt, re.DOTALL)
        if not dt_match:
            continue
        dtypes = set(DTYPE_TOKEN_RE.findall(dt_match.group(1)))
        if dtypes:
            prev = out.get(name)
            merged = (prev[0] | dtypes) if prev else dtypes
            out[name] = (merged, rel, _line_number(full_text, base_offset + match.start()))
    ir_map: Dict[int, Optional[str]] = {}
    inst_map: Dict[int, Optional[str]] = {}
    seen_non_required = False
    for ir_idx, name in enumerate(ordered_names):
        ir_map[ir_idx] = name
        if seen_non_required or name in non_req_names:
            inst_map[ir_idx] = None
            seen_non_required = True
        else:
            inst_map[ir_idx] = name
    return ir_map, inst_map


def _parse_opdef_inputs_and_flags(
    op_dir: Path,
) -> Tuple[
    Dict[str, Tuple[Set[str], str, int]],
    OpDefInputIndex,
    Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]],
]:
    inputs: Dict[str, Tuple[Set[str], str, int]] = {}
    flags: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]] = {}
    ir_merged: Dict[int, Optional[str]] = {}
    inst_merged: Dict[int, Optional[str]] = {}
    host_dir = op_dir / "op_host"
    if not host_dir.is_dir():
        return inputs, OpDefInputIndex({}, {}), flags
    for path in sorted(host_dir.rglob("*_def.cpp")):
        stripped = strip_cpp_comments_only(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        _collect_opdef_inputs(stripped, rel, inputs, ir_merged, inst_merged)
        _collect_opdef_soc_flags(stripped, rel, flags)
    index = OpDefInputIndex(
        ir_map={k: v for k, v in ir_merged.items() if v is not None},
        inst_map={k: v for k, v in inst_merged.items() if v is not None},
    )
    return inputs, index, flags


def _collect_opdef_inputs(
    stripped: str,
    rel: str,
    out: Dict[str, Tuple[Set[str], str, int]],
    ir_merged: Dict[int, Optional[str]],
    inst_merged: Dict[int, Optional[str]],
) -> None:
    scopes: List[Tuple[int, str]] = []
    for cls_match in OPDEF_CLASS_RE.finditer(stripped):
        open_b = cls_match.end() - 1
        close_b = _find_matching(stripped, open_b, "{", "}")
        if close_b != -1:
            scopes.append((open_b, stripped[open_b:close_b + 1]))
    if not scopes:
        scopes.append((0, stripped))
    for base_offset, scope in scopes:
        ir_map, inst_map = _collect_opdef_scope_inputs(scope, rel, stripped, base_offset, out)
        for idx, name in ir_map.items():
            _merge_index_slot(ir_merged, idx, name)
        for idx, name in inst_map.items():
            _merge_index_slot(inst_merged, idx, name)


def _bind_opdef_soc_flags(
    op_cls: str,
    body: str,
    cfg_flags: Dict[str, Dict[str, Tuple[bool, str, int]]],
    out: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]],
) -> None:
    bound_any = False
    for add_m in ADD_CONFIG_RE.finditer(body):
        soc = add_m.group(1).strip().lower()
        cfg_var = add_m.group(2)
        entries = cfg_flags.get(cfg_var, {}) if cfg_var else cfg_flags.get("__default__", {})
        for flag_name, meta in entries.items():
            out[(op_cls, soc, flag_name)] = meta
            bound_any = True
    if bound_any:
        return
    for entries in cfg_flags.values():
        for flag_name, meta in entries.items():
            out[(op_cls, None, flag_name)] = meta


def _collect_opdef_soc_flags(
    stripped: str, rel: str, out: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]]
) -> None:
    for cls_match in OPDEF_CLASS_RE.finditer(stripped):
        op_cls = cls_match.group(1)
        open_b = cls_match.end() - 1
        close_b = _find_matching(stripped, open_b, "{", "}")
        if close_b == -1:
            continue
        body = stripped[open_b:close_b + 1]
        cfg_flags = _extract_cfg_var_flags(body, open_b, stripped, rel)
        _bind_opdef_soc_flags(op_cls, body, cfg_flags, out)


def _extract_cfg_var_flags(
    body: str, base_offset: int, full_text: str, rel: str
) -> Dict[str, Dict[str, Tuple[bool, str, int]]]:
    cfg_vars = [m.group(1) for m in OPDEF_CFG_VAR_RE.finditer(body)]
    result: Dict[str, Dict[str, Tuple[bool, str, int]]] = {}
    for flag_m in OPDEF_FLAG_RE.finditer(body):
        stmt_start = max(body.rfind(";", 0, flag_m.start()), body.rfind("{", 0, flag_m.start())) + 1
        stmt = body[stmt_start:flag_m.end()]
        owner = "__default__"
        for var in cfg_vars:
            if re.search(rf"\b{re.escape(var)}\b", stmt):
                owner = var
                break
        line = _line_number(full_text, base_offset + flag_m.start())
        result.setdefault(owner, {})[flag_m.group(1)] = (flag_m.group(2) == "true", rel, line)
    return result


def _parse_reg_op_explicit_inputs(op_dir: Path) -> Dict[str, Tuple[Set[str], str, int]]:
    reg_inputs: Dict[str, Tuple[Set[str], str, int]] = {}
    graph_dir = op_dir / "op_graph"
    if not graph_dir.is_dir():
        return reg_inputs
    for path in sorted(graph_dir.rglob("*_proto.h")):
        stripped = strip_cpp_comments_only(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        for match in REG_OP_INPUT_RE.finditer(stripped):
            open_p = stripped.find("(", match.start())
            close_p = _find_matching(stripped, open_p, "(", ")")
            if close_p == -1:
                continue
            body = stripped[match.end():close_p]
            tt_match = TENSOR_TYPE_LIST_RE.search(body)
            if not tt_match:
                continue
            dtypes = set(DTYPE_TOKEN_RE.findall(tt_match.group(1)))
            if dtypes:
                reg_inputs[match.group(1)] = (dtypes, rel, _line_number(stripped, match.start()))
    return reg_inputs


def _extract_opdef_port_kinds(scope: str, pattern: re.Pattern) -> Dict[str, str]:
    ports: Dict[str, str] = {}
    for match in pattern.finditer(scope):
        name = match.group(1)
        semi = scope.find(";", match.end())
        stmt = scope[match.start():semi if semi != -1 else len(scope)]
        kind_m = OPDEF_PARAM_TYPE_RE.search(stmt)
        if kind_m:
            ports[name] = kind_m.group(1)
        else:
            ports.setdefault(name, "REQUIRED")
    return ports


def _parse_opdef_port_schemas(op_dir: Path) -> Dict[str, Tuple[Dict[str, str], Dict[str, str], str, int]]:
    schemas: Dict[str, Tuple[Dict[str, str], Dict[str, str], str, int]] = {}
    host_dir = op_dir / "op_host"
    if not host_dir.is_dir():
        return schemas
    for path in sorted(host_dir.rglob("*_def.cpp")):
        stripped = strip_cpp_comments_only(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        for cls_m in OPDEF_CLASS_RE.finditer(stripped):
            open_b = cls_m.end() - 1
            close_b = _find_matching(stripped, open_b, "{", "}")
            if close_b == -1:
                continue
            scope = stripped[open_b:close_b + 1]
            in_ports = _extract_opdef_port_kinds(scope, OPDEF_INPUT_RE)
            out_ports = _extract_opdef_port_kinds(scope, OPDEF_OUTPUT_RE)
            schemas[cls_m.group(1)] = (in_ports, out_ports, rel, _line_number(stripped, cls_m.start()))
    return schemas


def _extract_reg_op_ports(
    block_body: str, kind_map: Dict[str, Tuple[str, str]]
) -> Tuple[Dict[str, str], Dict[str, str]]:
    in_ports: Dict[str, str] = {}
    out_ports: Dict[str, str] = {}
    for port_m in REG_OP_PORT_RE.finditer(block_body):
        mapped = kind_map.get(port_m.group(1))
        if mapped is None:
            continue
        side, kind = mapped
        target = in_ports if side == "in" else out_ports
        target[port_m.group(2)] = kind
    return in_ports, out_ports


def _parse_reg_op_port_schemas(op_dir: Path) -> Dict[str, Tuple[Dict[str, str], Dict[str, str], str, int]]:
    schemas: Dict[str, Tuple[Dict[str, str], Dict[str, str], str, int]] = {}
    graph_dir = op_dir / "op_graph"
    if not graph_dir.is_dir():
        return schemas
    kind_map = {
        "INPUT": ("in", "REQUIRED"),
        "OPTIONAL_INPUT": ("in", "OPTIONAL"),
        "DYNAMIC_INPUT": ("in", "DYNAMIC"),
        "OUTPUT": ("out", "REQUIRED"),
        "OPTIONAL_OUTPUT": ("out", "OPTIONAL"),
        "DYNAMIC_OUTPUT": ("out", "DYNAMIC"),
    }
    for path in sorted(graph_dir.rglob("*_proto.h")):
        stripped = strip_cpp_comments_only(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        for blk_m in REG_OP_BLOCK_RE.finditer(stripped):
            in_ports, out_ports = _extract_reg_op_ports(blk_m.group(2), kind_map)
            schemas[blk_m.group(1)] = (in_ports, out_ports, rel, _line_number(stripped, blk_m.start()))
    return schemas


def _format_port_map(ports: Dict[str, str]) -> str:
    return ", ".join(f"{name}({kind})" for name, kind in sorted(ports.items()))


def check_opdef_reg_op_port_mismatch(op_dir: Path) -> List[Finding]:
    """Verify matched OpDef and REG_OP declarations use identical input and output port names and kinds."""
    opdef_schemas = _parse_opdef_port_schemas(op_dir)
    reg_schemas = _parse_reg_op_port_schemas(op_dir)
    findings: List[Finding] = []
    for op_name, (op_in, op_out, def_rel, def_line) in sorted(opdef_schemas.items()):
        reg_entry = reg_schemas.get(op_name)
        if reg_entry is None:
            continue
        reg_in, reg_out, reg_rel, reg_line = reg_entry
        if op_in == reg_in and op_out == reg_out:
            continue
        findings.append(
            Finding(
                check="opdef_reg_op_port_mismatch",
                path=reg_rel,
                line=reg_line,
                message=(
                    f"REG_OP({op_name}) ports [in: {_format_port_map(reg_in)}; out: {_format_port_map(reg_out)}] "
                    f"do not match OpDef at {def_rel}:{def_line} "
                    f"[in: {_format_port_map(op_in)}; out: {_format_port_map(op_out)}]; "
                    "synchronize OpDef and op_graph/*_proto.h port names and param types."
                ),
            )
        )
    return findings


def _collect_tiling_parse_bindings(host_dir: Path) -> Set[str]:
    bound: Set[str] = set()
    for path in sorted(host_dir.rglob("*")):
        if path.suffix not in {".cpp", ".cc", ".h", ".hpp"} or not path.is_file():
            continue
        cleaned = strip_cpp_comments_and_strings(path.read_text(encoding="utf-8", errors="ignore"))
        bound.update(m.group(1) for m in TILING_PARSE_BIND_RE.finditer(cleaned))
    return bound


def _extract_host_functions(cleaned: str) -> List[Tuple[str, str, int, str]]:
    funcs: List[Tuple[str, str, int, str]] = []
    for match in FUNC_DEF_RE.finditer(cleaned):
        name = match.group(2)
        if name in CONTROL_KEYWORDS:
            continue
        open_b = match.end() - 1
        close_b = _find_matching(cleaned, open_b, "{", "}")
        if close_b != -1:
            funcs.append((name, match.group(3), open_b, cleaned[open_b:close_b + 1]))
    return funcs


def _compile_info_vars_in_body(body: str, seed_vars: Set[str]) -> Set[str]:
    info_vars = set(seed_vars)
    info_vars.update(m.group(1) for m in COMPILE_INFO_GET_RE.finditer(body))
    if not info_vars:
        return info_vars
    alt = "|".join(re.escape(v) for v in sorted(info_vars))
    alias_re = re.compile(rf"\b([A-Za-z_]\w*)\s*=(?!=)\s*\*?\s*(?:{alt})\b(?!\s*(?:->|\.))")
    for match in alias_re.finditer(body):
        info_vars.add(match.group(1))
    return info_vars


def _find_platform_pinning_lines(full_text: str, body_offset: int, body: str, info_vars: Set[str]) -> List[int]:
    if not info_vars:
        return []
    alt = "|".join(re.escape(v) for v in sorted(info_vars))
    direct_write_re = re.compile(rf"\b(?:{alt})\s*(?:->|\.)\s*[A-Za-z_]\w*\s*=(?!=)\s*([^;]+)")
    local_scalar_re = re.compile(r"\b([A-Za-z_]\w*)\s*=\s*[^;{}]*?\b(?:GetCoreNumAiv|GetCoreNumAic)\s*\(")
    local_vars: Set[str] = set()
    pin_lines: List[int] = []
    pos = 0
    for stmt in body.split(";"):
        stmt_off = body_offset + pos
        pos += len(stmt) + 1
        mem_m = PLATFORM_MEM_QUERY_RE.search(stmt)
        if mem_m:
            target = mem_m.group(1).strip()
            root = re.split(r"\s*(?:->|\.)\s*", target, maxsplit=1)[0]
            if root in info_vars:
                pin_lines.append(_line_number(full_text, stmt_off + mem_m.start()))
                continue
            local_vars.add(root)
        w_m = direct_write_re.search(stmt)
        if w_m:
            rhs = w_m.group(1)
            uses_local = any(re.search(rf"\b{re.escape(v)}\b", rhs) for v in local_vars)
            if PLATFORM_SCALAR_QUERY_RE.search(rhs) or uses_local:
                pin_lines.append(_line_number(full_text, stmt_off + w_m.start()))
                continue
        loc_m = local_scalar_re.search(stmt)
        if loc_m:
            local_vars.add(loc_m.group(1))
    return pin_lines


def _extract_helper_info_seeds(
    call_args: Sequence[str], param_items: Sequence[str], info_vars: Set[str]
) -> Set[str]:
    seeds: Set[str] = set()
    for arg, param in zip(call_args, param_items):
        if not any(re.search(rf"\b{re.escape(v)}\b", arg) for v in info_vars):
            continue
        p_tokens = re.findall(r"[A-Za-z_]\w*", param)
        if p_tokens:
            seeds.add(p_tokens[-1])
    return seeds


def _helper_param_for_compile_info(
    body: str, info_vars: Set[str], funcs_by_name: Dict[str, Tuple[str, int, str]]
) -> List[Tuple[int, str, Set[str]]]:
    delegated: List[Tuple[int, str, Set[str]]] = []
    if not info_vars:
        return delegated
    for call_m in IDENT_CALL_RE.finditer(body):
        func_entry = funcs_by_name.get(call_m.group(1))
        if func_entry is None:
            continue
        close_p = _find_matching(body, call_m.end() - 1, "(", ")")
        if close_p == -1:
            continue
        call_args = _split_top_level(body[call_m.end():close_p], ",")
        params_str, h_off, h_body = func_entry
        param_items = _split_top_level(params_str, ",")
        seeds = _extract_helper_info_seeds(call_args, param_items, info_vars)
        if seeds:
            delegated.append((h_off, h_body, seeds))
    return delegated


def _record_tiling_parse_findings(
    cleaned: str,
    rel: str,
    fn_name: str,
    targets: Sequence[Tuple[int, str, Set[str]]],
    seen_lines: Set[int],
) -> List[Finding]:
    found: List[Finding] = []
    for t_off, t_body, t_vars in targets:
        for ln in _find_platform_pinning_lines(cleaned, t_off, t_body, t_vars):
            if ln in seen_lines:
                continue
            seen_lines.add(ln)
            found.append(
                Finding(
                    check="tiling_parse_platform_pinning",
                    path=rel,
                    line=ln,
                    message=(
                        f"`{fn_name}` pins runtime platform core/UB parameter into CompileInfo at compile time; "
                        "query `context->GetPlatformInfo()` directly inside runtime Tiling instead."
                    ),
                )
            )
    return found


def check_tiling_parse_platform_pinning(op_dir: Path) -> List[Finding]:
    """Flag TilingParse callbacks that cache runtime platform core count or UB size into CompileInfo."""
    host_dir = op_dir / "op_host"
    if not host_dir.is_dir():
        return []
    bound_parse_fns = _collect_tiling_parse_bindings(host_dir)
    findings: List[Finding] = []
    for path in sorted(host_dir.rglob("*")):
        if path.suffix not in {".cpp", ".cc", ".h", ".hpp"} or not path.is_file():
            continue
        cleaned = strip_cpp_comments_and_strings(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        funcs = _extract_host_functions(cleaned)
        funcs_by_name = {name: (params, off, body) for name, params, off, body in funcs}
        seen_lines: Set[int] = set()
        for name, params, off, body in funcs:
            is_parse_fn = name in bound_parse_fns or "TilingParseContext" in params
            if not is_parse_fn and TILING_PARSE_NAME_RE.match(name) and "TilingContext" not in params:
                is_parse_fn = True
            if not is_parse_fn:
                continue
            info_vars = _compile_info_vars_in_body(body, set())
            targets = [(off, body, info_vars)] + _helper_param_for_compile_info(body, info_vars, funcs_by_name)
            findings.extend(_record_tiling_parse_findings(cleaned, rel, name, targets, seen_lines))
    return findings


def _is_mixed_unknown_rank_cond(cond: str, unk_vars: Set[str]) -> bool:
    if re.search(r"!\s*\([^()]*&&[^()]*\)", cond):
        return True
    if not unk_vars:
        return False
    alt = "|".join(re.escape(v) for v in sorted(unk_vars))
    if re.search(rf"\b(?:{alt})\s*(?:!=|\^)\s*(?:{alt})\b", cond):
        return True
    pos_hit = re.search(rf"(?<![!\w])(?:{alt})\b", cond)
    neg_hit = re.search(rf"!\s*(?:{alt})\b", cond)
    return bool("&&" in cond and pos_hit and neg_hit)


def _cond_rejects_unknown_rank(cond: str, invert: bool, unk_vars: Set[str]) -> bool:
    if _is_mixed_unknown_rank_cond(cond, unk_vars):
        return False
    if invert:
        if re.search(r"!\s*(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\(", cond):
            return True
        return any(re.search(rf"!\s*\b{re.escape(v)}\b", cond) for v in unk_vars)
    if UNKNOWN_RANK_CALL_RE.search(cond) or UNKNOWN_RANK_DIM_CMP_RE.search(cond):
        return not re.search(r"!\s*(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\(", cond)
    if "UNKNOWN_DIM_NUM" in cond and "==" in cond:
        return True
    for var in unk_vars:
        if re.search(rf"(?<![!\w]){re.escape(var)}\b", cond):
            return True
    return False


def _collect_infershape_entries(cleaned: str, bound_fns: Set[str]) -> List[Tuple[str, int, str]]:
    entries: List[Tuple[str, int, str]] = []
    for match in FUNC_DEF_RE.finditer(cleaned):
        ret_type, name, params = match.group(1), match.group(2), match.group(3)
        if name in CONTROL_KEYWORDS or "InferDataType" in name:
            continue
        if re.search(r"\b(?:bool|void|string)\b", ret_type):
            continue
        is_entry = name in bound_fns or "InferShapeContext" in params
        if not is_entry and "InferShape" not in name:
            continue
        open_b = match.end() - 1
        close_b = _find_matching(cleaned, open_b, "{", "}")
        if close_b != -1:
            entries.append((name, open_b, cleaned[open_b:close_b + 1]))
    for match in INFERSHAPE_MACRO_RE.finditer(cleaned):
        open_b = match.end() - 1
        close_b = _find_matching(cleaned, open_b, "{", "}")
        if close_b != -1:
            entries.append(("IMPLEMT_INFERFUNC", open_b, cleaned[open_b:close_b + 1]))
    return entries


def _cond_guards_unknown_rank_inline(cond: str, invert: bool, unk_vars: Set[str]) -> bool:
    if invert:
        if re.search(r"(?<![!\w])(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\([^)]*\)\s*\|\|", cond):
            return True
        if re.search(r"\|\|\s*(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\(", cond):
            return True
        return any(
            re.search(rf"(?<![!\w]){re.escape(v)}\s*\|\||\|\|\s*{re.escape(v)}\b", cond) for v in unk_vars
        )
    if re.search(r"!\s*(?:IsUnknownRank\w*|IsUnknownDimNum)\s*\(", cond) and "&&" in cond:
        return True
    if "&&" in cond and any(re.search(rf"!\s*{re.escape(v)}\b", cond) for v in unk_vars):
        return True
    return False


def _has_prior_unknown_rank_guard(body: str, cond_pos: int) -> bool:
    prefix = body[:cond_pos]
    return bool(UNKNOWN_RANK_TOKEN_RE.search(prefix) or UNKNOWN_RANK_DIM_CMP_RE.search(prefix))


def _scan_infershape_file_dynamic_rank(
    op_dir: Path,
    path: Path,
    flag_info: Tuple[str, str, int],
) -> List[Finding]:
    op_cls, def_rel, def_line = flag_info
    cleaned = strip_cpp_comments_and_strings(path.read_text(encoding="utf-8", errors="ignore"))
    rel = _rel_path(op_dir, path)
    bound_fns = {m.group(1) for m in INFERSHAPE_BIND_RE.finditer(cleaned)}
    findings: List[Finding] = []
    for fn_name, body_off, body in _collect_infershape_entries(cleaned, bound_fns):
        unk_vars = {m.group(1) for m in UNKNOWN_RANK_BOOL_DECL_RE.finditer(body)}
        for cond_pos, cond_text, invert in _extract_rejection_conditions(body):
            explicit_rej = _cond_rejects_unknown_rank(cond_text, invert, unk_vars)
            fixed_pat = FIXED_DIM_NUM_EQ_RE if invert else FIXED_DIM_NUM_NE_RE
            guarded = _has_prior_unknown_rank_guard(body, cond_pos) or _cond_guards_unknown_rank_inline(
                cond_text, invert, unk_vars
            )
            if not (explicit_rej or (bool(fixed_pat.search(cond_text)) and not guarded)):
                continue
            findings.append(
                Finding(
                    check="dynamic_rank_infershape_mismatch",
                    path=rel,
                    line=_line_number(cleaned, body_off + cond_pos),
                    message=(
                        f"`{fn_name}` rejects unknown rank (-2) while OpDef `{op_cls}` sets "
                        f"`DynamicRankSupportFlag(true)` at {def_rel}:{def_line}; propagate unknown rank "
                        "or set `DynamicRankSupportFlag(false)` consistently."
                    ),
                )
            )
    return findings


def check_dynamic_rank_infershape_mismatch(
    op_dir: Path,
    opdef_flags: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]],
) -> List[Finding]:
    """Flag InferShape functions that reject unknown rank while OpDef sets DynamicRankSupportFlag true."""
    flag_meta = [
        (cls, rel, ln)
        for (cls, _, flag_name), (val, rel, ln) in sorted(opdef_flags.items(), key=lambda kv: kv[0][0])
        if flag_name == "DynamicRankSupportFlag" and val
    ]
    if not flag_meta:
        return []
    targets: List[Path] = []
    for subdir, pattern in (
        ("op_host", "*infershape*.cpp"),
        ("op_host", "*infer_shape*.cpp"),
        ("op_graph", "*infer*.cpp"),
    ):
        base = op_dir / subdir
        if base.is_dir():
            targets.extend(sorted(base.rglob(pattern)))
    findings: List[Finding] = []
    for path in list(dict.fromkeys(targets)):
        findings.extend(_scan_infershape_file_dynamic_rank(op_dir, path, flag_meta[0]))
    return findings


def check_opdef_proto_and_host_dtypes(
    op_dir: Path,
    opdef_inputs: Dict[str, Tuple[Set[str], str, int]],
    input_index: OpDefInputIndex,
) -> List[Finding]:
    """Verify OpDef input dtypes are covered by explicit REG_OP lists and not single-dtype rejected in Host."""
    findings: List[Finding] = []
    reg_inputs = _parse_reg_op_explicit_inputs(op_dir)
    for name, (opdef_dts, _, _) in sorted(opdef_inputs.items()):
        if name not in reg_inputs:
            continue
        reg_dts, reg_rel, reg_line = reg_inputs[name]
        missing = sorted(opdef_dts - reg_dts)
        if missing:
            findings.append(
                Finding(
                    check="opdef_proto_dtype_mismatch",
                    path=reg_rel,
                    line=reg_line,
                    message=(
                        f"OpDef declares input `{name}` dtypes {sorted(opdef_dts)}, but REG_OP explicit "
                        f"TensorType list omits {missing}; synchronize OpDef, REG_OP, and Host validation."
                    ),
                )
            )
    multi_dt_inputs = {n: dts for n, (dts, _, _) in opdef_inputs.items() if len(dts) >= 2}
    if multi_dt_inputs:
        _check_host_single_dtype_rejections(op_dir, multi_dt_inputs, input_index, findings)
    return findings


def _if_top_level_body(cleaned: str, after_paren: int) -> str:
    tail = cleaned[after_paren:].lstrip()
    if tail.startswith("{"):
        open_b = cleaned.find("{", after_paren)
        close_b = _find_matching(cleaned, open_b, "{", "}")
        return _top_level_block_text(cleaned[open_b:close_b + 1]) if close_b != -1 else ""
    semi = cleaned.find(";", after_paren)
    return cleaned[after_paren:semi + 1] if semi != -1 else tail


def _extract_rejection_conditions(cleaned: str) -> List[Tuple[int, str, bool]]:
    """Extract (start_pos, cond_text, invert) for braced/unbraced `if` and `OP_CHECK[_IF]` rejections."""
    conds: List[Tuple[int, str, bool]] = []
    for match in IF_CALL_RE.finditer(cleaned):
        open_p = match.end() - 1
        close_p = _find_matching(cleaned, open_p, "(", ")")
        if close_p != -1 and REJECT_EXIT_RE.search(_if_top_level_body(cleaned, close_p + 1)):
            conds.append((match.start(), cleaned[open_p + 1:close_p], False))
    for match in OP_CHECK_CALL_RE.finditer(cleaned):
        macro = match.group(1)
        if macro not in {"OP_CHECK_IF", "OP_CHECK"}:
            continue
        open_p = match.end() - 1
        close_p = _find_matching(cleaned, open_p, "(", ")")
        if close_p == -1:
            continue
        args = _split_top_level(cleaned[open_p + 1:close_p], ",")
        if len(args) >= 2 and REJECT_EXIT_RE.search(",".join(args[1:])):
            conds.append((match.start(), args[0], macro == "OP_CHECK"))
    return conds


def _check_host_single_dtype_rejections(
    op_dir: Path,
    multi_dt_inputs: Dict[str, Set[str]],
    input_index: OpDefInputIndex,
    findings: List[Finding],
) -> None:
    host_dir = op_dir / "op_host"
    if not host_dir.is_dir():
        return
    for path in sorted(host_dir.rglob("*.cpp")):
        if path.name.endswith("_def.cpp"):
            continue
        cleaned = strip_cpp_comments_and_strings(path.read_text(encoding="utf-8", errors="ignore"))
        rel = _rel_path(op_dir, path)
        for cond_pos, cond_text, invert in _extract_rejection_conditions(cleaned):
            _check_rejection_cond_dtypes(
                (rel, cleaned, cond_pos, cond_text, invert), multi_dt_inputs, input_index, findings
            )


def _strip_outer_parens(expr: str) -> str:
    cur = expr.strip()
    while cur.startswith("(") and cur.endswith(")") and _find_matching(cur, 0, "(", ")") == len(cur) - 1:
        cur = cur[1:-1].strip()
    return cur


def _flatten_logical_clauses(expr: str, sep: str) -> List[str]:
    stripped = _strip_outer_parens(expr)
    parts = _split_top_level(stripped, sep)
    if len(parts) == 1:
        return [stripped]
    result: List[str] = []
    for part in parts:
        result.extend(_flatten_logical_clauses(part, sep))
    return result


def _flatten_and_clauses(expr: str) -> List[str]:
    return _flatten_logical_clauses(expr, "&&")


def _parse_dtype_cmp_clause(clause: str, invert: bool) -> Optional[Tuple[str, str, str]]:
    """Parse one single-dtype comparison clause into variable key, accessor, and dtype token."""
    single_re = SINGLE_DTYPE_EQ_RE if invert else SINGLE_DTYPE_NE_RE
    inline_re = INLINE_INPUT_DTYPE_EQ_RE if invert else INLINE_INPUT_DTYPE_NE_RE
    local_re = LOCAL_DTYPE_EQ_RE if invert else LOCAL_DTYPE_NE_RE
    match = single_re.fullmatch(clause)
    if match:
        if match.group(1):
            return (match.group(1), match.group(2), match.group(3))
        return (match.group(5), match.group(6), match.group(4))
    inline_m = inline_re.fullmatch(clause)
    if inline_m:
        if inline_m.group(1):
            return (f"__inline__:{inline_m.group(1)}:{inline_m.group(2)}", inline_m.group(3), inline_m.group(4))
        return (f"__inline__:{inline_m.group(6)}:{inline_m.group(7)}", inline_m.group(8), inline_m.group(5))
    local_m = local_re.fullmatch(clause)
    if local_m:
        var = local_m.group(1) or local_m.group(4)
        dt = local_m.group(2) or local_m.group(3)
        return (f"__dtvar__:{var}", "", dt)
    return None


def _collect_pure_dtype_branch(branch: str, invert: bool = False) -> Dict[str, Tuple[str, Set[str]]]:
    clauses = _flatten_logical_clauses(branch, "||" if invert else "&&")
    per_var: Dict[str, Tuple[str, Set[str]]] = {}
    for clause in clauses:
        parsed = _parse_dtype_cmp_clause(clause, invert)
        if parsed is None:
            return {}
        key, accessor, dt = parsed
        _, dts = per_var.setdefault(key, (accessor, set()))
        dts.add(dt)
    return per_var if len(per_var) == 1 else {}


def _lookup_getter_input(getter: str, idx: int, input_index: OpDefInputIndex) -> Optional[str]:
    if getter.startswith(("GetOptional", "GetRequired", "GetDynamic")):
        return input_index.ir_map.get(idx)
    return input_index.inst_map.get(idx)


def _resolve_var_to_input(
    cleaned: str,
    cond_pos: int,
    var_key: str,
    multi_dt_inputs: Dict[str, Set[str]],
    input_index: OpDefInputIndex,
) -> Tuple[Optional[str], bool]:
    """Return (input_name_or_None, is_reliable_index_binding)."""
    if var_key.startswith("__dtvar__:"):
        rhs, assign_pos = _find_last_assignment(cleaned, cond_pos, var_key.split(":", 1)[1])
        if not rhs or OUTPUT_GETTER_RE.search(rhs):
            return None, False
        inline_m = RHS_INLINE_GET_DTYPE_RE.fullmatch(rhs)
        if inline_m:
            mapped = _lookup_getter_input(inline_m.group(1), int(inline_m.group(2)), input_index)
            return (mapped, True) if mapped in multi_dt_inputs else (None, False)
        desc_m = RHS_VAR_GET_DTYPE_RE.fullmatch(rhs)
        if desc_m:
            return _resolve_var_to_input(cleaned, assign_pos, desc_m.group(1), multi_dt_inputs, input_index)
        return None, False
    if var_key.startswith("__inline__:"):
        _, getter, idx_str = var_key.split(":", 2)
        mapped = _lookup_getter_input(getter, int(idx_str), input_index)
        return (mapped, True) if mapped in multi_dt_inputs else (None, False)
    rhs, _ = _find_last_assignment(cleaned, cond_pos, var_key)
    if rhs:
        if OUTPUT_GETTER_RE.search(rhs):
            return None, False
        getter_m = INPUT_GETTER_RE.search(rhs)
        if getter_m:
            mapped = _lookup_getter_input(getter_m.group(1), int(getter_m.group(2)), input_index)
            if mapped is not None:
                return (mapped, True) if mapped in multi_dt_inputs else (None, False)
    return _match_var_to_input(var_key, multi_dt_inputs), False


def _split_rejection_branches(cond_text: str, invert: bool) -> List[str]:
    stripped = _strip_outer_parens(cond_text)
    if not invert:
        return _split_top_level(stripped, "||")
    if len(_split_top_level(stripped, "||")) > 1:
        return [stripped]
    return _split_top_level(stripped, "&&")


def _check_rejection_cond_dtypes(
    ctx: Tuple[str, str, int, str, bool],
    multi_dt_inputs: Dict[str, Set[str]],
    input_index: OpDefInputIndex,
    findings: List[Finding],
) -> None:
    rel, cleaned, cond_pos, cond_text, invert = ctx
    line = _line_number(cleaned, cond_pos)
    op_txt = "==" if invert else "!="
    for raw_branch in _split_rejection_branches(cond_text, invert):
        per_var = _collect_pure_dtype_branch(raw_branch, invert=invert)
        for var_key, (accessor, checked_dts) in sorted(per_var.items()):
            inp_name, reliable = _resolve_var_to_input(
                cleaned, cond_pos, var_key, multi_dt_inputs, input_index
            )
            if not inp_name or (not reliable and not (checked_dts & multi_dt_inputs[inp_name])):
                continue
            uncovered = sorted(multi_dt_inputs[inp_name] - checked_dts)
            if uncovered:
                label = var_key.split(":", 1)[1] if var_key.startswith(("__inline__:", "__dtvar__:")) else var_key
                suffix = f"{accessor}GetDataType()" if accessor else ""
                findings.append(
                    Finding(
                        check="host_single_dtype_rejection",
                        path=rel,
                        line=line,
                        message=(
                            f"`{label}{suffix} {op_txt} ...` rejects OpDef-declared dtype(s) "
                            f"{uncovered} for input `{inp_name}`."
                        ),
                    )
                )


def _match_var_to_input(var_name: str, multi_dt_inputs: Dict[str, Set[str]]) -> Optional[str]:
    lower = var_name.lower()
    for inp_name in sorted(multi_dt_inputs.keys(), key=len, reverse=True):
        key = inp_name.lower()
        if lower == key or lower.startswith(f"{key}desc") or lower.startswith(f"{key}_desc"):
            return inp_name
    return None


def check_ops_info_capability_patch(
    op_dir: Path,
    opdef_flags: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]],
    vendor_dir: Optional[Path],
) -> List[Finding]:
    """Detect post-build ops-info JSON patching and OpDef-vs-installed ops-info flag contradictions."""
    findings: List[Finding] = []
    mutating_scripts = _scan_script_ops_info_patches(op_dir, findings)
    _scan_cmake_ops_info_patches(op_dir, mutating_scripts, findings)
    if vendor_dir is not None and opdef_flags:
        _check_vendor_ops_info_flags(vendor_dir, opdef_flags, findings)
    return findings


def _references_mutating_script(text: str, mutating_scripts: Set[str]) -> bool:
    for script in mutating_scripts:
        if re.search(rf"(?<![\w.-]){re.escape(script)}(?![\w.-])", text):
            return True
    return False


def _strip_hash_comment(line: str) -> str:
    quote: Optional[str] = None
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "#":
            return line[:idx]
    return line


def _split_shell_commands(code: str) -> List[str]:
    parts: List[str] = []
    start = 0
    quote: Optional[str] = None
    escaped = False
    idx = 0
    while idx < len(code):
        ch = code[idx]
        if escaped:
            escaped = False
            idx += 1
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            idx += 1
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            idx += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            idx += 1
            continue
        if code[idx:idx + 2] in ("&&", "||"):
            parts.append(code[start:idx])
            idx += 2
            start = idx
            continue
        if ch in (";", "|"):
            parts.append(code[start:idx])
            start = idx + 1
        idx += 1
    parts.append(code[start:])
    return parts


def _targets_ops_info(token: str, info_vars: Set[str]) -> bool:
    clean = token.strip().strip("'\"")
    if OPS_INFO_PATCH_RE.search(clean):
        return True
    return any(
        re.search(rf"\$(?:{re.escape(var)}\b|\{{{re.escape(var)}\}})", clean) for var in info_vars
    )


def _inline_python_mutates_ops_info(seg: str, info_vars: Set[str]) -> bool:
    code_m = PY_INLINE_CODE_RE.search(seg)
    if not code_m:
        return False
    raw = code_m.group(1) if code_m.group(1) is not None else code_m.group(2)
    code = raw.replace('\\"', '"').replace("\\'", "'")
    if _find_python_mutation_line(code) is not None:
        return True
    for target_m in PY_OPEN_WRITE_TARGET_RE.finditer(code):
        target = target_m.group(1) or target_m.group(2)
        if _targets_ops_info(target, info_vars):
            return True
        if "sys.argv" in target and _targets_ops_info(seg, info_vars):
            return True
    return False


def _shell_python_mutates_ops_info(seg: str, info_vars: Set[str], mutating_scripts: Set[str]) -> bool:
    if not re.search(r"\bpython3?\b", seg):
        return False
    if _references_mutating_script(seg, mutating_scripts):
        return True
    return _inline_python_mutates_ops_info(seg, info_vars)


def _shell_dest_mutates_ops_info(seg: str, info_vars: Set[str]) -> bool:
    for redir_m in SH_REDIRECT_TARGET_RE.finditer(seg):
        if _targets_ops_info(redir_m.group(1), info_vars):
            return True
    tee_m = re.search(r"\btee\b(.*)", seg)
    if tee_m:
        cleaned_tee = SH_REDIR_STRIP_RE.sub(" ", tee_m.group(1))
        if any(_targets_ops_info(tok, info_vars) for tok in cleaned_tee.split() if not tok.startswith("-")):
            return True
    mv_m = re.search(r"\b(?:mv|cp)\b(.*)", seg)
    if mv_m:
        cleaned_mv = SH_REDIR_STRIP_RE.sub(" ", mv_m.group(1))
        args = [tok for tok in cleaned_mv.split() if not tok.startswith("-")]
        return len(args) >= 2 and _targets_ops_info(args[-1], info_vars)
    return False


def _shell_segment_mutates_ops_info(seg: str, info_vars: Set[str], mutating_scripts: Set[str]) -> bool:
    sub_m = SH_SUBSHELL_RE.search(seg)
    if sub_m:
        raw_sub = sub_m.group(1) if sub_m.group(1) is not None else sub_m.group(2)
        inner = raw_sub.replace('\\"', '"').replace("\\'", "'")
        return any(
            _shell_segment_mutates_ops_info(part, info_vars, mutating_scripts)
            for part in _split_shell_commands(inner)
        )
    if _shell_dest_mutates_ops_info(seg, info_vars):
        return True
    if SH_INPLACE_RE.search(seg) and _targets_ops_info(seg, info_vars):
        return True
    return _shell_python_mutates_ops_info(seg, info_vars, mutating_scripts)


def _cmake_file_write_targets_ops_info(body: str, info_vars: Set[str]) -> bool:
    """Check whether `file(WRITE|APPEND|GENERATE|CONFIGURE ...)` targets an ops-info path."""
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|\S+', body)
    if len(tokens) < 2:
        return False
    mode = tokens[0].upper()
    if mode in {"WRITE", "APPEND", "CONFIGURE"}:
        return _targets_ops_info(tokens[1], info_vars)
    if mode == "GENERATE":
        for idx, tok in enumerate(tokens[1:-1], 1):
            if tok.upper() == "OUTPUT":
                return _targets_ops_info(tokens[idx + 1], info_vars)
    return False


def _update_cmake_info_vars(body: str, info_vars: Set[str]) -> None:
    tokens = body.split()
    if not tokens or not re.fullmatch(r"[A-Za-z_]\w*", tokens[0]):
        return
    var = tokens[0]
    if len(tokens) >= 2 and _targets_ops_info(" ".join(tokens[1:]), info_vars):
        info_vars.add(var)
    else:
        info_vars.discard(var)


def _cmake_body_mutates_ops_info(
    cmd: str, body: str, info_vars: Set[str], mutating_scripts: Set[str]
) -> bool:
    if cmd == "file":
        return bool(CMAKE_FILE_WRITE_RE.match(body) and _cmake_file_write_targets_ops_info(body, info_vars))
    if cmd == "string":
        return False
    if cmd == "install":
        if not re.match(r"^\s*CODE\b", body, re.IGNORECASE):
            return False
        if CMAKE_CODE_WRITE_RE.search(body):
            return True
    if _references_mutating_script(body, mutating_scripts):
        return True
    return any(
        _shell_segment_mutates_ops_info(seg, info_vars, mutating_scripts)
        for seg in _split_shell_commands(body)
    )


def _scan_cmake_ops_info_patches(
    op_dir: Path, mutating_scripts: Set[str], findings: List[Finding]
) -> None:
    cmake_files = list(_iter_pruned_files(op_dir, names={"CMakeLists.txt"}))
    cmake_files.extend(_iter_pruned_files(op_dir, suffixes=(".cmake",)))
    cmake_cmds = ("install", "execute_process", "file", "add_custom_command", "add_custom_target")
    for path in sorted(set(cmake_files)):
        text = path.read_text(encoding="utf-8", errors="ignore")
        no_comments = "\n".join(_strip_hash_comment(line) for line in text.splitlines())
        info_vars: Set[str] = set()
        rel = _rel_path(op_dir, path)
        for cmd_m in CMAKE_CMD_RE.finditer(no_comments):
            open_p = cmd_m.end() - 1
            close_p = _find_matching(no_comments, open_p, "(", ")")
            if close_p == -1:
                continue
            body = no_comments[open_p + 1:close_p]
            cmd = cmd_m.group(1).lower()
            if cmd == "set":
                _update_cmake_info_vars(body, info_vars)
                continue
            if cmd not in cmake_cmds or not _targets_ops_info(body, info_vars):
                continue
            if _cmake_body_mutates_ops_info(cmd, body, info_vars, mutating_scripts):
                findings.append(
                    Finding(
                        check="ops_info_capability_patch",
                        path=rel,
                        line=_line_number(no_comments, cmd_m.start()),
                        message=(
                            "CMake hook mutates generated `ops-info` metadata; express dynamic/capability "
                            "flags directly in `OpDef` instead of patching generated ops-info files."
                        ),
                    )
                )


def _node_has_cap_key(node: ast.AST) -> bool:
    return any(
        isinstance(sub, ast.Constant) and isinstance(sub.value, str) and any(k in sub.value for k in CAPABILITY_KEYS)
        for sub in ast.walk(node)
    )


def _node_uses_var(node: ast.AST, var_names: Set[str]) -> bool:
    return bool(var_names) and any(isinstance(sub, ast.Name) and sub.id in var_names for sub in ast.walk(node))


def _root_var_name(node: ast.AST) -> Optional[str]:
    cur = node
    while isinstance(cur, (ast.Subscript, ast.Attribute)):
        cur = cur.value
    return cur.id if isinstance(cur, ast.Name) else None


def _dict_has_cap_key(node: ast.AST, cap_key_vars: Set[str]) -> bool:
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Dict):
            continue
        for key in sub.keys:
            if key is not None and (_node_has_cap_key(key) or _node_uses_var(key, cap_key_vars)):
                return True
    return False


def _track_python_cap_alias(
    targets: Sequence[ast.AST],
    value: Optional[ast.AST],
    cap_key_vars: Set[str],
    cap_dict_vars: Set[str],
) -> None:
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        if any(k in value.value for k in CAPABILITY_KEYS):
            cap_key_vars.update(t.id for t in targets if isinstance(t, ast.Name))
        return
    if isinstance(value, (ast.Subscript, ast.Call)):
        if _node_has_cap_key(value) or _node_uses_var(value, cap_key_vars):
            cap_dict_vars.update(t.id for t in targets if isinstance(t, ast.Name))


def _python_assign_mutates_cap(node: ast.AST, cap_key_vars: Set[str], cap_dict_vars: Set[str]) -> bool:
    if isinstance(node, ast.Assign):
        targets, value = node.targets, node.value
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        targets, value = [node.target], node.value
    else:
        return False
    for target in targets:
        if _node_has_cap_key(target):
            return True
        if isinstance(target, ast.Subscript):
            if _root_var_name(target.value) in cap_dict_vars or _node_uses_var(target.slice, cap_key_vars):
                return True
    _track_python_cap_alias(targets, value, cap_key_vars, cap_dict_vars)
    return False


def _python_call_mutates_cap(node: ast.Call, cap_key_vars: Set[str], cap_dict_vars: Set[str]) -> bool:
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "update"):
        return False
    if _node_has_cap_key(node.func.value) or _root_var_name(node.func.value) in cap_dict_vars:
        return True
    if any(kw.arg in CAPABILITY_KEYS for kw in node.keywords):
        return True
    return any(_dict_has_cap_key(arg, cap_key_vars) for arg in node.args)


def _find_python_mutation_line_fallback(text: str) -> Optional[int]:
    for idx, line in enumerate(text.splitlines(), 1):
        code = _strip_hash_comment(line).strip()
        if not code or code.startswith(("assert ", "if ", "elif ", "return ")):
            continue
        if ".update(" in code and any(k in code for k in CAPABILITY_KEYS):
            return idx
        lhs, sep, rhs = code.partition("=")
        if sep and not lhs.endswith(("!", "<", ">", "=")) and not rhs.startswith("="):
            if any(k in lhs for k in CAPABILITY_KEYS):
                return idx
    return None


def _find_python_mutation_line(text: str) -> Optional[int]:
    if not PY_WRITE_RE.search(text):
        return None
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return _find_python_mutation_line_fallback(text)
    cap_key_vars: Set[str] = set()
    cap_dict_vars: Set[str] = set()
    ordered = sorted(
        (n for n in ast.walk(tree) if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Call))),
        key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
    )
    for node in ordered:
        if isinstance(node, ast.Call):
            if _python_call_mutates_cap(node, cap_key_vars, cap_dict_vars):
                return node.lineno
        elif _python_assign_mutates_cap(node, cap_key_vars, cap_dict_vars):
            return node.lineno
    return None


def _find_shell_mutation_line(text: str, mutating_scripts: Set[str]) -> Optional[int]:
    info_vars = set(SH_INFO_VAR_RE.findall(text))
    for idx, line in enumerate(text.splitlines(), 1):
        code = _strip_hash_comment(line).strip()
        if not code:
            continue
        for seg in _split_shell_commands(code):
            if _shell_segment_mutates_ops_info(seg, info_vars, mutating_scripts):
                return idx
    return None


def _record_script_patch(
    path: Path,
    rel: str,
    hit_line: Optional[int],
    mutating_scripts: Set[str],
    findings: List[Finding],
) -> None:
    if hit_line is None:
        return
    mutating_scripts.update((rel, path.name))
    findings.append(
        Finding(
            check="ops_info_capability_patch",
            path=rel,
            line=hit_line,
            message=(
                "Build helper script mutates ops-info capability flag; configure capability flags "
                "truthfully in `OpDef` rather than rewriting generated `aic-*-ops-info.json`."
            ),
        )
    )


def _scan_script_ops_info_patches(op_dir: Path, findings: List[Finding]) -> Set[str]:
    mutating_scripts: Set[str] = set()
    for path in _iter_pruned_files(op_dir, suffixes=(".py",)):
        text = path.read_text(encoding="utf-8", errors="ignore")
        hit_line = _find_python_mutation_line(text)
        _record_script_patch(path, _rel_path(op_dir, path), hit_line, mutating_scripts, findings)
    for path in _iter_pruned_files(op_dir, suffixes=(".sh",)):
        text = path.read_text(encoding="utf-8", errors="ignore")
        hit_line = _find_shell_mutation_line(text, mutating_scripts)
        _record_script_patch(path, _rel_path(op_dir, path), hit_line, mutating_scripts, findings)
    return mutating_scripts


def _soc_matches(opdef_soc: Optional[str], json_soc: Optional[str], all_op_socs: Set[str]) -> bool:
    if opdef_soc is None or json_soc is None:
        return True
    if opdef_soc == json_soc:
        return True
    if json_soc in all_op_socs:
        return False
    return json_soc in (f"{opdef_soc}pr", f"{opdef_soc}dt")


def _check_vendor_ops_info_flags(
    vendor_dir: Path,
    opdef_flags: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]],
    findings: List[Finding],
) -> None:
    for json_path in sorted(vendor_dir.rglob("aic-*-ops-info.json")):
        soc_match = JSON_SOC_RE.match(json_path.name)
        json_soc = soc_match.group(1).lower() if soc_match else None
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for op_type, entry in data.items():
            if isinstance(entry, dict):
                _compare_entry_flags(json_path, json_soc, (op_type, entry), opdef_flags, findings)


def _compare_entry_flags(
    json_path: Path,
    json_soc: Optional[str],
    op_entry: Tuple[str, Dict[str, object]],
    opdef_flags: Dict[Tuple[str, Optional[str], str], Tuple[bool, str, int]],
    findings: List[Finding],
) -> None:
    op_type, entry = op_entry
    all_op_socs = {soc for cls, soc, _ in opdef_flags if cls == op_type and soc is not None}
    for (op_cls, opdef_soc, flag_name), (expected_bool, def_rel, def_line) in sorted(
        opdef_flags.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2])
    ):
        if op_cls != op_type or not _soc_matches(opdef_soc, json_soc, all_op_socs):
            continue
        json_key = FLAG_TO_JSON_KEY[flag_name]
        node = entry.get(json_key)
        if not isinstance(node, dict) or "flag" not in node:
            continue
        actual_raw = str(node["flag"]).strip().lower()
        if actual_raw in ("true", "false") and (actual_raw == "true") != expected_bool:
            findings.append(
                Finding(
                    check="ops_info_capability_patch",
                    path=json_path.as_posix(),
                    line=1,
                    message=(
                        f"Installed `{op_type}.{json_key}.flag` is `{actual_raw}`, contradicting "
                        f"`{flag_name}({str(expected_bool).lower()})` at {def_rel}:{def_line}."
                    ),
                )
            )


def run_checks(op_dir: Path, vendor_dir: Optional[Path] = None) -> List[Finding]:
    """Run all Host/ACLNN contract static checks against an operator directory."""
    findings: List[Finding] = []
    findings.extend(check_infershape_bare_op_loge(op_dir))
    findings.extend(check_aclnn_duplicate_error_report(op_dir))
    opdef_inputs, input_index, opdef_flags = _parse_opdef_inputs_and_flags(op_dir)
    findings.extend(check_opdef_reg_op_port_mismatch(op_dir))
    findings.extend(check_opdef_proto_and_host_dtypes(op_dir, opdef_inputs, input_index))
    findings.extend(check_tiling_parse_platform_pinning(op_dir))
    findings.extend(check_dynamic_rank_infershape_mismatch(op_dir, opdef_flags))
    findings.extend(check_ops_info_capability_patch(op_dir, opdef_flags, vendor_dir))
    return findings


def _emit_output(op_dir: Path, findings: Sequence[Finding], as_json: bool) -> None:
    if as_json:
        payload = {
            "status": "PASS" if not findings else "FAIL",
            "op_dir": op_dir.as_posix(),
            "findings": [asdict(item) for item in findings],
        }
        LOGGER.info("%s", json.dumps(payload, indent=2, ensure_ascii=False))
        return
    if not findings:
        LOGGER.info("PASS: %s (0 host/api contract findings)", op_dir)
        return
    for item in findings:
        LOGGER.error("[%s] %s:%d: %s", item.check, item.path, item.line, item.message)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check Host/ACLNN/OpDef/ops-info static contracts.")
    parser.add_argument("--op-dir", required=True, help="Path to operator package root (contains op_host/, op_api/).")
    parser.add_argument("--vendor-dir", default=None, help="Optional installed vendor directory for ops-info check.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output to stdout.")
    args = parser.parse_args(argv)

    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s", force=True)
    op_dir = Path(args.op_dir).resolve()
    if not op_dir.is_dir():
        LOGGER.error("Operator directory not found: %s", op_dir)
        return 2
    vendor_dir = Path(args.vendor_dir).resolve() if args.vendor_dir else None
    if vendor_dir is not None and not vendor_dir.is_dir():
        LOGGER.error("Vendor directory not found: %s", vendor_dir)
        return 2
    findings = run_checks(op_dir, vendor_dir=vendor_dir)
    _emit_output(op_dir, findings, as_json=args.json)
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
