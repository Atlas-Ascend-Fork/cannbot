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

"""Readable, per-function instruction statistics. Rules are data, not guesses."""

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re

from disasm_elf import DisassemblyError

DOMAINS = ("scalar", "simd", "simt")
REGISTER_BANKS = ("S", "P", "V")
GROUP_NAME = re.compile(r"[a-z][a-z0-9_]*")
RULE_OPCODE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*")
SECTION = re.compile(r"^Disassembly of section (.+):$")
ADDRESS = re.compile(r"^\s*([0-9a-fA-F]+):\s*(.*)$")
ENCODING = re.compile(
    r"(?:[0-9a-fA-F]{2}|[0-9a-fA-F]{8}|[0-9a-fA-F]{16}|[0-9a-fA-F]{32})"
)
MNEMONIC = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")
DATA_DIRECTIVES = {
    ".byte",
    ".short",
    ".word",
    ".long",
    ".quad",
    ".2byte",
    ".4byte",
    ".8byte",
}
KERNEL_STACK_SETUP = re.compile(
    r"X30\s*,\s*X29\s*,\s*#[+-]?(?:0x[0-9a-f]+|[0-9]+)", re.I
)
STACK_BASES = {"scalar": "X30", "simd": "S95", "simt": "R2"}


@dataclass(frozen=True)
class Instruction:
    pc: int
    size: int
    mnemonic: str
    operands: str
    line: int


