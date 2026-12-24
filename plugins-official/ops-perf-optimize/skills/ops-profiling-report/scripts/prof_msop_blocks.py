# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Read Linux msopprof BinaryBlockHeader records without loading unrelated blocks."""

import os
import re
import struct

VISUALIZE = re.compile(r"visualize_data(?:_[0-9]+)?\.bin", re.IGNORECASE)
HEADER = struct.Struct("<QBBBB")


def _chunks(stream, remaining):
    while remaining:
        data = stream.read(min(remaining, 65536))
        if not data:
            raise ValueError("truncated visualize_data.bin payload")
        remaining -= len(data)
        yield data


def iter_blocks(stream):
    """Yield metadata and unpadded chunks. Consume chunks before advancing."""
    end = stream.seek(0, os.SEEK_END)
    stream.seek(0)
    while stream.tell() < end:
        header = stream.read(HEADER.size)
        if len(header) != HEADER.size or header[-1] != 0x5A:
            raise ValueError("unsupported or truncated visualize_data.bin header")
        size, tag, pad, version, _ = HEADER.unpack(header)
        # Only CodeWriter inserts char filePath[PATH_MAX] after the header.
        start = stream.tell() + (4096 if tag == 1 else 0)
        invalid_padding = pad > 3 or size <= pad
        if invalid_padding or size % 4 or start + size > end:
            raise ValueError("invalid or truncated visualize_data.bin block")
        if pad:
            stream.seek(start + size - pad)
            if stream.read(pad) != bytes(pad):
                raise ValueError("invalid visualize_data.bin padding")
        stream.seek(start)
        yield (
            {
                "type": tag,
                "version": version,
                "offset": start,
                "bytes": size - pad,
            },
            _chunks(stream, size - pad),
        )
        stream.seek(start + size)
