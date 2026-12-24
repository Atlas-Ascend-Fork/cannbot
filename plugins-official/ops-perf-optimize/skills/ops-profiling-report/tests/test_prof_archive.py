# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Small independent wire fixtures for the read-only archive boundary."""

import io
import sqlite3
import struct
from contextlib import closing

import pytest
from prof_archive import Archive, open_db


def pack(*items, width=160, extension=b""):
    magic = b"npu-rep\0"
    head = 36 + len(extension)
    offset = head + width * len(items)
    rows, payload = [], bytearray()
    for name, kind, data in items:
        rows.append(
            struct.pack(
                "<8s128sHHIQQ" if width == 160 else "<8s128sIIIQQ",
                magic,
                name.encode(),
                kind,
                0,
                0,
                len(data),
                offset,
            )
        )
        payload.extend(data)
        offset += len(data)
    header = struct.pack(
        "<8sIHHIIIQ", magic, 65536, 1, head, len(rows), width, 0, offset
    )
    return header + extension + b"".join(rows) + payload


@pytest.mark.parametrize("width,nested,csv_kind", [(160, 1, 4), (164, 6, 1)])
def test_nested_streams_and_partial_recovery(tmp_path, width, nested, csv_kind):
    a = b"a" * (2 * io.DEFAULT_BUFFER_SIZE + 3)
    b = b"b" * (2 * io.DEFAULT_BUFFER_SIZE + 7)
    leaf = pack(("a.csv", csv_kind, a), ("b.csv", csv_kind, b), width=width)
    inner = pack(("broken", nested, b"invalid"), ("ok", nested, leaf), width=width)
    path = tmp_path / "renamed.dat"
    path.write_bytes(pack(("one", nested, inner), width=width))
    with Archive(path) as archive:
        assert archive.kind == "npu-rep"
        assert any("one!broken" in issue for issue in archive.issues)
        (item,) = archive.leaves
        assert item.path == "one!ok"
        assert item.files == {"a.csv": len(a), "b.csv": len(b)}
        assert archive.scan_bytes <= 3 * 36 + 5 * width + len(b"invalid")
        with item.open("a.csv") as first, item.open("b.csv") as second:
            assert first.read(31) == a[:31]
            assert second.read(97) == b[:97]
            assert first.read() == a[31:]
            assert second.read() == b[97:]
        with pytest.raises(ValueError):
            item.read("a.csv", max_bytes=16)
    assert list(tmp_path.iterdir()) == [path]


def test_empty_archive_and_extended_header(tmp_path):
    path = tmp_path / "empty.npu-rep"
    path.write_bytes(pack())
    with Archive(path) as archive:
        assert not archive.issues
        assert archive.leaves[0].files == {}
    path.write_bytes(pack(("objdump.txt", 6, b"abc"), extension=b"more"))
    with Archive(path) as archive:
        assert not archive.issues
        assert archive.leaves[0].read("objdump.txt") == b"abc"


@pytest.mark.parametrize(
    "at,fmt,value",
    [
        (8, "I", 65537),
        (20, "I", 159),
        (14, "H", 32),
        (36, "B", 0),
        (36 + 152, "Q", 17),
        (36 + 144, "Q", 2**60),
        (36 + 160 + 152, "Q", 36 + 320 + 1),
        (36 + 8, "128s", b"../x"),
        (36 + 8, "128s", b"b.csv"),
    ],
)
def test_bad_metadata_never_exposes_members(tmp_path, at, fmt, value):
    raw = bytearray(pack(("a.csv", 4, b"abc"), ("b.csv", 4, b"def")))
    struct.pack_into("<" + fmt, raw, at, value)
    path = tmp_path / "damaged.npu-rep"
    path.write_bytes(raw)
    with Archive(path) as archive:
        assert archive.issues and not archive.leaves


@pytest.mark.parametrize("n", [8, 35, 50, -1])
def test_truncation(tmp_path, n):
    path = tmp_path / "partial.npu-rep"
    path.write_bytes(pack(("a.csv", 4, b"abc"))[:n])
    with Archive(path) as archive:
        assert archive.issues and not archive.leaves


def test_file_does_not_scan_siblings_or_follow_links(tmp_path):
    source = tmp_path / "record.csv"
    source.write_bytes(b"a,b\n1,2\n")
    (tmp_path / "other").write_bytes(b"ignored")
    (tmp_path / "loop").symlink_to(tmp_path, target_is_directory=True)
    with Archive(source) as archive:
        assert archive.leaves[0].files == {"record.csv": 8}
        assert not archive.issues
    with Archive(tmp_path) as archive:
        assert archive.leaves[0].files == {"record.csv": 8, "other": 7}
        assert any("loop" in issue for issue in archive.issues)


@pytest.mark.parametrize("mode", ["file", "directory", "embedded", "fallback"])
@pytest.mark.parametrize("suffix", ["-journal", "-wal"])
def test_db_is_read_only_and_checks_pending_writes(tmp_path, mode, suffix, monkeypatch):
    dbfile = tmp_path / "summary.db"
    with closing(sqlite3.connect(dbfile)) as conn, conn:
        conn.execute("CREATE TABLE sample(value INTEGER)")
        conn.execute("INSERT INTO sample VALUES(42)")
    original = dbfile.read_bytes()
    path = dbfile if mode == "file" else tmp_path
    embedded = mode in ("embedded", "fallback")
    entry = (dbfile.name, 5, original)
    if embedded:
        path = tmp_path / "capture.npu-rep"
        path.write_bytes(pack(entry))
    if mode == "fallback":
        monkeypatch.setattr(sqlite3, "Connection", object)
    snapshot = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with Archive(path) as archive, open_db(archive.leaves[0], dbfile.name) as db:
        assert db.execute("SELECT value FROM sample").fetchone() == (42,)
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM sample")
    assert snapshot == {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    pending = dbfile.name + suffix
    if embedded:
        path.write_bytes(pack(entry, (pending, 6, b"busy")))
    else:
        (tmp_path / pending).write_bytes(b"busy")
    with (
        Archive(path) as archive,
        pytest.raises(ValueError, match=suffix),
        open_db(archive.leaves[0], dbfile.name),
    ):
        pytest.fail("unsettled database was opened")


def assert_tally_read_only(leaf):
    with open_db(leaf, "board") as db:
        assert db.execute("SELECT value FROM tally").fetchone() == (7,)
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM tally")


def test_empty_database_and_wal_mode_archive(tmp_path):
    path = tmp_path / "single.npu-rep"
    path.write_bytes(pack(("summary.db", 5, b"")))
    with (
        Archive(path) as archive,
        pytest.raises(ValueError, match="empty database"),
        open_db(archive.leaves[0], "summary.db"),
    ):
        pytest.fail("empty database cannot be deserialized")

    file = tmp_path / "board"
    with closing(sqlite3.connect(file)) as conn, conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        conn.execute("CREATE TABLE tally(value INTEGER)")
        conn.execute("INSERT INTO tally VALUES(7)")
    assert file.read_bytes()[18:20] == b"\x02\x02"
    assert not file.with_name(file.name + "-wal").exists()
    path.write_bytes(pack(("board", 5, file.read_bytes())))
    for p in [file, path]:
        with Archive(p) as archive:
            (leaf,) = archive.leaves
            assert leaf.is_sqlite("board")
            if p == file:
                assert archive.file_kind == "sqlite"
            assert_tally_read_only(leaf)
