# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Compare an explicit CRC work group to one core's completed msProf simulator trace."""

import argparse
import json
import re
import struct
import sys
from collections import Counter
from pathlib import Path

from cost_model.cli import parse_handoff
from cost_model.cli_output import console_logger, write_json_line
from cost_model.graph import DTYPE_BYTES
from cost_model.operations import VECTOR_APIS
from cost_model.plan import CasePlan
from cost_model.profile import file_digest

DMA = {"MOV_OUT_TO_UB": "GM->UB", "MOV_UB_TO_OUT": "UB->GM"}
VECTOR = {api.upper(): op for op, (api, _) in VECTOR_APIS.items()}
LINE = re.compile(
    r"\[info\]\s+\[(\d+)\]\s+\(PC: (0x[0-9a-fA-F]+)\)\s+(\w+)\s*:"
    r"\s*\(Binary: (0x[0-9a-fA-F]+)\)\s+(\w+)\s*(.*)"
)


def device_text(binary, symbol):
    if (
        binary[:6] != b"\x7fELF\x02\x01"
        or struct.unpack_from("<H", binary, 18)[0] != 4137
    ):
        raise ValueError("expected a little-endian ELF64 Ascend device image")
    (offset,) = struct.unpack_from("<Q", binary, 40)
    size, count, names_index = struct.unpack_from("<HHH", binary, 58)
    if (
        size != 64
        or not 0 <= names_index < count
        or offset + size * count > len(binary)
    ):
        raise ValueError("invalid ELF section headers")
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", binary, offset + i * size)
        for i in range(count)
    ]

    def contents(section):
        pos, length = section[4:6]
        if pos + length > len(binary):
            raise ValueError("truncated ELF section")
        return binary[pos: pos + length]

    names = contents(sections[names_index])
    text_index = next(
        (
            i
            for i, s in enumerate(sections)
            if names[s[0]:].split(b"\0", 1)[0] == b".text"
        ),
        None,
    )
    for section in sections:
        if section[1] != 2 or section[9] != 24:
            continue
        strings = contents(sections[section[6]])
        for name, _, _, idx, address, _ in struct.iter_unpack(
            "<IBBHQQ", contents(section)
        ):
            if (
                idx == text_index
                and strings[name:].split(b"\0", 1)[0] == symbol.encode()
            ):
                return contents(sections[idx]), address - sections[idx][3]
    raise ValueError(f"device image has no text symbol {symbol!r}")


def expected_events(group):
    events, unsupported = [], set()
    for steps, repeat in ((group.steps, group.tiles_per_core), (group.tail_steps, 1)):
        tile = []
        for step in steps:
            key = step.primitive
            if key.op in DMA.values():
                tile.append(f"{key.op} {key.elements * DTYPE_BYTES[key.dtype]} B")
            elif key.op == "ScalarControl" and key.path == "barrier_all":
                tile.append("BAR ALL")
            elif key.op in VECTOR.values():
                tile.append(key.op)
            elif key.op != "Sync":
                unsupported.add(key.op)
        events.extend(tile * repeat)
    return events, unsupported


def epochs(events):
    groups = [Counter()]
    for event in events:
        if event == "BAR ALL":
            groups.append(Counter())
        else:
            groups[-1][event] += 1
    return groups


def _matches_instruction_word(address, code, word):
    if address < 0 or address + 4 > len(code) or address % 4:
        return False
    return int.from_bytes(code[address: address + 4], "little") == int(word, 16)


