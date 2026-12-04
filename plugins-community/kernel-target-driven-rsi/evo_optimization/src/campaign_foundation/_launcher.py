# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Exec handshake: no command starts before its process identity is persisted."""

import os
import sys


def launch(argv):
    fd = int(argv[0])
    try:
        if os.read(fd, 1) != b"1":
            return 125
    finally:
        os.close(fd)
    command = argv[1:]
    return os.execvp(command[0], command)


if __name__ == "__main__":
    raise SystemExit(launch(sys.argv[1:]))
