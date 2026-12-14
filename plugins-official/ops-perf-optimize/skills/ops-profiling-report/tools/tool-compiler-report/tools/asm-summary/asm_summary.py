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
# Adapted from compiler-agent thin-agent, commit 7058eb0.

"""Disassemble a device object (or extract one from an ELF fatbin wrapper).

    python asm_summary.py kernel.o --objdump /sdk/bin/llvm-objdump
    python asm_summary.py wrapper.o --device-section .device --objcopy /sdk/bin/llvm-objcopy
    python asm_summary.py diff before/summary.json after/summary.json --out diff.json

Outputs: device.o, disassembly.txt, summary.json and commands.json in a new folder.
Diff compares saved statistics by function name; no instruction-text diff or performance inference.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from disasm_elf import DEVICE_MACHINE, DeviceLayout, DisassemblyError, ElfFile
from disasm_analysis import InstructionRules, analyze_functions, parse_disassembly
from disasm_diff import diff_summaries

VERSION = "3.0"


def find_tool(name, explicit=None, sibling=None):
    choice = explicit or os.environ.get(
        "ASM_SUMMARY_" + name.removeprefix("llvm-").upper()
    )
    if not choice and sibling:
        candidate = Path(sibling).with_name(name + Path(sibling).suffix)
        if candidate.is_file():
            choice = str(candidate)
    resolved = shutil.which(choice or name)
    if not resolved:
        raise DisassemblyError(
            "tool_not_found",
            f"Cannot find {name}; supply --{name.removeprefix('llvm-')} PATH.",
        )
    return str(Path(resolved).resolve())


def run_tool(command, records, timeout):
    """Keep the actual invocation and stderr even if a tool fails."""
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=timeout,
        )
    except OSError as exc:
        records.append({"command": command, "error": str(exc)})
        raise DisassemblyError(
            "tool_failed", f"Cannot start {Path(command[0]).name}: {exc}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        records.append({"command": command, "error": "timeout"})
        raise DisassemblyError(
            "tool_timeout", f"{Path(command[0]).name} exceeded {timeout} seconds."
        ) from exc
    records.append(
        {"command": command, "returncode": result.returncode, "stderr": result.stderr}
    )
    if result.returncode:
        raise DisassemblyError(
            "tool_failed",
            f"{Path(command[0]).name} exited with {result.returncode}: {result.stderr.strip()[:2000]}",
        )
    return result.stdout


def select_device_section(elf, section_name):
    if section_name:
        sections = [s for s in elf.sections if s.name == section_name]
        if len(sections) != 1:
            raise DisassemblyError(
                "device_section_not_found",
                f"Expected exactly one section named {section_name}.",
            )
        selected = sections[0]
        child = ElfFile(elf.payload(selected))
        if child.machine != DEVICE_MACHINE:
            raise DisassemblyError(
                "not_device_elf",
                f"{section_name} does not contain a standalone device ELF.",
            )
    else:
        sections = elf.device_sections()
        if not sections:
            raise DisassemblyError(
                "device_member_not_found",
                "No section contains a standalone elf64-hiipu ELF. A proprietary/compressed/record-based fatbin "
                "needs its extraction adapter; provide the original device .o. "
                "The filename alone is not a container format.",
            )
        if len(sections) > 1:
            raise DisassemblyError(
                "device_member_ambiguous",
                "Several device ELF sections found: "
                + ", ".join(s.name for s in sections)
                + ". Select one with --device-section.",
            )
        selected = sections[0]
    if not selected.name or sum(s.name == selected.name for s in elf.sections) != 1:
        raise DisassemblyError(
            "device_member_ambiguous",
            "The device section does not have a unique name for llvm-objcopy.",
        )
    return selected


def extract_device(
    source, data, output, objdump, objcopy, section_name, records, timeout
):
    """Use objcopy only to dump a verified section, never to strip/rewrite symbols.

    Some fatbins have a proprietary envelope or multiple records inside one
    section. We deliberately reject those instead of guessing an ELF offset.
    """
    elf = ElfFile(data)
    destination = output / "device.o"
    if elf.machine == DEVICE_MACHINE and section_name is None:
        destination.write_bytes(data)
        return destination, elf, {"kind": "device_elf"}
    selected = select_device_section(elf, section_name)
    tool = find_tool("llvm-objcopy", objcopy, sibling=objdump)
    # Supplying a separate output object prevents objcopy's in-place rewrite.
    command = [
        tool,
        "--dump-section",
        selected.name + "=" + str(destination),
        str(source),
        str(output / "wrapper-copy.o"),
    ]
    run_tool(command, records, timeout)
    if not destination.is_file() or destination.read_bytes() != elf.payload(selected):
        raise DisassemblyError(
            "extraction_failed",
            "llvm-objcopy did not produce the selected section verbatim.",
        )
    return (
        destination,
        ElfFile(destination.read_bytes()),
        {"kind": "elf_section", "section": selected.name},
    )


def build_summary(
    source,
    *,
    original,
    started,
    device_path,
    elf,
    extraction,
    layout,
    rules,
    rules_path,
    result,
):
    return {
        "version": VERSION,
        "filename": str(source),
        "filesize": len(original),
        "filemd5": hashlib.md5(original, usedforsecurity=False).hexdigest(),
        "restime": round((time.perf_counter() - started) * 1000, 3),
        "restimeUnit": "ms",
        "deviceFile": {
            "filename": str(device_path),
            "filesize": len(elf.data),
            "filemd5": hashlib.md5(elf.data, usedforsecurity=False).hexdigest(),
            **extraction,
        },
        "mappingSymbols": layout.mapping_symbols,
        "instructionRules": {
            "filename": str(rules_path),
            "complete": rules.complete,
        },
        "disasmbleResult": result,
    }


def disassemble(
    source,
    output,
    *,
    objdump=None,
    objcopy=None,
    device_section=None,
    rules_path=None,
    device=None,
    timeout=120,
):
    started = time.perf_counter()
    source, output = Path(source).resolve(), Path(output).resolve()
    original = source.read_bytes()
    rules_path = Path(
        rules_path or Path(__file__).with_name("instruction_rules.json")
    ).resolve()
    rules = InstructionRules.load(rules_path)
    tool = find_tool("llvm-objdump", objdump)
    # Never overwrite an existing run, input file or user's evidence.
    output.mkdir(parents=True, exist_ok=False)
    records = []
    try:
        device_path, elf, extraction = extract_device(
            source, original, output, tool, objcopy, device_section, records, timeout
        )
        layout = DeviceLayout(elf)  # Must pass BEFORE asking objdump to decode.
        raw = run_tool(
            [tool, "-d", "--disassemble-zeroes", str(device_path)], records, timeout
        )
        (output / "disassembly.txt").write_text(raw, encoding="utf-8")
        instructions = parse_disassembly(raw, layout)
        result = analyze_functions(layout, instructions, rules, device)
        if source.read_bytes() != original or device_path.read_bytes() != elf.data:
            raise DisassemblyError(
                "input_changed",
                "An input file changed during disassembly; discard this run.",
            )
        summary = build_summary(
            source,
            original=original,
            started=started,
            device_path=device_path,
            elf=elf,
            extraction=extraction,
            layout=layout,
            rules=rules,
            rules_path=rules_path,
            result=result,
        )
        # A summary is published only after the full intake/decode path succeeds.
        (output / "summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        return summary
    finally:
        (output / "commands.json").write_text(
            json.dumps(records, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def diff_main(argv):
    parser = argparse.ArgumentParser(
        description="Compare two saved summaries; print only changed fields, aligned by function name."
    )
    parser.add_argument(
        "baseline", help="baseline summary.json or standalone disasmbleResult JSON"
    )
    parser.add_argument(
        "candidate", help="candidate summary.json or standalone disasmbleResult JSON"
    )
    parser.add_argument(
        "--out",
        "-o",
        help="optional new diff JSON file; existing files are never overwritten",
    )
    args = parser.parse_args(argv)
    try:
        result = diff_summaries(args.baseline, args.candidate)
        text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out:
            # Exclusive creation also prevents accidentally overwriting either input.
            with Path(args.out).open("x", encoding="utf-8") as output:
                output.write(text)
        sys.stdout.writelines((text,))
        return 0  # Finding differences is a successful comparison, not an error.
    except (OSError, ValueError) as exc:
        return emit_error(exc)


def emit_json(value):
    json.dump(value, sys.stdout, ensure_ascii=False, indent=2, allow_nan=False)
    sys.stdout.writelines(("\n",))


def emit_error(exc):
    value = {"error": getattr(exc, "code", "io_or_input_error"), "message": str(exc)}
    sys.stdout.writelines((json.dumps(value, ensure_ascii=False), "\n"))
    return 2


def disassembly_parser():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "input", help="device ELF or ELF wrapper with an embedded device ELF section"
    )
    parser.add_argument(
        "--out-dir", help="new output directory (default: INPUT.disasm)"
    )
    parser.add_argument("--objdump", help="target SDK llvm-objdump")
    parser.add_argument(
        "--objcopy", help="target SDK llvm-objcopy (needed for a wrapper)"
    )
    parser.add_argument(
        "--device-section",
        help="explicit device ELF section when the wrapper has several",
    )
    parser.add_argument(
        "--device",
        choices=("vector", "cube"),
        help="fallback for scalar function names without mode suffixes",
    )
    parser.add_argument(
        "--rules",
        help="instruction classification JSON; default is instruction_rules.json beside this script",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="per-tool timeout in seconds (default: 120)",
    )
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] == "diff":
        return diff_main(argv[1:])
    parser = disassembly_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        summary = disassemble(
            args.input,
            args.out_dir or str(Path(args.input).resolve()) + ".disasm",
            objdump=args.objdump,
            objcopy=args.objcopy,
            device_section=args.device_section,
            rules_path=args.rules,
            device=args.device,
            timeout=args.timeout,
        )
        emit_json(summary)
        return 0
    except (OSError, ValueError) as exc:
        return emit_error(exc)


if __name__ == "__main__":
    sys.exit(main())