def _decode_trace_events(group, trace, base, code, entry):
    evidence, unsupported = [], set()
    expected, gaps = expected_events(group)
    first_pc, ended, matched_words = None, False, 0
    for line in trace.splitlines():
        match = LINE.fullmatch(line.strip())
        if not match:
            if "(PC:" in line or "(Binary:" in line:
                raise ValueError("unrecognized instruction record")
            continue
        tick, pc, pipe, word, op, args = match.groups()
        address = int(pc, 16) - base
        if first_pc is None:
            first_pc = address
        if not _matches_instruction_word(address, code, word):
            raise ValueError(f"machine word at {pc} does not match the compiled image")
        matched_words += 1
        ended |= op == "END" and pipe == "FC"
        if op in DMA:
            xm = re.search(r"\bXM:X\d+=(0x[0-9a-fA-F]+|\d+)", args)
            if not xm:
                unsupported.add(op + " descriptor")
                continue
            descriptor = int(xm[1], 0)
            blocks = (descriptor >> 4) & 0xFFF
            units = (descriptor >> 16) & 0xFFFF
            event = f"{DMA[op]} {blocks * units * 32} B"
        elif op == "BAR" and pipe == "ALL":
            event = "BAR ALL"
        elif pipe == "VEC" and op in VECTOR:
            event = VECTOR[op]
        else:
            if pipe in {
                "MTE1",
                "MTE2",
                "MTE3",
                "FIXPIPE",
                "CUBE",
                "VEC",
            } and op not in {"BAR", "SET_FLAG", "WAIT_FLAG", "MOVEMASK", "NOP"}:
                unsupported.add(op)
            continue
        evidence.append({"event": event, "pc": pc, "tick": int(tick)})
    if first_pc != entry or not ended:
        raise ValueError(
            "trace must start at the named symbol and contain kernel completion"
        )
    return evidence, unsupported, expected, gaps, matched_words


def audit(group, trace, binary, symbol, base):
    code, entry = device_text(binary, symbol)
    evidence, unsupported, expected, gaps, matched_words = _decode_trace_events(
        group, trace, base, code, entry
    )
    observed = [r["event"] for r in evidence]
    wanted, actual = epochs(expected), epochs(observed)
    gaps.update(unsupported)
    diffs = []
    for i in range(max(len(wanted), len(actual))):
        a = wanted[i] if i < len(wanted) else Counter()
        b = actual[i] if i < len(actual) else Counter()
        if a != b or i >= min(len(wanted), len(actual)):
            diffs.append({"epoch": i, "missing": dict(a - b), "extra": dict(b - a)})
    return {
        "status": "inconclusive"
        if gaps or not expected
        else "mismatch"
        if diffs
        else "matched",
        "scope": "GM/UB payload bytes, vector op counts and full-pipe barrier epochs on one core",
        "checked_instruction_words": matched_words,
        "unsupported": sorted(gaps),
        "differences": diffs,
        "expected": expected,
        "observations": evidence,
    }


def main():
    errors = console_logger(__name__, sys.stderr)
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("plan", "binary", "trace", "pc-base-file"):
        p.add_argument("--" + key, type=Path, required=True)
    for key in ("variant", "case", "symbol"):
        p.add_argument("--" + key, required=True)
    for key in ("phase", "group"):
        p.add_argument("--" + key, type=int, default=0)
    args = p.parse_args()
    try:
        document = json.loads(args.plan.read_text(encoding="utf-8"))
        plans = {v.name: v for v in parse_handoff(document.get("plan", document))}
        case = {c.name: c for c in plans[args.variant].cases}[args.case]
        if not isinstance(case, CasePlan) or min(args.phase, args.group) < 0:
            raise ValueError(
                "expected an explicit case and nonnegative phase/group indices"
            )
        group = case.phases[args.phase].groups[args.group]
        result = audit(
            group,
            args.trace.read_text(),
            args.binary.read_bytes(),
            args.symbol,
            int(args.pc_base_file.read_text().strip(), 0),
        )
        result.update(
            binary_sha256=file_digest(args.binary),
            trace_sha256=file_digest(args.trace),
            plan_sha256=file_digest(args.plan),
            symbol=args.symbol,
            variant=args.variant,
            case=args.case,
            phase=args.phase,
            group=args.group,
        )
        write_json_line(result, sys.stdout, indent=2)
        return 0 if result["status"] == "matched" else 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, struct.error) as exc:
        errors.error(f"trace audit failed: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
