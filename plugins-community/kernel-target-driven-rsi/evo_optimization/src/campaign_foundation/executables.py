# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Locate external programs used by campaign validation and execution."""

import errno
import subprocess
from pathlib import Path
from shutil import which


def executable_path(name):
    executable = which(name)
    if executable is None:
        raise FileNotFoundError(errno.ENOENT, "executable not found", name)
    return str(Path(executable).absolute())


def git_output(checkout, *arguments):
    return subprocess.check_output(
        [executable_path("git"), "-C", str(checkout), *arguments], text=True
    ).strip()
