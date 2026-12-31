#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
"""Deterministic hygiene gate for generated registry-invoke operator packages.

Catches recurring template-residue defects before downstream stages or delivery:
1. Unpruned demo ONNX plugin registering `ai.onnx::7::Add` for non-Add ops, or a dangling
   `framework/CMakeLists.txt` calling `add_subdirectory(onnx)` when `framework/onnx/` is absent.
2. Stale dual-input Add template directory `tests/aclnn/torch/` dragged from `tests/st/torch/`,
   or residual dead `--torch` / `${SCRIPT_DIR}/torch` branches in `tests/aclnn/run.sh`.
3. Empty `tests/ut/` shell with zero GTest TEST/TEST_F/TEST_P definitions.
4. `examples/run.sh` ignoring or failing to split colon-separated `ASCEND_CUSTOM_OPP_PATH`
   (e.g., trailing `:` from `set_env.bash`), or hardcoding `aarch64` package names.
5. `--golden <golden.py>` check (usable standalone without `--op-dir`) confirming
   `torch.ops.custom.<op_name>` is registered in `__spec__` with a string class name matching
   the operator's other `__spec__` entries.

Exit codes: 0 all checks pass; 1 one or more hygiene failures; 2 invalid arguments.
"""

import argparse
import ast
import json
import logging
import re
import sys
from pathlib import Path

LOG = logging.getLogger(__name__)

