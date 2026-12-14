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

"""Small ELF reader for device intake. No disassembly and no instruction guesses here."""

from bisect import bisect_right
from dataclasses import dataclass
import re
import struct

DEVICE_MACHINE = 0x1029  # elf64-hiipu, as recorded in the device ELF header.
MAPPING_NAME = re.compile(r"^\$([a-z])(?:[.$].*)?$")
CODE_MAPPINGS = {"t", "x", "k"}


class DisassemblyError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Section:
    index: int
    name: str
    kind: int
    flags: int
    address: int
    offset: int
    size: int
    link: int
    entry_size: int


@dataclass(frozen=True)
class Symbol:
    name: str
    kind: int
    section: int
    address: int
    size: int


@dataclass(frozen=True)
class Function:
    name: str
    aliases: tuple
    section: str
    start: int
    end: int


class ElfFile:
    """Read the ELF64 section/symbol tables needed to keep decoding honest."""

    def __init__(self, data):
        self.data = data
        if len(data) < 64 or data[:4] != b"\x7fELF":
            raise DisassemblyError(
                "unsupported_container",
                "Not an ELF64 file. Supply the device .o or a supported ELF wrapper; "
                "proprietary fatbin layouts need an adapter.",
            )
        if data[4] != 2 or data[5] not in (1, 2) or data[6] != 1:
            raise DisassemblyError(
                "unsupported_elf", "Only ELF64 with a valid byte order is supported."
            )
        self.order = "<" if data[5] == 1 else ">"
        header = self.unpack("HHIQQQIHHHHHH", 16)
        self.kind, self.machine = header[:2]
        offset, entry_size, count, names_index = (
            header[5],
            header[10],
            header[11],
            header[12],
        )
        if not offset or entry_size < 64:
            raise DisassemblyError(
                "missing_sections",
                "ELF section headers are absent; use the unstripped device object.",
            )
        self.sections = self.read_sections(offset, entry_size, count, names_index)

    @staticmethod
    def string(table, offset):
        end = table.find(b"\0", offset)
        if offset >= len(table) or end < 0:
            raise DisassemblyError("invalid_elf", "Invalid ELF string-table entry.")
        return table[offset:end].decode("utf-8", errors="strict")

    def read_sections(self, offset, entry_size, count, names_index):
        first = self.unpack("IIQQQQIIQQ", offset)
        count = count or first[5]
        names_index = first[6] if names_index == 0xFFFF else names_index
        if not count or names_index >= count:
            raise DisassemblyError("invalid_elf", "Invalid ELF section table.")
        self.slice(offset, entry_size * count)
        rows = [
            self.unpack("IIQQQQIIQQ", offset + i * entry_size) for i in range(count)
        ]
        names = self.slice(rows[names_index][4], rows[names_index][5])
        sections = []
        for index, row in enumerate(rows):
            name, kind, flags, address, pos, size, link, _, _, stride = row
            if kind not in (0, 8):  # NULL / NOBITS have no file payload.
                self.slice(pos, size)
            sections.append(
                Section(
                    index,
                    self.string(names, name),
                    kind,
                    flags,
                    address,
                    pos,
                    size,
                    link,
                    stride,
                )
            )

        return sections

    def slice(self, offset, size):
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise DisassemblyError(
                "invalid_elf", "ELF table or section extends past the end of the file."
            )
        end = offset + size
        return self.data[offset:end]

    def unpack(self, fmt, offset):
        size = struct.calcsize(self.order + fmt)
        return struct.unpack(self.order + fmt, self.slice(offset, size))

    def payload(self, section):
        return (
            b"" if section.kind in (0, 8) else self.slice(section.offset, section.size)
        )

    def symbols(self):
        symbols = []
        for section in self.sections:
            if (
                section.kind != 2
            ):  # SHT_SYMTAB; .dynsym cannot replace stripped local mappings.
                continue
            if (
                section.link >= len(self.sections)
                or section.entry_size < 24
                or section.size % section.entry_size
            ):
                raise DisassemblyError("invalid_elf", "Invalid ELF symbol table.")
            strings = self.payload(self.sections[section.link])
            for offset in range(
                section.offset, section.offset + section.size, section.entry_size
            ):
                name, info, _, index, address, size = self.unpack("IBBHQQ", offset)
                if index == 0xFFFF:
                    raise DisassemblyError(
                        "unsupported_elf",
                        "Extended symbol section indices are not supported yet.",
                    )
                symbols.append(
                    Symbol(self.string(strings, name), info & 15, index, address, size)
                )
        return symbols

    def device_sections(self):
        """Only select a section whose payload is itself a complete device ELF."""
        found = []
        for section in self.sections:
            payload = self.payload(section)
            if not payload.startswith(b"\x7fELF"):
                continue
            try:
                child = ElfFile(payload)
            except DisassemblyError:
                continue
            if child.machine == DEVICE_MACHINE:
                found.append(section)
        return found


