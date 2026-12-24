# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Read directories and the 160/164-byte npu-rep layouts without extracting the tree."""

import io
import os
import sqlite3
import struct
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

MAGIC = b"npu-rep\0"
SQLITE = b"SQLite format 3\0"
DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
HEAD = struct.Struct("<8sIHHIIIQ")
# FileInfo layout, type of a nested archive. Type 6 has different meanings.
LAYOUTS = {
    160: (struct.Struct("<8s128sHHIQQ"), 1),
    164: (struct.Struct("<8s128sIIIQQ"), 6),
}
MAX_ENTRIES = 65536
MAX_DEPTH = 64
MAX_BYTES = 64 * 1024 * 1024


class _MemberStream(io.RawIOBase):
    """Each stream gets its own cursor, bounded by the member's byte range."""

    def __init__(self, source, offset, size):
        self.source, self.offset, self.left = source, offset, size

    def readable(self):
        return True

    def readinto(self, buf):
        if not self.left or not buf:
            return 0
        data = os.pread(self.source.fileno(), min(len(buf), self.left), self.offset)
        if not data:
            raise ValueError("truncated member")
        buf[: len(data)] = data
        self.left -= len(data)
        self.offset += len(data)
        return len(data)


class Leaf:
    """A directory or a single nested operator. Never mix files across leaves."""

    def __init__(
        self, path, files, directory=None, stream=None, offsets=None, databases=()
    ):
        self.path = path
        self.files = files
        self.directory = directory
        self._stream = stream
        self._offsets = offsets
        self._databases = databases

    def is_sqlite(self, name):
        return name in self._databases or name.lower().endswith(DB_SUFFIXES)

    def open(self, name):
        size = self.files[name]
        if self.directory is not None:
            return (self.directory / name).open("rb")
        return io.BufferedReader(_MemberStream(self._stream, self._offsets[name], size))

    def read(self, name, *, max_bytes=MAX_BYTES):
        size = self.files[name]
        if size > max_bytes:
            raise ValueError(f"{name} exceeds {max_bytes} bytes")
        with self.open(name) as stream:
            data = stream.read(size + 1)
        if len(data) != size:
            raise ValueError(f"{name} changed while reading")
        return data


