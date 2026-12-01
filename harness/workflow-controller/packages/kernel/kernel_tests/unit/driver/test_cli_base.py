# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from __future__ import annotations

import pytest

from workflow_controller.driver.cli_base import is_stderr_error_line


@pytest.mark.parametrize(
    "line",
    [
        "ERROR failed",
        "ERROR: failed",
        "ERROR=failed",
        "2026-11-17T00:00:00Z ERROR failed",
        "Error: failed",
        "error: failed",
        "2026-11-17T00:00:00Z Error: failed",
        "[ERROR] failed",
        "level=ERROR failed",
        "2026-11-17T00:00:00Z level=ERROR failed",
        "[cpx-cli] ERROR: launch failed",
        "[cpx-cli] error: launch failed",
    ],
)
def test_stderr_error_line_matches_explicit_markers(line: str) -> None:
    assert is_stderr_error_line(line)


@pytest.mark.parametrize(
    "line",
    [
        "a normal error occurred",
        "warning: retry failed",
        "some error without marker",
    ],
)
def test_stderr_error_line_ignores_plain_error_word(line: str) -> None:
    assert not is_stderr_error_line(line)


@pytest.mark.asyncio
async def test_drain_stderr_survives_line_over_readline_limit() -> None:
    """单行超 64KB 不再中断 drain：后续行照常送达，子进程不会阻塞在写满的 stderr 管道。"""
    from types import SimpleNamespace

    from workflow_controller.driver.cli_base import drain_proc_stderr

    class _ChunkReader:
        def __init__(self) -> None:
            self._chunks = iter([b"x" * 70000, b"\nsecond line\n"])

        async def read(self, n: int) -> bytes:
            try:
                return next(self._chunks)
            except StopIteration:
                return b""

    lines: list[str] = []
    await drain_proc_stderr(SimpleNamespace(stderr=_ChunkReader()), lines.append)

    assert lines == ["x" * 70000, "second line"]
