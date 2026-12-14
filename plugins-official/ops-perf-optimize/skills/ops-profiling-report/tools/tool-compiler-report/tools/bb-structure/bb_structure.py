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
# Adapted from compiler-agent thin-agent, commit bd946d7.

"""Reconstruct basic-block structure from a Bisheng device ELF."""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

# Reuse the repository's strict ELF intake instead of maintaining a second parser.
ASM_DIR = Path(__file__).resolve().parents[1] / "asm-summary"
sys.path.insert(0, str(ASM_DIR))
from disasm_elf import DEVICE_MACHINE, DisassemblyError, ElfFile  # noqa: E402

VERSION = "2.0"
ET_REL = 1
ET_EXEC = 2
ET_DYN = 3
BLOCK_FIELDS = (
    "label",
    "start",
    "end",
    "sizeBytes",
    "instrCount",
    "alignment",
    "entry",
    "successors",
    "predecessors",
)
OUTPUT_LIMIT = 20000

FUNCTION_HEADER = re.compile(r'^Binary Function "(.*)" after building cfg \{$')
FIELD = re.compile(r"^\s*([^:]+?)\s*:\s*(.*?)\s*$")
BLOCK_HEADER = re.compile(
    r"^(\S+)\s+\((\d+)\s+instructions?,\s*align\s*:\s*(\d+)\)\s*$"
)
INSTRUCTION = re.compile(r"^\s*([0-9a-fA-F]+):\s+")
UNKNOWN_CF = re.compile(r"^\s*Unknown CF\s*:\s*(true|1)\s*$", re.IGNORECASE)
SUCCESSORS = re.compile(r"^\s*Successors\s*:\s*(.*)$")
PREDECESSORS = re.compile(r"^\s*Predecessors\s*:\s*(.*)$")
END_OF_FUNCTION = "End of Function "


class BBStructureError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _resolve_tool(name: str, explicit: str | None, env_name: str) -> str:
    """Resolve explicit value, environment value, then PATH without silent fallback."""
    choice = explicit if explicit is not None else os.environ.get(env_name)
    if choice is None:
        resolved = shutil.which(name)
        if resolved:
            # Keep a configured SDK symlink such as ``ld.lld`` intact.  The
            # basename is part of the dispatch contract of some CANN SDKs.
            return os.path.abspath(resolved)
        option = "--tune" if name == "bisheng-tune" else "--ld-lld"
        raise BBStructureError("tool_not_found", f"Cannot find {name}; supply {option} PATH.")

    candidate = Path(choice).expanduser()
    separators = (os.sep, os.altsep)
    configured_path = any(separator in choice for separator in separators if separator)
    if candidate.is_absolute() or configured_path:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return os.path.abspath(str(candidate))
        raise BBStructureError(
            "tool_not_found", f"Configured {name} is not an executable file: {choice}"
        )
    resolved = shutil.which(choice)
    if resolved:
        return os.path.abspath(resolved)
    raise BBStructureError("tool_not_found", f"Configured {name} was not found on PATH: {choice}")


def _partial_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _capture(record: dict[str, Any], stream: str, text: str) -> None:
    record[stream] = text[:OUTPUT_LIMIT]
    record[stream + "Truncated"] = len(text) > OUTPUT_LIMIT