class DeviceLayout:
    """Function boundaries and mapping spans come from ELF, not objdump labels."""

    def __init__(self, elf):
        if elf.machine != DEVICE_MACHINE:
            raise DisassemblyError(
                "not_device_elf",
                "Expected an elf64-hiipu device ELF (e_machine=0x1029).",
            )
        sections = [s for s in elf.sections if s.flags & 4 and s.size]
        if not sections:
            raise DisassemblyError(
                "no_code", "The device ELF has no executable sections."
            )
        if len({s.name for s in sections}) != len(sections):
            raise DisassemblyError(
                "duplicate_section",
                "Executable sections have duplicate names; objdump text cannot identify them unambiguously.",
            )
        symbols = elf.symbols()
        self.spans, self.mapping_symbols, self.functions = {}, [], []
        for section in sections:
            markers = self.read_markers(section, symbols)
            self.set_spans(section, markers)
            groups = self.group_symbols(section, symbols)
            self.add_functions(section, groups)
        names = [f.name for f in self.functions]
        if len(names) != len(set(names)):
            raise DisassemblyError(
                "duplicate_function_name",
                "Different functions have the same name. They cannot safely share a functionData key.",
            )
        self.functions.sort(key=lambda f: (f.section, f.start, f.name))
        self.by_section = {}
        for function in self.functions:
            self.by_section.setdefault(function.section, []).append(function)
        self.function_starts = {
            s: [f.start for f in fs] for s, fs in self.by_section.items()
        }

    @staticmethod
    def group_symbols(section, symbols):
        groups = {}
        for symbol in symbols:
            if symbol.section == section.index and symbol.kind == 2 and symbol.name:
                groups.setdefault(symbol.address, []).append(symbol)
        if not groups:
            raise DisassemblyError(
                "missing_function_symbols",
                f"{section.name} has no named function symbols. Supply the unstripped device object.",
            )
        return groups

    def read_markers(self, section, symbols):
        markers = {}
        for symbol in symbols:
            match = MAPPING_NAME.fullmatch(symbol.name)
            if symbol.section != section.index or not match:
                continue
            marker = match[1]
            if marker not in CODE_MAPPINGS | {"d"}:
                raise DisassemblyError(
                    "unsupported_mapping",
                    f"Unrecognized mapping symbol {symbol.name} in {section.name}.",
                )
            if not section.address <= symbol.address <= section.address + section.size:
                raise DisassemblyError(
                    "invalid_mapping",
                    f"Mapping symbol {symbol.name} is outside {section.name}.",
                )
            if symbol.address in markers and markers.get(symbol.address) != marker:
                raise DisassemblyError(
                    "invalid_mapping",
                    f"Conflicting mapping symbols at {section.name}:0x{symbol.address:x}.",
                )
            markers[symbol.address] = marker
            self.mapping_symbols.append(
                {"name": symbol.name, "section": section.name, "pc": symbol.address}
            )
        if not markers or min(markers) != section.address:
            raise DisassemblyError(
                "missing_mapping_symbols",
                f"{section.name} has no mapping at its start. Local $t/$x/$k and $d symbols may have been stripped. "
                "Rebuild preserving them; do not invent mappings or force disassembly.",
            )
        return markers

    def set_spans(self, section, markers):
        starts = sorted(markers)
        self.spans[section.name] = [
            (
                start,
                starts[i + 1]
                if i + 1 < len(starts)
                else section.address + section.size,
                markers[start],
            )
            for i, start in enumerate(starts)
        ]

    def add_functions(self, section, groups):
        addresses = sorted(groups)
        previous_end = section.address
        for i, (start, aliases) in enumerate(sorted(groups.items())):
            sizes = {s.size for s in aliases if s.size}
            if len(sizes) > 1:
                raise DisassemblyError(
                    "ambiguous_function",
                    f"Function aliases at 0x{start:x} have different sizes.",
                )
            end = (
                start + next(iter(sizes))
                if sizes
                else (
                    addresses[i + 1]
                    if i + 1 < len(addresses)
                    else section.address + section.size
                )
            )
            if (
                start < previous_end
                or end <= start
                or end > section.address + section.size
            ):
                raise DisassemblyError(
                    "invalid_function_range",
                    f"Overlapping or invalid function range at {section.name}:0x{start:x}.",
                )
            # Public spelling wins over a compiler-generated $local alias.
            names = sorted({s.name for s in aliases}, key=lambda n: ("$local" in n, n))
            self.functions.append(
                Function(names[0], tuple(names[1:]), section.name, start, end)
            )
            previous_end = end

    def function_at(self, section, pc):
        functions = self.by_section.get(section, [])
        index = bisect_right(self.function_starts.get(section, []), pc) - 1
        if index >= 0 and pc < functions[index].end:
            return functions[index]
        return None

    def code_ranges(self, function):
        return [
            (max(start, function.start), min(end, function.end))
            for start, end, kind in self.spans[function.section]
            if kind != "d" and start < function.end and end > function.start
        ]
