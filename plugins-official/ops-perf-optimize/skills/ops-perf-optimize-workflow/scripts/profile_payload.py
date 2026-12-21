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

"""Compress immutable benchmark payloads once per run; never remove originals."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from cli_output import emit


def stream_hash(source, target=None):
    digest = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    return digest.hexdigest()


def restore(ref, destination=None):
    """Always validate the uncompressed bytes; publish only a verified file."""
    src = Path(ref["path"])
    with src.open("rb") as f:
        if stream_hash(f) != ref["sha256"]:
            raise ValueError("compressed payload changed")
    with gzip.open(src, "rb") as data:
        if destination is not None:
            _publish_restored(data, Path(destination), ref["uncompressed_sha256"])
            return
        digest = stream_hash(data)
    if digest != ref["uncompressed_sha256"]:
        raise ValueError("payload differs from original bytes")


def _publish_restored(data, destination, expected):
    with NamedTemporaryFile(dir=destination.parent) as out:
        if stream_hash(data, out) != expected:
            raise ValueError("payload differs from original bytes")
        out.flush()
        os.link(out.name, destination)


def _write_compressed(raw, store, path, digest):
    with NamedTemporaryFile(dir=store) as out:
        with gzip.GzipFile(
            filename="", mode="wb", fileobj=out, compresslevel=1, mtime=0
        ) as writer:
            if stream_hash(raw, writer) != digest:
                raise ValueError("source changed during compression")
        out.flush()
        try:
            os.link(out.name, path)
        except FileExistsError:
            pass


def pack(source, store):
    store = Path(store)
    store.mkdir(parents=True, exist_ok=True)
    with Path(source).open("rb") as raw:
        digest = stream_hash(raw)
        path = store.resolve() / (digest + ".gz")
        if not path.exists():
            raw.seek(0)
            _write_compressed(raw, store, path, digest)
    with path.open("rb") as data:
        ref = dict(
            path=str(path),
            sha256=stream_hash(data),
            encoding="gzip",
            uncompressed_sha256=digest,
        )
    restore(ref)
    return ref


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pack", "verify", "restore"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.action != "verify" and not args.out:
        parser.error("pack and restore require --out")
    if args.action == "pack":
        emit(json.dumps(pack(args.file, args.out)))
    else:
        restore(
            json.loads(args.file.read_text()),
            args.out if args.action == "restore" else None,
        )