def _record_command(records: list[dict[str, Any]], command: list[str], timeout: int) -> str:
    tool = Path(command[0]).name
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except OSError as exc:
        records.append({"command": command, "error": str(exc)})
        raise BBStructureError("tool_failed", f"Cannot start {tool}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        timeout_record: dict[str, Any] = {"command": command, "error": "timeout"}
        _capture(timeout_record, "stdout", _partial_text(exc.stdout))
        _capture(timeout_record, "stderr", _partial_text(exc.stderr))
        records.append(timeout_record)
        raise BBStructureError(
            "tool_timeout", f"{tool} exceeded {timeout} seconds."
        ) from exc

    # Keep enough output to diagnose a failed SDK invocation without turning
    # commands.json into an unbounded copy of a disassembly.
    run_record: dict[str, Any] = {"command": command, "returncode": result.returncode}
    _capture(run_record, "stdout", result.stdout)
    _capture(run_record, "stderr", result.stderr)
    records.append(run_record)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().replace("\n", " ")[:2000]
        raise BBStructureError(
            "tool_failed",
            f"{tool} exited with {result.returncode}: {detail}",
        )
    return "\n".join(part for part in (result.stdout, result.stderr) if part)


def _require_function_symbols(elf: ElfFile) -> None:
    code_sections = {section.index for section in elf.sections if section.flags & 4 and section.size}
    functions = [
        symbol
        for symbol in elf.symbols()
        if symbol.kind == 2 and symbol.name and symbol.section in code_sections
    ]
    if not functions:
        raise BBStructureError(
            "missing_function_symbols",
            "The device ELF has no named function symbols; use an unstripped input.",
        )


def _reject_unsupported_architecture(elf: ElfFile) -> None:
    # CANN encodes the device generation in e_flags[23:16].  These are the
    # m200 encodings verified with the installed Bisheng toolchain.  Its
    # bisheng-tune crashes on them, so reject before linking or invoking it.
    flags = elf.unpack("I", 48)[0]
    generation = (flags >> 16) & 0xFF
    if generation in {0x8A, 0x8B}:
        raise BBStructureError(
            "unsupported_architecture",
            f"m200 device ELF is not supported (e_flags=0x{flags:x}).",
        )


def _payload_for_section(elf: ElfFile, section_name: str) -> bytes:
    sections = [section for section in elf.sections if section.name == section_name]
    if len(sections) != 1:
        raise BBStructureError(
            "device_section_not_found",
            f"Expected exactly one section named {section_name}.",
        )
    child_data = elf.payload(sections[0])
    try:
        child = ElfFile(child_data)
    except DisassemblyError as exc:
        raise BBStructureError(
            exc.code,
            f"{section_name} does not contain a standalone ELF: {exc}",
        ) from exc
    if child.machine != DEVICE_MACHINE:
        raise BBStructureError(
            "not_device_elf", f"{section_name} does not contain a device ELF."
        )
    return child_data


def _check_elf_type(kind: int, message: str) -> None:
    if kind not in (ET_REL, ET_EXEC, ET_DYN):
        raise BBStructureError("not_device_elf", f"{message}: {kind}")


def _embedded_device(elf: ElfFile, section_name: str | None) -> bytes:
    if section_name:
        return _payload_for_section(elf, section_name)
    candidates = elf.device_sections()
    if not candidates:
        raise BBStructureError(
            "device_member_not_found",
            "No section contains a standalone device ELF. "
            "Proprietary, compressed, or record-based fatbins are not supported.",
        )
    if len(candidates) > 1:
        names = ", ".join(section.name for section in candidates)
        raise BBStructureError(
            "device_member_ambiguous",
            f"Several device ELF sections found: {names}. "
            "Select one with --device-section.",
        )
    return elf.payload(candidates[0])


def _extract_device(
    source: Path,
    data: bytes,
    output: Path,
    section_name: str | None,
) -> tuple[Path, ElfFile]:
    try:
        elf = ElfFile(data)
    except DisassemblyError as exc:
        raise BBStructureError(exc.code, str(exc)) from exc

    if elf.machine == DEVICE_MACHINE and section_name is None:
        _check_elf_type(elf.kind, "Unsupported device ELF type")
        return source, elf

    payload = _embedded_device(elf, section_name)
    destination = output / "device.o"
    destination.write_bytes(payload)
    child = ElfFile(payload)
    _check_elf_type(child.kind, "Unsupported device ELF type")
    return destination, child


def _link_device(
    source: Path,
    output: Path,
    ld_lld: str,
    records: list[dict[str, Any]],
    timeout: int,
) -> tuple[Path, ElfFile]:
    destination = output / "linked.elf"
    command = [ld_lld, "-m", "aicorelinux", str(source), "-o", str(destination)]
    _record_command(records, command, timeout)
    if not destination.is_file():
        raise BBStructureError(
            "tool_failed", "ld.lld completed without producing linked.elf."
        )
    try:
        linked = ElfFile(destination.read_bytes())
    except DisassemblyError as exc:
        raise BBStructureError(
            exc.code, f"ld.lld output is not a valid device ELF: {exc}"
        ) from exc
    if linked.machine != DEVICE_MACHINE or linked.kind not in (ET_EXEC, ET_DYN):
        raise BBStructureError(
            "not_device_elf", "ld.lld output is not an executable device ELF."
        )
    return destination, linked


def _parse_int(value: str, field: str, function: str) -> int:
    try:
        return int(value, 0)
    except ValueError as exc:
        raise BBStructureError(
            "invalid_cfg", f"Invalid {field} for {function}: {value}"
        ) from exc


def _parse_edge_list(value: str) -> list[str]:
    value = value.strip()
    if not value or value.lower() in {"none", "empty", "-"}:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _has_unknown_edge(edges: list[str]) -> bool:
    return any("unknown" in item.lower() or "indirect" in item.lower() for item in edges)


def _read_function_header(
    lines: list[str], index: int
) -> tuple[str, dict[str, str], int] | None:
    match = FUNCTION_HEADER.match(lines[index])
    if not match:
        return None
    name = match.group(1)
    index += 1
    fields: dict[str, str] = {}
    while index < len(lines) and lines[index].strip() != "}":
        field = FIELD.match(lines[index])
        if field:
            fields[field.group(1).strip()] = field.group(2).strip()
        index += 1
    if index >= len(lines):
        raise BBStructureError("invalid_cfg", f"Unclosed function header for {name}.")
    return name, fields, index + 1


def _read_function_body(lines: list[str], index: int, name: str) -> tuple[list[str], int]:
    start = index
    while index < len(lines):
        line = lines[index]
        if line.startswith(END_OF_FUNCTION) or FUNCTION_HEADER.match(line):
            break
        index += 1
    terminator = f'End of Function "{name}"'
    if index >= len(lines) or lines[index] != terminator:
        raise BBStructureError("invalid_cfg", f"Missing function terminator for {name}.")
    return lines[start:index], index + 1


def _new_block(match: re.Match[str]) -> dict[str, Any]:
    return {
        "label": match.group(1),
        "instrCount": int(match.group(2)),
        "alignment": int(match.group(3)),
        "entry": False,
        "successors": [],
        "predecessors": [],
        "start": None,
        "_offsets": [],
    }


def _read_blocks(body: list[str]) -> tuple[list[dict[str, Any]], bool]:
    blocks: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    unknown_cf = False
    for line in body:
        block_match = BLOCK_HEADER.match(line)
        if block_match:
            if current is not None:
                blocks.append(current)
            current = _new_block(block_match)
            continue
        if UNKNOWN_CF.match(line):
            unknown_cf = True
        if current is None:
            continue
        if "Entry Point" in line:
            current["entry"] = True
        instruction = INSTRUCTION.match(line)
        if instruction:
            offset = int(instruction.group(1), 16)
            current["_offsets"].append(offset)
            if current["start"] is None:
                current["start"] = offset
        successor = SUCCESSORS.match(line)
        if successor:
            current["successors"] = _parse_edge_list(successor.group(1))
            if _has_unknown_edge(current["successors"]):
                unknown_cf = True
        predecessor = PREDECESSORS.match(line)
        if predecessor:
            current["predecessors"] = _parse_edge_list(predecessor.group(1))
    if current is not None:
        blocks.append(current)
    return blocks, unknown_cf


def _check_block_layout(name: str, blocks: list[dict[str, Any]], size: int) -> list[int]:
    if not blocks:
        raise BBStructureError("invalid_cfg", f"Simple function {name} contains no blocks.")
    by_name = {block["label"]: block for block in blocks}
    if len(by_name) != len(blocks):
        raise BBStructureError("invalid_cfg", f"Duplicate block labels in {name}.")
    if any(block["start"] is None for block in blocks):
        raise BBStructureError(
            "invalid_cfg", f"Function {name} has a block without an instruction offset."
        )
    starts = [int(block["start"]) for block in blocks]
    if starts != sorted(starts) or len(starts) != len(set(starts)):
        raise BBStructureError(
            "invalid_cfg", f"Function {name} has invalid block layout offsets."
        )
    if starts[0] != 0 or any(start < 0 or start >= size for start in starts):
        raise BBStructureError(
            "invalid_cfg", f"Function {name} has a block outside its declared size."
        )
    return starts


def _finalize_block(block: dict[str, Any], start: int, end: int) -> dict[str, Any]:
    offsets = block.pop("_offsets")
    if (
        len(offsets) != block["instrCount"]
        or offsets != sorted(set(offsets))
        or any(offset < start or offset >= end for offset in offsets)
    ):
        raise BBStructureError(
            "invalid_cfg",
            f"Invalid instruction offsets or count in {block['label']}.",
        )
    if block["alignment"] <= 0:
        raise BBStructureError(
            "invalid_cfg", f"Invalid block alignment in {block['label']}."
        )
    block["start"] = start
    block["end"] = end
    block["sizeBytes"] = end - start
    # Keep the documented field order in the generated JSON.
    ordered: dict[str, Any] = {}
    for key in BLOCK_FIELDS:
        ordered[key] = block[key]
    return ordered


def _check_direction(
    name: str,
    block: dict[str, Any],
    direction: str,
    inverse: str,
    by_name: dict[str, dict[str, Any]],
    unknown_cf: bool,
) -> None:
    for target in block[direction]:
        if target not in by_name:
            if unknown_cf:
                continue
            raise BBStructureError("invalid_cfg", f"Unknown block {target} in {name}.")
        if block["label"] not in by_name[target][inverse]:
            raise BBStructureError(
                "invalid_cfg", f"Inconsistent edges in {name}:{block['label']}."
            )


def _check_edges(
    name: str,
    block: dict[str, Any],
    by_name: dict[str, dict[str, Any]],
    unknown_cf: bool,
) -> None:
    _check_direction(name, block, "successors", "predecessors", by_name, unknown_cf)
    _check_direction(name, block, "predecessors", "successors", by_name, unknown_cf)


def _finalize_function(
    name: str,
    blocks: list[dict[str, Any]],
    size: int,
    unknown_cf: bool,
) -> list[dict[str, Any]]:
    starts = _check_block_layout(name, blocks, size)
    by_name = {block["label"]: block for block in blocks}
    finalized: list[dict[str, Any]] = []
    for block_index, block in enumerate(blocks):
        start = starts[block_index]
        end = starts[block_index + 1] if block_index + 1 < len(starts) else size
        ordered = _finalize_block(block, start, end)
        _check_edges(name, ordered, by_name, unknown_cf)
        finalized.append(ordered)
    return finalized


def _parse_function(
    name: str,
    fields: dict[str, str],
    body: list[str],
) -> dict[str, Any] | None:
    if fields.get("IsSimple") == "0":
        return None
    if fields.get("IsSimple") != "1":
        raise BBStructureError("invalid_cfg", f"Missing or invalid IsSimple for {name}.")
    if "Address" not in fields or "Size" not in fields:
        raise BBStructureError(
            "invalid_cfg", f"Function {name} has no address or size in CFG header."
        )
    blocks, body_unknown = _read_blocks(body)
    if not blocks:
        raise BBStructureError("invalid_cfg", f"Simple function {name} contains no blocks.")
    if "BB Count" not in fields or _parse_int(fields["BB Count"], "BB Count", name) != len(blocks):
        raise BBStructureError(
            "invalid_cfg", f"Block count does not match the header for {name}."
        )
    address = _parse_int(fields["Address"], "Address", name)
    size = _parse_int(fields["Size"], "Size", name)
    if address < 0 or size <= 0:
        raise BBStructureError("invalid_cfg", f"Invalid address or size for {name}.")
    header_unknown = fields.get("Unknown CF", "false").lower() in {"1", "true"}
    ordered = _finalize_function(name, blocks, size, header_unknown or body_unknown)
    return {
        "name": name,
        "address": address,
        "sizeBytes": size,
        "unknownCF": header_unknown or body_unknown,
        "blocks": ordered,
    }


def _parse_cfg(text: str, selected_function: str | None) -> list[dict[str, Any]]:
    lines = text.splitlines()
    functions: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        header = _read_function_header(lines, index)
        if header is None:
            index += 1
            continue
        name, fields, index = header
        body, index = _read_function_body(lines, index, name)
        if selected_function is not None and name != selected_function:
            continue
        function = _parse_function(name, fields, body)
        if function is not None:
            functions.append(function)
    if selected_function is not None and not functions:
        raise BBStructureError(
            "function_not_found",
            f"No simple function with this exact CFG name: {selected_function}",
        )
    return functions


def _load_device(
    source: Path, destination: Path, device_section: str | None
) -> tuple[Path, ElfFile]:
    device_path, device_elf = _extract_device(
        source, source.read_bytes(), destination, device_section
    )
    _reject_unsupported_architecture(device_elf)
    _require_function_symbols(device_elf)
    return device_path, device_elf


def _linked_elf(
    device_path: Path,
    device_elf: ElfFile,
    destination: Path,
    ld_path: str | None,
    timeout: int,
    records: list[dict[str, Any]],
) -> Path:
    if device_elf.kind == ET_REL:
        ld_lld = _resolve_tool("ld.lld", ld_path, "BBSTRUCT_LD_LLD")
        elf_path, final_elf = _link_device(device_path, destination, ld_lld, records, timeout)
        _require_function_symbols(final_elf)
        return elf_path
    # An unused linker need not be installed, but invalid user configuration
    # must still fail instead of silently falling back.
    if ld_path is not None or "BBSTRUCT_LD_LLD" in os.environ:
        _resolve_tool("ld.lld", ld_path, "BBSTRUCT_LD_LLD")
    return device_path


def _tune_cfg(tune: str, elf_path: Path, timeout: int, records: list[dict[str, Any]]) -> str:
    primary = [tune, str(elf_path), "-o", os.devnull, "-print-cfg"]
    try:
        return _record_command(records, primary, timeout)
    except BBStructureError as exc:
        fallback = [tune, str(elf_path), "-o", os.devnull, "--action=dump-cfg"]
        try:
            return _record_command(records, fallback, timeout)
        except BBStructureError as second:
            raise exc from second


def analyze(
    input_path: str,
    out_dir: str | None,
    function: str | None,
    device_section: str | None,
    tune_path: str | None,
    ld_path: str | None,
    timeout: int,
) -> dict[str, Any]:
    source = Path(input_path).expanduser()
    if not source.is_file():
        raise BBStructureError("input_not_found", f"Input file does not exist: {input_path}")
    source = source.resolve()
    out = Path(out_dir).expanduser().resolve() if out_dir else Path(str(source) + ".bbstruct")
    if out.exists():
        raise BBStructureError("output_exists", f"Output directory already exists: {out}")
    out.mkdir(parents=True)
    records: list[dict[str, Any]] = []
    try:
        device_path, device_elf = _load_device(source, out, device_section)
        tune = _resolve_tool("bisheng-tune", tune_path, "BBSTRUCT_TUNE")
        elf_path = _linked_elf(device_path, device_elf, out, ld_path, timeout, records)
        cfg_text = _tune_cfg(tune, elf_path, timeout, records)
        if not cfg_text.strip():
            raise BBStructureError("invalid_cfg", "bisheng-tune returned no CFG text.")
        (out / "cfg.txt").write_text(cfg_text, encoding="utf-8")
        functions = _parse_cfg(cfg_text, function)
        if not functions:
            raise BBStructureError(
                "invalid_cfg", "CFG text contained no complete function structures."
            )
        result = {
            "tool": "bb-structure",
            "version": VERSION,
            "input": {"elf": str(elf_path)},
            "functions": functions,
        }
        (out / "bbstructure.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return result
    finally:
        (out / "commands.json").write_text(
            json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)


def main(argv: list[str] | None = None) -> int:
    _configure_logging()
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("input", help="device .o, linked device ELF, or supported ELF wrapper")
    parser.add_argument("--out-dir", help="new output directory (default: INPUT.bbstruct)")
    parser.add_argument(
        "--function", help="only output the exact function name printed by bisheng-tune"
    )
    parser.add_argument(
        "--device-section", help="explicit wrapper section containing a complete device ELF"
    )
    parser.add_argument("--tune", help="bisheng-tune executable")
    parser.add_argument(
        "--ld-lld", help="ld.lld executable used for ET_REL input"
    )
    parser.add_argument(
        "--timeout", type=int, default=300, help="per-tool timeout in seconds (default: 300)"
    )
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        result = analyze(
            args.input,
            args.out_dir,
            args.function,
            args.device_section,
            args.tune,
            args.ld_lld,
            args.timeout,
        )
        logging.info(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (BBStructureError, DisassemblyError, OSError, ValueError) as exc:
        logging.error(
            json.dumps(
                {"error": getattr(exc, "code", "io_or_input_error"), "message": str(exc)},
                ensure_ascii=False,
            )
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