ORIGIN_OP_TYPE_RE = re.compile(r"OriginOpType\s*\((.*?)\)", re.DOTALL)
CPP_COMMENT_RE = re.compile(r'//[^\n]*|/\*.*?\*/|("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')', re.DOTALL)
CPP_IF_ZERO_RE = re.compile(r"(?m)^\s*#\s*if\s+0\b.*?^\s*#\s*endif\b[^\n]*", re.DOTALL)
STRING_LITERAL_RE = re.compile(r'"([^"]*)"')
GTEST_DEF_RE = re.compile(r"(?m)^\s*TEST(?:_F|_P)?\s*\(")
CMAKE_CMD_START_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(")
CMAKE_TOK_RE = re.compile(r'\(|\)|"(?:\\.|[^"\\])*"|[^\s()]+')
STALE_ACLN_TORCH_RUN_RE = re.compile(
    r"(--torch\b|\bUSE_TORCH\b|\$\{?SCRIPT_DIR\}?/torch\b)"
)
LEADING_SHELL_KW_RE = re.compile(r"^(?:(?:if|elif|while|until|then|do|else)\s+|!\s+)+")
OPP_ASSIGN_RE = re.compile(
    r"^\s*(?:local\s+|export\s+)?([A-Za-z_][A-Za-z0-9_]*)=.*ASCEND_CUSTOM_OPP_PATH"
)
STANDALONE_IFS_ASSIGN_RE = re.compile(
    r"^\s*(?:(local|export)\s+)?IFS\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s;#]*)\s*$"
)
SCOPED_IFS_PREFIX_RE = re.compile(r"^\s*IFS\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s;#]*)\s+(.+)$")
UNSET_IFS_RE = re.compile(r"^\s*unset\b.*\bIFS\b")
COLON_VAL_RE = re.compile(r"^(?:['\"]?:['\"]?)$")
READ_ARRAY_RE = re.compile(r"\bread\b[^#\n]*\s-[A-Za-z]*a\b")
READ_DELIM_COLON_RE = re.compile(r"\bread\b[^#\n]*\s-[A-Za-z]*d\s*['\"]?:['\"]?")
DONE_REDIR_RE = re.compile(r"\bdone\b\s*(?:<<<|<)")
FOR_IN_HEAD_RE = re.compile(r"\bfor\s+[A-Za-z_][A-Za-z0-9_]*\s+in\b(.*?)(?:\bdo\b|$)")
ARRAY_ASSIGN_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\s*=\s*\(([^)]*)\)")
TR_COLON_SPLIT_RE = re.compile(r"\btr\b(?!\s+-[A-Za-z]*d\b)[^#\n]*\s['\"]?:['\"]?\s+['\"]?(?:\\n|\\t| |\s)['\"]?")
NON_IFS_COLON_SPLIT_PATTERNS = (
    re.compile(r"\b(?:mapfile|readarray)\b[^#\n]*-t?d\s*['\"]?:['\"]?"),
    TR_COLON_SPLIT_RE,
    re.compile(r"\bsplit\s*\(\s*['\"]:['\"]\s*\)"),
    re.compile(r"\bawk\b[^#\n]*(?:-F\s*['\"]?:['\"]?|FS\s*=\s*['\"]?:['\"]?)"),
    re.compile(r"\bcut\b[^#\n]*-d\s*['\"]?:['\"]?"),
)
DIRECT_UNSPLIT_OPP_RE = re.compile(
    r"(?:\$\{ASCEND_CUSTOM_OPP_PATH\}|\$ASCEND_CUSTOM_OPP_PATH)/"
)
HARDCODED_AARCH64_RE = re.compile(r"custom_opp_ubuntu_aarch64\.run|/aarch64-linux\b")
HOST_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.\-$})])(/(?:home|data|Users|root)/[^\s\"'`;|&)}]+)")
TMP_WORK_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.\-$})])(/(?:var/)?tmp/[A-Za-z0-9_.\-]+/[^\s\"'`;|&)}]+)")
CMAKE_CACHE_HOME_RE = re.compile(r"^CMAKE_(?:HOME_DIRECTORY|CACHEFILE_DIR):[A-Z]+=(.+)$", re.MULTILINE)


def _strip_hash_comments(text: str) -> list:
    return [
        line for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _strip_cmake_line_comment(line: str) -> str:
    in_quote = False
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            continue
        if ch == "#" and not in_quote:
            return line[:i].rstrip()
    return line.rstrip()


def _strip_cmake_inline_comments(text: str) -> str:
    out = []
    for line in text.splitlines():
        cleaned = _strip_cmake_line_comment(line)
        if cleaned.strip():
            out.append(cleaned)
    return "\n".join(out)


def _find_cmake_close_paren(text: str, open_idx: int) -> int:
    depth, in_quote, escaped = 0, False, False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            continue
        if in_quote:
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _iter_cmake_commands(active_text: str):
    pos = 0
    while pos < len(active_text):
        match = CMAKE_CMD_START_RE.search(active_text, pos)
        if not match:
            break
        open_idx = match.end() - 1
        close_idx = _find_cmake_close_paren(active_text, open_idx)
        if close_idx == -1:
            break
        yield match.group(1).lower(), active_text[open_idx + 1:close_idx]
        pos = close_idx + 1


def _strip_cpp_comments_keep_strings(raw: str) -> str:
    return CPP_COMMENT_RE.sub(lambda m: m.group(1) if m.group(1) is not None else " ", raw)


def _eval_cmake_or(tokens: list, pos: int) -> tuple:
    val, pos = _eval_cmake_and(tokens, pos)
    while pos < len(tokens) and tokens[pos].upper() == "OR":
        rhs, pos = _eval_cmake_and(tokens, pos + 1)
        if val is True or rhs is True:
            val = True
        elif val is False and rhs is False:
            val = False
        else:
            val = None
    return val, pos


def _eval_cmake_and(tokens: list, pos: int) -> tuple:
    val, pos = _eval_cmake_not(tokens, pos)
    while pos < len(tokens) and tokens[pos].upper() == "AND":
        rhs, pos = _eval_cmake_not(tokens, pos + 1)
        if val is False or rhs is False:
            val = False
        elif val is True and rhs is True:
            val = True
        else:
            val = None
    return val, pos


def _eval_cmake_not(tokens: list, pos: int) -> tuple:
    if pos < len(tokens) and tokens[pos].upper() == "NOT":
        val, pos = _eval_cmake_not(tokens, pos + 1)
        return (None if val is None else not val), pos
    return _eval_cmake_atom(tokens, pos)


def _eval_cmake_atom(tokens: list, pos: int) -> tuple:
    if pos >= len(tokens):
        return None, pos
    tok = tokens[pos]
    if tok == "(":
        val, pos = _eval_cmake_or(tokens, pos + 1)
        if pos < len(tokens) and tokens[pos] == ")":
            pos += 1
        return val, pos
    if tok.upper() == "EXISTS" and pos + 1 < len(tokens):
        path_tok = tokens[pos + 1].strip("\"'").lower()
        return (False if "onnx" in path_tok else None), pos + 2
    end = pos + 1
    while end < len(tokens) and tokens[end] != ")" and tokens[end].upper() not in {"AND", "OR"}:
        end += 1
    return None, end


def _classify_onnx_exists_guard(args: str) -> str:
    """Evaluate CMake condition when EXISTS(onnx) is False: False->pos, True->neg, None->none."""
    tokens = CMAKE_TOK_RE.findall(args)
    if not tokens:
        return "none"
    val, _ = _eval_cmake_or(tokens, 0)
    if val is False:
        return "pos"
    if val is True:
        return "neg"
    return "none"


def _update_cmake_guard_stack(cmd: str, args: str, guard_stack: list) -> None:
    if cmd == "if":
        guard_stack.append([_classify_onnx_exists_guard(args), False])
    elif cmd == "elseif" and guard_stack:
        if guard_stack[-1][0] in {"neg", "neg_resolved"}:
            guard_stack[-1][0] = "neg_resolved"
        else:
            guard_stack[-1][0] = _classify_onnx_exists_guard(args)
    elif cmd == "else" and guard_stack:
        guard_stack[-1][0] = "neg_resolved" if guard_stack[-1][0] in {"neg", "neg_resolved"} else "none"
    elif cmd == "endif" and guard_stack:
        guard_stack.pop()


def _is_onnx_subdir_args(args: str) -> bool:
    stripped = args.strip()
    if not stripped:
        return False
    if stripped[0] in {'"', "'"}:
        end_q = stripped.find(stripped[0], 1)
        first_arg = stripped[1:end_q] if end_q != -1 else stripped[1:]
    else:
        first_arg = stripped.split()[0]
    norm = first_arg.replace("\\", "/").rstrip("/")
    return norm.rsplit("/", 1)[-1].lower() == "onnx"


def _has_unguarded_add_onnx(raw_text: str) -> bool:
    active_text = _strip_cmake_inline_comments(raw_text)
    guard_stack = []
    early_returned_on_missing = False
    for cmd, args in _iter_cmake_commands(active_text):
        if cmd in {"if", "else", "elseif"}:
            _update_cmake_guard_stack(cmd, args, guard_stack)
            continue
        if cmd == "endif" and guard_stack:
            state, had_ret = guard_stack.pop()
            if state == "neg" and had_ret and not guard_stack:
                early_returned_on_missing = True
            continue
        if cmd == "return" and guard_stack and guard_stack[-1][0] == "neg":
            guard_stack[-1][1] = True
            continue
        if cmd == "add_subdirectory" and _is_onnx_subdir_args(args):
            guarded = early_returned_on_missing or any(
                st[0] in {"pos", "neg_resolved"} for st in guard_stack
            )
            if not guarded:
                return True
    return False


def _check_dangling_framework_cmake(op_dir: Path) -> list:
    framework_cmake = op_dir / "framework" / "CMakeLists.txt"
    onnx_cmake = op_dir / "framework" / "onnx" / "CMakeLists.txt"
    if not framework_cmake.is_file() or onnx_cmake.is_file():
        return []
    raw_text = framework_cmake.read_text(encoding="utf-8", errors="replace")
    if _has_unguarded_add_onnx(raw_text):
        return [{
            "check": "dangling_framework_onnx_cmake",
            "path": "framework/CMakeLists.txt",
            "message": (
                "`framework/CMakeLists.txt` calls `add_subdirectory(onnx)` unconditionally while "
                "`framework/onnx/CMakeLists.txt` is absent; remove `framework/` when no other "
                "framework plugins remain or guard `add_subdirectory(onnx)` with `if(EXISTS ...)`."
            ),
        }]
    return []


def _scan_onnx_file_for_add(src: Path, op_dir: Path, op_name: str) -> list:
    raw = src.read_text(encoding="utf-8", errors="replace")
    text = _strip_cpp_comments_keep_strings(raw)
    findings = []
    for match in ORIGIN_OP_TYPE_RE.finditer(text):
        tokens = STRING_LITERAL_RE.findall(match.group(1))
        add_tok = next((t for t in tokens if t == "Add" or t.endswith("::Add")), None)
        if add_tok is None:
            continue
        findings.append({
            "check": "onnx_add_demo",
            "path": str(src.relative_to(op_dir)),
            "message": (
                f"Demo ONNX plugin maps `{add_tok}` for non-Add operator `{op_name}`; "
                "remove unrequested template framework/onnx/ (and empty framework/) "
                "or map the real ONNX op (pass --allow-onnx-add if intentional)."
            ),
        })
    return findings


def check_onnx_add_demo(op_dir: Path, op_name: str, allow_onnx_add: bool = False) -> list:
    """Reject demo ai.onnx::7::Add ONNX plugin registration and dangling framework/CMakeLists.txt."""
    findings = _check_dangling_framework_cmake(op_dir)
    onnx_dir = op_dir / "framework" / "onnx"
    if allow_onnx_add or op_name.lower() == "add" or not onnx_dir.is_dir():
        return findings
    for src in sorted(onnx_dir.rglob("*.cpp")):
        findings.extend(_scan_onnx_file_for_add(src, op_dir, op_name))
    return findings


def check_stale_aclnn_torch(op_dir: Path) -> list:
    """Reject stale tests/aclnn/torch/ directory and dead --torch branches in tests/aclnn/run.sh."""
    findings = []
    if (op_dir / "tests" / "aclnn" / "torch").exists():
        findings.append({
            "check": "stale_aclnn_torch_template",
            "path": "tests/aclnn/torch",
            "message": (
                "Stale add_example template directory `tests/aclnn/torch/` still exists; "
                "remove it (real Torch e2e belongs under `tests/torch/`)."
            ),
        })

    aclnn_run_sh = op_dir / "tests" / "aclnn" / "run.sh"
    if aclnn_run_sh.is_file():
        active_text = "\n".join(
            _strip_hash_comments(aclnn_run_sh.read_text(encoding="utf-8", errors="replace"))
        )
        if STALE_ACLN_TORCH_RUN_RE.search(active_text):
            findings.append({
                "check": "stale_aclnn_torch_runner",
                "path": "tests/aclnn/run.sh",
                "message": (
                    "`tests/aclnn/run.sh` still retains `--torch` / `USE_TORCH` / `${SCRIPT_DIR}/torch` "
                    "template branches; remove them along with `tests/aclnn/torch/`."
                ),
            })
    return findings


def check_empty_tests_ut(op_dir: Path) -> list:
    """Reject an empty tests/ut/ shell containing zero GTest definitions."""
    ut_dir = op_dir / "tests" / "ut"
    if not ut_dir.is_dir():
        return []
    test_count = 0
    for path in sorted(ut_dir.rglob("*")):
        if not path.is_file() or path.suffix not in {".cpp", ".cc", ".cxx", ".h", ".hpp"}:
            continue
        rel_parts = path.relative_to(ut_dir).parts
        if any(p in {"build", "common", "cmake"} or p.startswith("build") for p in rel_parts):
            continue
        raw = path.read_text(encoding="utf-8", errors="replace")
        text = _strip_cpp_comments_keep_strings(CPP_IF_ZERO_RE.sub("", raw))
        test_count += len(GTEST_DEF_RE.findall(text))
    if test_count == 0:
        return [{
            "check": "empty_tests_ut_shell",
            "path": "tests/ut",
            "message": (
                "Directory `tests/ut/` has 0 TEST/TEST_F/TEST_P cases (empty template shell); "
                "remove `tests/ut/` when real UTs live in `tests/tiling/`, or add real unit tests."
            ),
        }]
    return []


def _is_masked(quote, stack: list) -> bool:
    return quote is not None or any(q is not None for q in stack)


def _flush_shell_stmt(stmts: list, cur_raw: list, cur_unq: list, pipe_in: bool = False) -> None:
    raw_s = "".join(cur_raw).strip()
    if raw_s:
        stmts.append((raw_s, "".join(cur_unq).strip(), pipe_in))
    cur_raw.clear()
    cur_unq.clear()


def _is_comment_start(line: str, idx: int, quote) -> bool:
    if quote is not None or line[idx] != "#":
        return False
    return idx == 0 or line[idx - 1].isspace() or line[idx - 1] in {";", "&", "|", "(", ")"}


def _step_subshell_paren(line: str, idx: int, state: dict):
    ch, quote, stack = line[idx], state["quote"], state["stack"]
    if ch == "$" and idx + 1 < len(line) and line[idx + 1] == "(":
        stack.append(quote)
        state["quote"] = None
        state["raw"].extend(("$", "("))
        state["unq"].extend((" ", " ") if _is_masked(None, stack) else ("$", "("))
        return idx + 2
    if quote is None and ch == ")" and stack:
        state["quote"] = stack.pop()
        state["raw"].append(ch)
        state["unq"].append(" " if _is_masked(state["quote"], stack) else ch)
        return idx + 1
    return None


def _step_special_token(line: str, idx: int, state: dict):
    """Handle escape, subshell $( / ), or return None for normal quote/char handling."""
    if line[idx] == "\\" and idx + 1 < len(line):
        state["raw"].extend((line[idx], line[idx + 1]))
        state["unq"].append(" " if _is_masked(state["quote"], state["stack"]) else line[idx + 1])
        return idx + 2
    return _step_subshell_paren(line, idx, state)


def _step_shell_separator(line: str, idx: int, state: dict):
    """Handle top-level ';', '&&', '||', and '|' separators; return next index or None."""
    if state["quote"] is not None or state["stack"]:
        return None
    ch = line[idx]
    nxt = line[idx + 1] if idx + 1 < len(line) else ""
    if ch == ";":
        _flush_shell_stmt(state["stmts"], state["raw"], state["unq"], state["pipe_in"])
        state["pipe_in"] = False
        return idx + 1
    if line[idx:idx + 2] in ("&&", "||"):
        _flush_shell_stmt(state["stmts"], state["raw"], state["unq"], state["pipe_in"])
        state["pipe_in"] = False
        return idx + 2
    if ch == "|":
        _flush_shell_stmt(state["stmts"], state["raw"], state["unq"], state["pipe_in"])
        state["pipe_in"] = True
        return idx + 1
    return None


def _step_quote_or_sep(ch: str, state: dict) -> bool:
    """Handle quote toggles; return True if consumed."""
    quote = state["quote"]
    cur_raw, cur_unq = state["raw"], state["unq"]
    if quote is None and ch in {"'", '"'}:
        state["quote"] = ch
        cur_raw.append(ch)
        cur_unq.append(" ")
        return True
    if quote == '"' and ch == '"':
        state["quote"] = None
        cur_raw.append(ch)
        cur_unq.append(" ")
        return True
    return False


def _step_shell_token(line: str, idx: int, state: dict) -> int:
    """Advance one character/escape/subshell token in shell line; return next index or -1 on comment."""
    ch = line[idx]
    quote = state["quote"]
    if _is_comment_start(line, idx, quote):
        return -1
    if quote == "'":
        state["raw"].append(ch)
        state["unq"].append(" ")
        if ch == "'":
            state["quote"] = None
        return idx + 1
    sep_next = _step_shell_separator(line, idx, state)
    if sep_next is not None:
        return sep_next
    special_next = _step_special_token(line, idx, state)
    if special_next is not None:
        return special_next
    if _step_quote_or_sep(ch, state):
        return idx + 1
    state["raw"].append(ch)
    state["unq"].append(" " if _is_masked(quote, state["stack"]) else ch)
    return idx + 1


def _join_shell_continuations(text: str) -> list:
    """Merge backslash-continued physical lines and filter full-line comments."""
    merged = []
    buf = ""
    for raw in text.splitlines():
        if buf:
            buf += raw
        else:
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            buf = raw
        if buf.endswith("\\") and not buf.endswith("\\\\"):
            buf = buf[:-1] + " "
        else:
            merged.append(buf)
            buf = ""
    if buf.strip():
        merged.append(buf)
    return merged


def _shell_tokenize_line(line: str, initial_pipe_in: bool = False) -> tuple:
    """Return (stmts, trailing_pipe) where each stmt is (raw_stmt, unquoted_text, pipe_in)."""
    state = {"quote": None, "stack": [], "raw": [], "unq": [], "stmts": [], "pipe_in": initial_pipe_in}
    idx = 0
    while idx < len(line):
        nxt = _step_shell_token(line, idx, state)
        if nxt < 0:
            break
        idx = nxt
    trailing_pipe = state["pipe_in"] and not "".join(state["raw"]).strip()
    _flush_shell_stmt(state["stmts"], state["raw"], state["unq"], state["pipe_in"])
    return state["stmts"], trailing_pipe


def _strip_leading_shell_kw(stmt: str) -> str:
    return LEADING_SHELL_KW_RE.sub("", stmt.lstrip())


def _collect_opp_vars(stmts: list) -> set:
    opp_vars = {"ASCEND_CUSTOM_OPP_PATH"}
    for raw_stmt, _, _ in stmts:
        match = OPP_ASSIGN_RE.match(_strip_leading_shell_kw(raw_stmt))
        if match:
            opp_vars.add(match.group(1))
    return opp_vars


def _stmt_non_ifs_splits(raw_stmt: str, unq_stmt: str, regexes: dict, has_opp: bool) -> bool:
    if has_opp and any(pat.search(raw_stmt) for pat in NON_IFS_COLON_SPLIT_PATTERNS):
        return True
    if has_opp and READ_DELIM_COLON_RE.search(raw_stmt):
        return True
    if regexes["trim"].search(raw_stmt):
        return True
    return bool(regexes["word_split"].search(unq_stmt))


def _stmt_ifs_splits(raw_stmt: str, unq_stmt: str, regexes: dict, has_opp: bool) -> bool:
    """Return True if stmt splits an opp var under active colon IFS via read -a or unquoted expansion."""
    if has_opp and READ_ARRAY_RE.search(raw_stmt):
        return True
    for_match = FOR_IN_HEAD_RE.search(unq_stmt)
    if for_match and regexes["unquoted"].search(for_match.group(1)):
        return True
    arr_match = ARRAY_ASSIGN_RE.search(unq_stmt)
    return bool(arr_match and regexes["unquoted"].search(arr_match.group(1)))


def _update_brace_scope(unq_stmt: str, state: dict) -> None:
    opens = unq_stmt.count("{")
    closes = unq_stmt.count("}")
    state["depth"] = max(0, state["depth"] + opens - closes)
    while state["saved"] and state["saved"][-1][0] > state["depth"]:
        _, prev_ifs = state["saved"].pop()
        state["ifs"] = prev_ifs


def _apply_ifs_assign(assign_match, state: dict) -> None:
    scope_kw, val = assign_match.group(1), assign_match.group(2)
    if scope_kw == "local" and state["depth"] > 0:
        if not state["saved"] or state["saved"][-1][0] < state["depth"]:
            state["saved"].append((state["depth"], state["ifs"]))
    state["ifs"] = bool(COLON_VAL_RE.match(val))


def _eval_delim_loop(raw_stmt: str, state: dict, opp_var_re) -> bool:
    if READ_DELIM_COLON_RE.search(raw_stmt):
        state["delim_loop"] = True
    if state["delim_loop"] and DONE_REDIR_RE.search(raw_stmt):
        state["delim_loop"] = False
        return bool(opp_var_re.search(raw_stmt))
    return False


def _eval_scoped_ifs_stmt(cmd_raw: str, cmd_unq: str, regexes: dict, has_opp: bool) -> tuple:
    """Return (was_scoped_ifs, matched_split)."""
    scoped = SCOPED_IFS_PREFIX_RE.match(cmd_raw)
    if not scoped:
        return False, False
    if not COLON_VAL_RE.match(scoped.group(1)):
        return True, False
    body_unq = SCOPED_IFS_PREFIX_RE.sub(r"\2", cmd_unq, count=1)
    return True, _stmt_ifs_splits(scoped.group(2), body_unq, regexes, has_opp)


def _eval_stmt_colon_split(stmt: tuple, state: dict, regexes: dict) -> bool:
    """Evaluate one sequential shell statement, updating state in place; return True on colon split."""
    raw_stmt, unq_stmt, pipe_in = stmt
    cmd_raw = _strip_leading_shell_kw(raw_stmt)
    cmd_unq = _strip_leading_shell_kw(unq_stmt)
    own_opp = bool(regexes["opp"].search(raw_stmt))
    has_opp = own_opp or (pipe_in and state["pipe_opp"])
    state["pipe_opp"] = has_opp
    if _stmt_non_ifs_splits(cmd_raw, cmd_unq, regexes, has_opp) or _eval_delim_loop(
        raw_stmt, state, regexes["opp"]
    ):
        return True
    assign = STANDALONE_IFS_ASSIGN_RE.match(cmd_raw)
    if assign:
        _apply_ifs_assign(assign, state)
        return False
    if UNSET_IFS_RE.match(cmd_raw):
        state["ifs"] = False
        return False
    was_scoped, matched = _eval_scoped_ifs_stmt(cmd_raw, cmd_unq, regexes, has_opp)
    if was_scoped:
        return matched
    return state["ifs"] and _stmt_ifs_splits(cmd_raw, cmd_unq, regexes, has_opp)


def _tokenize_shell_lines(non_comment_lines: list) -> list:
    stmts = []
    pipe_in = False
    for line in non_comment_lines:
        line_stmts, pipe_in = _shell_tokenize_line(line, initial_pipe_in=pipe_in)
        stmts.extend(line_stmts)
    return stmts


def _has_opp_path_colon_split(stmts: list) -> bool:
    """Return True if a colon-splitting construct acts on ASCEND_CUSTOM_OPP_PATH (or its alias)."""
    opp_vars = sorted(_collect_opp_vars(stmts))
    alt = "|".join(re.escape(v) for v in opp_vars)
    regexes = {
        "opp": re.compile(r"\b(?:" + alt + r")\b"),
        "unquoted": re.compile(r"\$\{?(?:" + alt + r")\b"),
        "trim": re.compile(r"\$\{(?:" + alt + r")(?:%%:\*|#\*:)[^}]*\}"),
        "word_split": re.compile(r"\$\{(?:" + alt + r")//:/(?:\s|\\n|' '|\" \")+\}"),
    }
    state = {"ifs": False, "depth": 0, "saved": [], "delim_loop": False, "pipe_opp": False}
    for stmt in stmts:
        if _eval_stmt_colon_split(stmt, state, regexes):
            return True
        _update_brace_scope(stmt[1], state)
    return False


def check_examples_run_sh(op_dir: Path) -> list:
    """Verify examples/run.sh splits ASCEND_CUSTOM_OPP_PATH and avoids hardcoded aarch64."""
    run_sh = op_dir / "examples" / "run.sh"
    if not run_sh.is_file():
        return []
    text = run_sh.read_text(encoding="utf-8", errors="replace")
    findings = []

    non_comment_lines = _join_shell_continuations(text)
    stmts = _tokenize_shell_lines(non_comment_lines)
    code_text = "\n".join(raw_stmt for raw_stmt, _, _ in stmts)

    if HARDCODED_AARCH64_RE.search(code_text):
        findings.append({
            "check": "examples_run_sh_hardcoded_arch",
            "path": "examples/run.sh",
            "message": (
                "Hardcoded `aarch64` path or .run filename found in `examples/run.sh`; "
                "use host architecture (`$(uname -m)`) or generic `<arch>` wording."
            ),
        })

    if "ASCEND_CUSTOM_OPP_PATH" not in code_text:
        findings.append({
            "check": "examples_run_sh_opp_path",
            "path": "examples/run.sh",
            "message": (
                "`examples/run.sh` does not consult `ASCEND_CUSTOM_OPP_PATH`; split colon-separated "
                "`ASCEND_CUSTOM_OPP_PATH` entries (ignoring empty trailing segments from set_env.bash) "
                "before falling back to `$ASCEND_HOME_PATH/opp/vendors`."
            ),
        })
    elif (
        DIRECT_UNSPLIT_OPP_RE.search(code_text)
        or not _has_opp_path_colon_split(stmts)
    ):
        findings.append({
            "check": "examples_run_sh_opp_path",
            "path": "examples/run.sh",
            "message": (
                "`examples/run.sh` uses `ASCEND_CUSTOM_OPP_PATH` without splitting colon-separated entries; "
                "`set_env.bash` appends a trailing `:`, so split `ASCEND_CUSTOM_OPP_PATH` on `:` "
                "(e.g. `IFS=':' read -ra` or `mapfile -td :`) and skip empty segments."
            ),
        })
    return findings


def _find_spec_assign(node: ast.AST) -> tuple:
    """Return (is_spec_assign, value_node_or_None) for a module-level `__spec__` assignment."""
    if isinstance(node, ast.Assign):
        if any(isinstance(t, ast.Name) and t.id == "__spec__" for t in node.targets):
            return True, node.value
    elif isinstance(node, ast.AnnAssign):
        if isinstance(node.target, ast.Name) and node.target.id == "__spec__":
            return True, node.value
    return False, None


def _parse_spec_dict(dict_node: ast.Dict) -> list:
    entries = []
    for key_node, val_node in zip(dict_node.keys, dict_node.values):
        if not (isinstance(key_node, ast.Constant) and isinstance(key_node.value, str)):
            continue
        raw_val = val_node.value if isinstance(val_node, ast.Constant) and isinstance(val_node.value, str) else None
        is_valid_ident = bool(raw_val and raw_val == raw_val.strip() and raw_val.isidentifier())
        entries.append((key_node.value, raw_val if is_valid_ident else None, is_valid_ident))
    return entries


def _is_type_checking_guard(test: ast.AST) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _is_non_class_literal(value: ast.AST) -> bool:
    return isinstance(value, (ast.Constant, ast.List, ast.Dict, ast.Tuple, ast.Set))


def _collect_import_bindings(node: ast.AST, defined: set) -> bool:
    if isinstance(node, ast.ImportFrom):
        has_star = any(alias.name == "*" for alias in node.names)
        defined.update(alias.asname or alias.name for alias in node.names if alias.name != "*")
        return has_star
    if isinstance(node, ast.Import):
        defined.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
    return False


def _collect_assign_bindings(node: ast.AST, defined: set) -> None:
    if isinstance(node, ast.Assign) and not _is_non_class_literal(node.value):
        defined.update(t.id for t in node.targets if isinstance(t, ast.Name))
    elif isinstance(node, ast.AnnAssign) and node.value is not None and not _is_non_class_literal(node.value):
        if isinstance(node.target, ast.Name):
            defined.add(node.target.id)


def _collect_try_bindings(node: ast.Try, defined: set) -> bool:
    has_star = False
    for branch in (node.body, node.orelse, node.finalbody):
        has_star = _collect_top_level_bindings(branch, defined) or has_star
    for handler in node.handlers:
        has_star = _collect_top_level_bindings(handler.body, defined) or has_star
    return has_star


def _collect_top_level_bindings(stmts: list, defined: set) -> bool:
    """Collect runtime module-level class/import/alias bindings; return True if star-import is present."""
    has_star = False
    for node in stmts:
        if isinstance(node, ast.ClassDef):
            defined.add(node.name)
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            has_star = _collect_import_bindings(node, defined) or has_star
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _collect_assign_bindings(node, defined)
            continue
        if isinstance(node, ast.If) and not _is_type_checking_guard(node.test):
            has_star = _collect_top_level_bindings(node.body, defined) or has_star
            has_star = _collect_top_level_bindings(node.orelse, defined) or has_star
            continue
        if isinstance(node, ast.Try):
            has_star = _collect_try_bindings(node, defined) or has_star
    return has_star


def _extract_spec_entries(golden_path: Path):
    """Return (entries, defined_names, has_star_import) or None if no literal module `__spec__` dict."""
    source = golden_path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(source, filename=str(golden_path))
    last_val = None
    found = False
    for node in tree.body:
        is_assign, val = _find_spec_assign(node)
        if is_assign:
            found = True
            last_val = val
    if not found or not isinstance(last_val, ast.Dict):
        return None
    defined = set()
    has_star = _collect_top_level_bindings(tree.body, defined)
    return _parse_spec_dict(last_val), defined, has_star


def _golden_finding(golden_path: Path, message: str) -> list:
    return [{
        "check": "golden_torch_alias",
        "path": str(golden_path),
        "message": message,
    }]


def _op_identity_keys(op_name: str) -> set:
    pascal = "".join(part.capitalize() for part in op_name.split("_") if part)
    compact = op_name.replace("_", "").lower()
    return {op_name.lower(), compact, pascal.lower(), f"aclnn{compact}"}


def _validate_other_targets(other_entries: list, golden_path: Path, op_name: str, torch_val: str) -> list:
    expected = f"torch.ops.custom.{op_name}"
    if not other_entries:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__` registers only `{expected}` with no primary operator entry to match.",
        )
    bad_other = [k for k, _, ok in other_entries if not ok]
    if bad_other:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__` has non-string class mapping for {bad_other}; "
            "all `__spec__` values must be string class names per TTK spec_loader.",
        )
    id_keys = _op_identity_keys(op_name)
    matched_targets = {v for k, v, _ in other_entries if k.replace("_", "").lower() in id_keys}
    if not matched_targets:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__` has no primary registration matching `{op_name}` to verify `{expected}`.",
        )
    if matched_targets != {torch_val}:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__['{expected}']` maps to `{torch_val}`, which does not match "
            f"the operator's registered TestSpec class {sorted(matched_targets)}.",
        )
    return []