class InstructionRules:
    """Explicit opcode rules per execution domain, with optional SIMD bank groups.

    JSON defines the categories; Python only interprets SIMD bank suffixes.
    complete=True rejects unmatched instructions, not missing legacy categories.
    """

    def __init__(self, data=None):
        data = {} if data is None else data
        allowed_keys = {"version", "complete", "scalar", "simd", "simt"}
        if not isinstance(data, dict) or set(data) - allowed_keys:
            raise DisassemblyError(
                "invalid_rules",
                "Rules must use version 1 and scalar/simd/simt domains.",
            )
        version = data.get("version", 1)
        if not isinstance(version, int) or isinstance(version, bool) or version != 1:
            raise DisassemblyError(
                "invalid_rules",
                "Rules must use version 1 and scalar/simd/simt domains.",
            )
        self.complete = data.get("complete", False)
        if not isinstance(self.complete, bool):
            raise DisassemblyError("invalid_rules", "rules.complete must be a boolean.")
        self.entries, self.available, self.groups = {}, {}, {}
        self.prefixes = {}
        for domain in DOMAINS:
            self.load_domain(domain, data.get(domain, {}))

    @staticmethod
    def decode_rule(entry, domain, group, category, group_bank):
        if isinstance(entry, str):
            opcode, bank = entry, group_bank
        elif (
            isinstance(entry, dict)
            and set(entry) == {"opcode", "bank"}
            and domain == "simd"
        ):
            opcode, bank = entry["opcode"], entry["bank"]
            if bank not in REGISTER_BANKS:
                raise DisassemblyError("invalid_rules", "SIMD bank must be S, P or V.")
            if group_bank is not None and bank != group_bank:
                raise DisassemblyError(
                    "invalid_rules",
                    f"Bank conflicts with {domain}.{group}.",
                )
        else:
            raise DisassemblyError(
                "invalid_rules",
                f"Invalid opcode entry in {domain}.{category}.",
            )
        if not isinstance(opcode, str) or not RULE_OPCODE.fullmatch(opcode):
            raise DisassemblyError(
                "invalid_rules",
                f"Invalid opcode in {domain}.{group}: {opcode!r}.",
            )
        return opcode, bank

    @staticmethod
    def split_group(domain, group):
        if domain == "simd" and group.endswith(("_s", "_p", "_v")):
            category, suffix = group.rsplit("_", 1)
            return category, suffix.upper()
        return group, None

    @classmethod
    def load(cls, path):
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise DisassemblyError(
                        "invalid_rules", f"Duplicate JSON key: {key}."
                    )
                result[key] = value
            return result

        return cls(
            json.loads(
                Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_pairs
            )
        )

    def load_domain(self, domain, groups):
        if not isinstance(groups, dict):
            raise DisassemblyError("invalid_rules", f"{domain} must be an object.")
        self.groups[domain] = tuple(groups)
        self.available[domain] = []
        self.entries[domain] = {}
        prefixes = {}
        for group, opcodes in groups.items():
            self.load_group(domain, group, opcodes, prefixes)
        # Specific forms win: LDVA before LD, IMAD.hi before IMAD.
        self.prefixes[domain] = sorted(
            prefixes.items(), key=lambda item: (-len(item[0]), item[0])
        )

    def load_group(self, domain, group, opcodes, prefixes):
        if not isinstance(group, str) or not GROUP_NAME.fullmatch(group):
            raise DisassemblyError(
                "invalid_rules", f"Invalid category name: {domain}.{group}."
            )
        category, group_bank = self.split_group(domain, group)
        if category not in self.available[domain]:
            self.available[domain].append(category)
        if not isinstance(opcodes, list):
            raise DisassemblyError(
                "invalid_rules", f"{domain}.{category} must be a list."
            )
        for entry in opcodes:
            opcode, bank = self.decode_rule(entry, domain, group, category, group_bank)
            self.add_rule(opcode, bank, group, domain, prefixes)

    def add_rule(self, opcode, bank, group, domain, prefixes):
        # Lower-case v2/v3 in table names is a version annotation,
        # e.g. VCADDv2 -> VCADD, VLOOPv2_V310 -> VLOOP_V310.
        # Keep ISA spellings such as F2FV2 and MOV_OUT_TO_L1_V2 intact.
        base_opcode = re.sub(r"(?<=[A-Za-z0-9])v[0-9]+(?=_|$)", "", opcode)
        opcode = opcode.upper()
        if opcode in self.entries[domain]:
            raise DisassemblyError(
                "invalid_rules", f"Duplicate rule for {domain}.{opcode}."
            )
        rule = (group, bank)
        self.entries[domain][opcode] = rule
        for prefix in (opcode, base_opcode.upper()):
            if prefix in prefixes and prefixes[prefix] != rule:
                raise DisassemblyError(
                    "invalid_rules",
                    f"Conflicting prefix for {domain}.{prefix}.",
                )
            prefixes[prefix] = rule

    def lookup(self, domain, mnemonic):
        """Match the mnemonic's beginning, only in the function's domain.

        The parser already removed addresses, encodings and operands. Never
        search the full disassembly line or borrow a rule from another domain.
        """
        opcode = mnemonic.upper()
        for prefix, rule in self.prefixes[domain]:
            if opcode.startswith(prefix):
                return rule
        return None


def parse_disassembly(text, layout):
    """Attribute instructions using ELF ranges, ignoring objdump's alias labels.

    Every mapped code byte inside a function must be decoded exactly once.
    A successful objdump exit alone is not evidence of successful decoding.
    """
    instructions = {function.name: [] for function in layout.functions}
    section = None
    previous = {}
    formats = re.findall(r"\bfile format\s+(\S+)", text)
    if not formats or set(formats) != {"elf64-hiipu"}:
        raise DisassemblyError(
            "unsupported_disassembly_format", "objdump must report only elf64-hiipu."
        )
    for number, line in enumerate(text.splitlines(), 1):
        match = SECTION.fullmatch(line.strip())
        if match:
            section = match[1]
            continue
        match = ADDRESS.fullmatch(line)
        if not match:
            continue
        pc, body = int(match[1], 16), match[2]
        function = layout.function_at(section, pc)
        if function is None:
            continue  # Alignment bytes outside STT_FUNC ranges are not functions.
        ranges = layout.code_ranges(function)
        code_range = next(((a, b) for a, b in ranges if a <= pc < b), None)
        if code_range is None:
            continue  # $d data is deliberately not counted as instructions.
        decoded = decode_instruction(body, section, pc, number, line)
        if (
            pc < previous.get(function.name, function.start)
            or pc + decoded.size > code_range[1]
        ):
            raise DisassemblyError(
                "decode_failed",
                f"Overlapping or out-of-range instruction at {section}:0x{pc:x}.",
            )
        previous[function.name] = pc + decoded.size
        instructions[function.name].append(decoded)
    check_decode_coverage(layout, instructions)
    return instructions