class Archive:
    """Read-only inventory. Unread subtrees are reported in issues."""

    def __init__(self, path):
        self.path = Path(path).resolve(strict=True)
        self.leaves = []
        self.issues = []
        self.header = {}
        self.signature = b""
        self.kind = None
        self.file_kind = None
        self.scan_bytes = 0
        self._remaining = MAX_ENTRIES
        self._stream = None

    def __enter__(self):
        if self.path.is_dir():
            self.kind = "directory"
            self._directories()
        elif self.path.is_file():
            self.kind = "file"
            try:
                self._stream = self.path.open("rb", buffering=0)
                size = os.fstat(self._stream.fileno()).st_size
                self.signature = magic = self._read(0, min(8, size))
                if magic == MAGIC:
                    self.kind = "npu-rep"
                    self._walk(0, size, ".", 0, magic)
                elif magic == b"cann-rep":
                    self.kind = "cann-rep"
                    self.issues.append("classic cann-rep layout, not decoded")
                else:
                    self._single_file(size, magic)
            except (ValueError, OSError) as exc:
                self.issues.append(str(exc))
        else:
            raise ValueError("expected a regular file or directory")
        return self

    def __exit__(self, *args):
        if self._stream:
            self._stream.close()

    def _single_file(self, size, magic):
        databases = ()
        if magic == SQLITE[:8] and size >= 16 and self._read(8, 8) == SQLITE[8:]:
            self.file_kind = "sqlite"
            databases = (self.path.name,)
        elif magic.startswith(b"\x1f\x8b"):
            self.file_kind = "gzip"
        self.leaves.append(
            Leaf(".", {self.path.name: size}, self.path.parent, databases=databases)
        )

    def _directories(self):
        pending = [self.path]
        while pending:
            current = pending.pop()
            rel = current.relative_to(self.path)
            files = {}
            try:
                with os.scandir(current) as items:
                    self._scan_directory(items, rel, files, pending)
            except OSError as exc:
                self.issues.append(str(exc))
            if files:
                self.leaves.append(Leaf(str(rel), dict(sorted(files.items())), current))
        self.leaves.sort(key=lambda leaf: leaf.path)

    def _scan_directory(self, items, rel, files, pending):
        for entry in items:
            self._remaining -= 1
            if self._remaining < 0:
                self.issues.append("directory entry budget reached")
                pending.clear()
                break
            if entry.is_file(follow_symlinks=False):
                files[entry.name] = entry.stat(follow_symlinks=False).st_size
            elif entry.is_dir(follow_symlinks=False):
                if len(rel.parts) < MAX_DEPTH:
                    pending.append(Path(entry.path))
                else:
                    self.issues.append(f"{rel}: directory depth limit")
            elif entry.is_symlink():
                self.issues.append(f"skipped symlink {rel / entry.name}")

    def _read(self, at, length):
        data = os.pread(self._stream.fileno(), length, at)
        self.scan_bytes += len(data)
        if len(data) != length:
            raise ValueError("truncated archive")
        return data

    def _read_header(self, at, size, depth, prefix):
        if depth >= MAX_DEPTH or size < HEAD.size:
            raise ValueError("nesting limit or truncated header")
        header = prefix + self._read(at + len(prefix), HEAD.size - len(prefix))
        magic, version, origin, head, count, width, reserved, total = HEAD.unpack(
            header
        )
        if not depth:
            self.header = {
                "version": version,
                "origin": origin,
                "header_bytes": head,
                "entry_bytes": width,
                "entries": count,
                "total_bytes": total,
            }
        if (magic, version, reserved) != (MAGIC, 65536, 0) or width not in LAYOUTS:
            raise ValueError("unrecognized npu-rep header or layout")
        end = head + width * count
        if total != size or head < HEAD.size or end > size:
            raise ValueError("inconsistent archive length")
        self._remaining -= count
        if self._remaining < 0:
            raise ValueError("archive entry budget reached")
        return head, width, end

    def _read_entries(self, at, size, path, depth, prefix):
        head, width, end = self._read_header(at, size, depth, prefix)
        entry, nested = LAYOUTS[width]
        entries = {}
        ranges = []
        directory = self._read(at + head, end - head)
        for record in entry.iter_unpack(directory):
            marker, raw, kind, reserved1, reserved2, length, offset = record
            name = raw.split(b"\0", 1)[0].decode("utf-8")
            invalid_record = (
                (marker, reserved1, reserved2) != (MAGIC, 0, 0)
                or b"\0" not in raw
                or name in entries
            )
            invalid_name = name in {"", ".", ".."} or "/" in name or "\\" in name
            invalid_range = offset < end or offset + length > size
            if invalid_record or invalid_name or invalid_range:
                raise ValueError(f"invalid archive member {name!r}")
            entries[name] = (offset, length, kind)
            ranges.append((offset, offset + length))
        gap = False
        for start, stop in sorted(ranges):
            if start < end:
                raise ValueError("overlapping member ranges")
            gap |= start != end
            end = stop
        if gap or size != end:
            self.issues.append(f"{path}: payload gaps, unreferenced bytes")
        return entries, width, nested

    def _walk(self, at, size, path, depth, prefix=b""):
        entries, width, nested = self._read_entries(at, size, path, depth, prefix)
        offsets, files = {}, {}
        db_names = set()
        for name, (offset, length, kind) in entries.items():
            if kind == nested:
                # Escape delimiter characters to keep each nested path unambiguous.
                key = name.replace("%", "%25").replace("!", "%21")
                sub = key if path == "." else f"{path}!{key}"
                try:
                    self._walk(at + offset, length, sub, depth + 1)
                except (ValueError, OSError) as exc:
                    self.issues.append(f"{sub}: {exc}")
            else:
                files[name] = length
                offsets[name] = at + offset
                if width == 160 and kind == 5:
                    db_names.add(name)
        if files or not entries:
            self.leaves.append(
                Leaf(
                    path,
                    files,
                    stream=self._stream,
                    offsets=offsets,
                    databases=db_names,
                )
            )


@contextmanager
def open_db(leaf, name, *, max_bytes=MAX_BYTES, steps=5_000_000):
    """Open a settled DB, without writing sidecars or importing the whole report."""
    if name not in leaf.files:
        raise ValueError(f"missing database {name}")
    if not leaf.files[name]:
        raise ValueError(f"empty database {name}")
    for suffix in ("-wal", "-journal"):
        key = name + suffix
        if leaf.directory is None:
            active = leaf.files.get(key, 0)
        else:
            side = leaf.directory / key
            active = side.exists() and side.stat().st_size
        if active:
            raise ValueError(f"{name}: pending {suffix} data, snapshot may be stale")

    with _connection(leaf, name, max_bytes) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        if steps is not None:

            def budget():
                nonlocal steps
                steps -= 1000
                return steps <= 0

            db.set_progress_handler(budget, 1000)
        yield db


@contextmanager
def _connection(leaf, name, max_bytes):
    if leaf.directory is not None:
        uri = (leaf.directory / name).as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            yield db
        return
    data = leaf.read(name, max_bytes=max_bytes)
    # A cleanly closed WAL database can retain mode 2 in its header. SQLite's
    # in-memory deserializer cannot read that format. Open only this member
    # as an immutable file after excluding pending sidecars in open_db().
    if hasattr(sqlite3.Connection, "deserialize") and data[18:20] != b"\x02\x02":
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(data)
            yield db
    else:  # Python 3.10 or SQLite built without deserialize
        with TemporaryDirectory() as d:
            local = Path(d) / "member.db"
            local.write_bytes(data)
            with closing(
                sqlite3.connect(local.as_uri() + "?mode=ro&immutable=1", uri=True)
            ) as db:
                yield db