def _validate_spec_entries(
    entries: list,
    golden_path: Path,
    op_name: str,
    defined: set,
    has_star: bool,
) -> list:
    expected = f"torch.ops.custom.{op_name}"
    by_key = {k: (v, ok) for k, v, ok in entries}
    if expected not in by_key:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__` does not register `{expected}`; "
            "add it mapped to the same TestSpec class name string so Torch routes resolve the frozen golden.",
        )
    torch_val, torch_is_valid = by_key[expected]
    if not torch_is_valid:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__['{expected}']` must be a valid identifier string class name "
            "without leading/trailing whitespace (TTK spec_loader resolves via getattr).",
        )
    other_entries = [(k, v, ok) for k, v, ok in entries if k != expected]
    err = _validate_other_targets(other_entries, golden_path, op_name, torch_val)
    if err:
        return err
    if not has_star and torch_val not in defined:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__['{expected}']` references `{torch_val}`, "
            "which is not defined or imported at module top level.",
        )
    return []


def _is_live_example_cmake_cache(cache_path: Path, examples_dir: Path) -> bool:
    expected_home = examples_dir.resolve().as_posix()
    expected_cache_dir = cache_path.parent.resolve().as_posix()
    if expected_cache_dir == expected_home:
        return False
    try:
        text = cache_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    values = [m.group(1).strip().rstrip("/") for m in CMAKE_CACHE_HOME_RE.finditer(text)]
    if not values:
        return False
    return all(v in {expected_home, expected_cache_dir} for v in values)


def check_stale_cmake_cache(op_dir: Path, allow_live_example_build: bool = False) -> list:
    """Flag leftover CMakeCache.txt under tests/ or examples/ that breaks snapshot portability."""
    findings = []
    for sub in ("tests", "examples"):
        base = op_dir / sub
        if not base.is_dir():
            continue
        for cache in sorted(base.rglob("CMakeCache.txt")):
            if sub == "examples" and allow_live_example_build and _is_live_example_cmake_cache(cache, base):
                continue
            rel = cache.relative_to(op_dir).as_posix()
            findings.append({
                "check": "stale_cmake_cache",
                "path": rel,
                "message": (
                    f"Residual CMake cache `{rel}` inside delivered source tree binds host build paths; "
                    "remove build cache directories under `tests/` and `examples/` before packaging."
                ),
            })
    return findings


def _is_build_cache_part(parts: tuple) -> bool:
    for part in parts:
        low = part.lower()
        if low in {"build", "__pycache__", ".git"} or low.startswith("build-") or low.startswith("build_"):
            return True
    return False


def _line_hardcoded_workspace_match(code_line: str) -> str:
    host_m = HOST_ABS_PATH_RE.search(code_line)
    if host_m:
        return host_m.group(1)
    if "mktemp" in code_line:
        return ""
    tmp_m = TMP_WORK_PATH_RE.search(code_line)
    if tmp_m and "XXX" not in tmp_m.group(1):
        return tmp_m.group(1)
    return ""


def _scan_file_hardcoded_paths(path: Path, rel: str) -> list:
    findings = []
    raw = path.read_text(encoding="utf-8", errors="replace")
    is_cmake = path.name.startswith("CMakeLists")
    for idx, line in enumerate(raw.splitlines(), 1):
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        if is_cmake:
            code = _strip_cmake_line_comment(line)
        else:
            stmts, _ = _shell_tokenize_line(line)
            code = " ; ".join(raw_s for raw_s, _, _ in stmts)
        hit = _line_hardcoded_workspace_match(code)
        if not hit:
            continue
        findings.append({
            "check": "hardcoded_workspace_path",
            "path": rel,
            "message": (
                f"`{rel}:{idx}` hardcodes host/generation absolute path `{hit}`; resolve paths relative "
                "to `$SCRIPT_DIR` / `${CMAKE_CURRENT_LIST_DIR}` or caller environment variables instead."
            ),
        })
        break
    return findings


def check_hardcoded_workspace_paths(op_dir: Path) -> list:
    """Flag host/generation absolute paths hardcoded in tests/ or examples/ shell scripts and CMakeLists."""
    findings = []
    for sub in ("tests", "examples"):
        base = op_dir / sub
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel_sub = path.relative_to(base)
            if _is_build_cache_part(rel_sub.parts[:-1]):
                continue
            is_target = path.suffix == ".sh" or (path.name.startswith("CMakeLists") and path.suffix == ".txt")
            if not is_target:
                continue
            findings.extend(_scan_file_hardcoded_paths(path, path.relative_to(op_dir).as_posix()))
    return findings


def _validate_ge_only_spec_entries(
    entries: list,
    golden_path: Path,
    op_name: str,
    defined: set,
    has_star: bool,
) -> list:
    extra_keys = [
        k for k, _, _ in entries
        if k.lower().startswith("aclnn") or k.startswith("torch.ops.custom.")
    ]
    if extra_keys:
        return _golden_finding(
            golden_path,
            f"GE-only operator `{golden_path}` `__spec__` registers unshipped ACLNN/Torch key(s) "
            f"{sorted(extra_keys)}; keep only the GE operator key(s) when public ACLNN is forbidden.",
        )
    id_keys = _op_identity_keys(op_name) - {f"aclnn{op_name.replace('_', '').lower()}"}
    primary = [(k, v, ok) for k, v, ok in entries if k.replace("_", "").lower() in id_keys]
    if not primary:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__` has no primary GE registration matching `{op_name}`.",
        )
    bad = [k for k, _, ok in primary if not ok]
    if bad:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` `__spec__` has invalid class name mapping for {bad}.",
        )
    if not has_star:
        missing = [v for _, v, _ in primary if v not in defined]
        if missing:
            return _golden_finding(
                golden_path,
                f"`{golden_path}` `__spec__` references undefined class(es) {sorted(set(missing))}.",
            )
    return []


def check_golden_torch_alias(
    golden_path: Path, op_name: str, forbid_public_aclnn: bool = False
) -> list:
    """Verify frozen golden.py __spec__ aligns with Torch alias or GE-only registration rules."""
    if not golden_path.is_file():
        return _golden_finding(golden_path, f"Golden file `{golden_path}` does not exist.")
    try:
        extracted = _extract_spec_entries(golden_path)
    except SyntaxError as exc:
        return _golden_finding(golden_path, f"Golden file failed to parse: {exc}")
    if extracted is None:
        return _golden_finding(
            golden_path,
            f"`{golden_path}` does not define a literal module-level `__spec__` dict.",
        )
    entries, defined, has_star = extracted
    if forbid_public_aclnn:
        return _validate_ge_only_spec_entries(entries, golden_path, op_name, defined, has_star)
    return _validate_spec_entries(entries, golden_path, op_name, defined, has_star)


def run_checks(
    op_dir: Path = None,
    op_name: str = "",
    golden: Path = None,
    allow_onnx_add: bool = False,
    options: dict = None,
) -> list:
    opts = options or {}
    forbid_public_aclnn = bool(opts.get("forbid_public_aclnn", False))
    allow_live_example_build = bool(opts.get("allow_live_example_build", False))
    findings = []
    if op_dir is not None:
        findings.extend(check_onnx_add_demo(op_dir, op_name, allow_onnx_add=allow_onnx_add))
        findings.extend(check_stale_aclnn_torch(op_dir))
        findings.extend(check_empty_tests_ut(op_dir))
        findings.extend(check_examples_run_sh(op_dir))
        findings.extend(check_stale_cmake_cache(op_dir, allow_live_example_build=allow_live_example_build))
        findings.extend(check_hardcoded_workspace_paths(op_dir))
    if golden is not None:
        findings.extend(check_golden_torch_alias(golden, op_name, forbid_public_aclnn=forbid_public_aclnn))
    return findings


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--op-dir", default=None, help="Operator package root ($WORK_DIR/op)")
    parser.add_argument("--op-name", required=True, help="Snake-case operator name from spec.yaml")
    parser.add_argument(
        "--golden",
        default=None,
        help="Path to $WORK_DIR/golden.py to verify __spec__ registration",
    )
    parser.add_argument(
        "--allow-onnx-add",
        action="store_true",
        help="Allow mapping standard ONNX Add for a non-Add operator when explicitly required by spec.",
    )
    parser.add_argument(
        "--forbid-public-aclnn",
        action="store_true",
        help="GE-only mode: skip torch.ops.custom.<op> requirement and reject unshipped aclnn*/torch keys in golden.",
    )
    parser.add_argument(
        "--allow-live-example-build",
        action="store_true",
        help="Allow a matching in-place examples/build-*/CMakeCache.txt during setup-op-package verification.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    return parser.parse_args(argv)


def _emit_report(args, op_dir, golden_path, op_name: str, findings: list) -> None:
    status = "PASS" if not findings else "FAIL"
    if args.json:
        payload = {
            "status": status,
            "op_dir": str(op_dir) if op_dir is not None else None,
            "golden": str(golden_path) if golden_path is not None else None,
            "op_name": op_name,
            "findings": findings,
        }
        LOG.info("%s", json.dumps(payload, ensure_ascii=False, indent=2))
        return
    LOG.info(
        "[check_package_hygiene] status=%s op_name=%s findings=%d",
        status,
        op_name,
        len(findings),
    )
    for item in findings:
        LOG.info("  - [%s] %s: %s", item["check"], item["path"], item["message"])


def main(argv=None) -> int:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    args = _parse_args(argv)

    if not args.op_dir and not args.golden:
        LOG.error("[check_package_hygiene] ERROR: provide at least one of --op-dir or --golden")
        return 2

    op_dir = Path(args.op_dir) if args.op_dir else None
    if op_dir is not None and not op_dir.is_dir():
        LOG.error("[check_package_hygiene] ERROR: --op-dir is not a directory: %s", op_dir)
        return 2

    golden_path = Path(args.golden) if args.golden else None
    op_name = args.op_name.strip()
    findings = run_checks(
        op_dir=op_dir,
        op_name=op_name,
        golden=golden_path,
        allow_onnx_add=args.allow_onnx_add,
        options={
            "forbid_public_aclnn": args.forbid_public_aclnn,
            "allow_live_example_build": args.allow_live_example_build,
        },
    )
    _emit_report(args, op_dir, golden_path, op_name, findings)
    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