def valid_mnemonic(name):
    return MNEMONIC.fullmatch(name) and name not in DATA_DIRECTIVES


def decode_instruction(body, section, pc, number, line):
    parts = body.split()
    encoding = []
    while parts and ENCODING.fullmatch(parts[0]):
        encoding.append(parts.pop(0))
    if not encoding or not parts or not valid_mnemonic(parts[0]):
        raise DisassemblyError(
            "decode_failed",
            f"Cannot decode mapped code at {section}:0x{pc:x}, objdump line {number}: {line.strip()}",
        )
    size = sum(len(part) // 2 for part in encoding)
    return Instruction(pc, size, parts[0], " ".join(parts[1:]), number)


def check_decode_coverage(layout, instructions):
    for function in layout.functions:
        decoded = instructions[function.name]
        if not decoded:
            raise DisassemblyError(
                "decode_failed", f"No instructions decoded for {function.name}."
            )
        for start, end in layout.code_ranges(function):
            check_decoded_range(function, decoded, start, end)


def check_decoded_range(function, decoded, start, end):
    cursor = start
    for instruction in decoded:
        if not start <= instruction.pc < end:
            continue
        if instruction.pc != cursor:
            raise DisassemblyError(
                "decode_failed",
                f"Undecoded code in {function.name} at 0x{cursor:x}; refusing partial statistics.",
            )
        cursor += instruction.size
    if cursor != end:
        raise DisassemblyError(
            "decode_failed",
            f"Undecoded code in {function.name} at 0x{cursor:x}; refusing partial statistics.",
        )


def function_kind(name, first_instruction_size, device_override=None):
    """bluseatar's naming rules; spelling differences are normalized in output."""
    # $local is an alias suffix, not part of the function's execution mode.
    clean = name.split("$", 1)[0]
    if re.search(r"_mix_aic$", clean):
        return "kernel", "cube", "scalar"
    if re.search(r"_mix_aiv$", clean):
        return "kernel", "vector", "scalar"
    if re.search(r"\.vector\.thread(?:\.|$)", clean):
        return "simdvf", "vector", "simd"
    if re.search(r"(?:^|[._])simt_entry(?:[._]|$)", clean):
        return "simtvf", "vector", "simt"
    if first_instruction_size >= 8:
        if re.search(r"\.cube(?:\.|$)", clean) or device_override == "cube":
            raise DisassemblyError(
                "function_mode_conflict",
                f"{name} looks like SIMT code but is marked cube.",
            )
        return "simtsubfunc", "vector", "simt"
    if re.search(r"\.vector(?:\.|$)", clean):
        return "scalarSubfunc", "vector", "scalar"
    if re.search(r"\.cube(?:\.|$)", clean):
        return "scalarSubfunc", "cube", "scalar"
    return "scalarSubfunc", device_override, "scalar"


def has_kernel_prologue(instructions, rules):
    """Find bluseatar's ADDI X30, X29, #imm in the scalar entry block.

    Stop at the first control-flow instruction instead of searching the body
    or guessing how many instructions a compiler's prologue should contain.
    """
    for instruction in instructions:
        if instruction.mnemonic.upper().split(".", 1)[
            0
        ] == "ADDI" and KERNEL_STACK_SETUP.fullmatch(instruction.operands.strip()):
            return True
        rule = rules.lookup("scalar", instruction.mnemonic)
        if rule is not None and rules.split_group("scalar", rule[0])[0] == "branch":
            break
    return False


def stack_access(operands, domain):
    """Count bracketed stack bases: scalar X30, SIMD S95, SIMT R2.

    This is a stack-access count, not a claim that each access is a spill.
    """
    register = STACK_BASES[domain]
    pattern = rf"\[\s*{register}(?=\s*(?:\]|[,+\-]))"
    return bool(re.search(pattern, operands, re.I))


def count_instructions(instructions, rules, domain):
    histogram, pending = Counter(), Counter()
    counts, group_counts = Counter(), Counter()
    load_stack = store_stack = 0
    for instruction in instructions:
        histogram[instruction.mnemonic] += 1
        rule = rules.lookup(domain, instruction.mnemonic)
        if rule is None:
            pending[instruction.mnemonic] += 1
            continue
        group, _ = rule
        category, _ = rules.split_group(domain, group)
        group_counts[group] += 1
        counts[category] += 1
        if category == "load" and stack_access(instruction.operands, domain):
            load_stack += 1
        if category == "store" and stack_access(instruction.operands, domain):
            store_stack += 1
    return (
        classification_metrics(histogram, pending, sum(counts.values())),
        counts,
        group_counts,
        load_stack,
        store_stack,
    )


def classification_metrics(histogram, pending, classified):
    return {
        "instructionCounts": dict(sorted(histogram.items())),
        "classification": {
            "complete": not pending,
            "classifiedInst": classified,
            "pendingInst": sum(pending.values()),
            "pendingMnemonics": dict(sorted(pending.items())),
        },
    }


def analyze_function(function, instructions, rules, device_override=None):
    kind, device, domain = function_kind(
        function.name, instructions[0].size, device_override
    )
    if kind == "scalarSubfunc" and has_kernel_prologue(instructions, rules):
        kind = "kernel"
        device = device or "vector/cube"
    metrics, counts, group_counts, load_stack, store_stack = count_instructions(
        instructions, rules, domain
    )
    pending = metrics["classification"]["pendingMnemonics"]
    if rules.complete and pending:
        raise DisassemblyError(
            "incomplete_rules",
            f"Complete rules do not cover {function.name}: {', '.join(sorted(pending))}.",
        )
    available = rules.available[domain]
    result = {
        "functype": kind,
        "device": device,
        "instructionDomain": domain,
        "pc": function.start,
        "pcHex": hex(function.start),
        "section": function.section,
        "size": function.end - function.start,
        "aliases": list(function.aliases),
        "instnumber": len(instructions),
        # Exact JSON keys remain visible; common counters aggregate SIMD banks.
        "categoryCounts": {
            group: group_counts[group] for group in rules.groups[domain]
        },
        **{
            ("mteinstnumber" if category == "mte" else category + "inst"): counts[
                category
            ]
            for category in available
            if category not in ("load", "store")
        },
        "ldinst": {
            "instnum": counts["load"] if "load" in available else None,
            "ldstackinst": load_stack if "load" in available else None,
        },
        "stinst": {
            "instnum": counts["store"] if "store" in available else None,
            "ststackinst": store_stack if "store" in available else None,
        },
        **metrics,
    }
    return result


def analyze_functions(layout, instructions, rules, device_override=None):
    data = {
        function.name: analyze_function(
            function, instructions[function.name], rules, device_override
        )
        for function in layout.functions
    }
    kinds = Counter(item["functype"] for item in data.values())
    return {
        "totalinst": sum(item["instnumber"] for item in data.values()),
        "kernelnumber": kinds["kernel"],
        "simdvfnum": kinds["simdvf"],
        "simtvfnum": kinds["simtvf"] + kinds["simtsubfunc"],
        "simtentrynum": kinds["simtvf"],
        "simtsubfuncnum": kinds["simtsubfunc"],
        "subfuncnum": kinds["scalarSubfunc"],
        "functionData": data,
    }
