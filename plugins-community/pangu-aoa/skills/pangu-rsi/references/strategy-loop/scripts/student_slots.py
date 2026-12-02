# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Root-owned Linux flock files shared by students on the same physical NPU."""

import os
import stat
from pathlib import Path

SLOT_DIRECTORY = Path("/var/tmp/ascendc-pangu-slots")


def student_slots(directory=None, *, board=None, prepare=False):
    """Use stable read-only inodes so different Linux accounts share the same locks."""
    base = SLOT_DIRECTORY if directory is None else directory
    if board is not None and (type(board) is not int or board < 0):
        raise ValueError("physical NPU must be a nonnegative integer")
    provision(base, prepare)
    directory = base / f"device-{board}" if board is not None else base
    if directory != base:
        provision(directory, prepare)
    for number in range(2):
        path = directory / f"slot-{number}"
        if prepare:
            create_slot(path)
        info = path.lstat()
        if not usable_slot(info):
            raise ValueError(
                f"student slot must be root-owned and publicly readable: {path}"
            )
    return directory


def provision(directory, prepare):
    if prepare:
        create_directory(directory)
    if not directory.exists():
        raise FileNotFoundError(
            f"shared student slots under {directory} are missing; run prepare-student-slots"
        )
    info = directory.lstat()
    if not usable_directory(info):
        raise ValueError(
            "student slot directory must be root-owned and traversable by all users"
        )


def create_directory(directory):
    """Create the shared slot directory on behalf of an administrator."""
    if os.geteuid() != 0:
        raise PermissionError(
            "an administrator must provision the shared student slots"
        )
    try:
        directory.mkdir(mode=0o755)
    except FileExistsError:
        return
    directory.chmod(0o755)


def create_slot(path):
    """Create one slot inode as a root-owned read-only file."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o444)
    except FileExistsError:
        return
    try:
        os.fchmod(fd, 0o444)
    finally:
        os.close(fd)


def shared_inode(info):
    """Report an inode owned by root that no other account may modify."""
    if info.st_uid != 0:
        return False
    return not info.st_mode & 0o022


def usable_slot(info):
    """Report a slot that is a regular file readable by every account."""
    if not stat.S_ISREG(info.st_mode):
        return False
    if not shared_inode(info):
        return False
    return bool(info.st_mode & 0o004)


def usable_directory(info):
    """Report a directory that every account can traverse."""
    if not stat.S_ISDIR(info.st_mode):
        return False
    if not shared_inode(info):
        return False
    return info.st_mode & 0o005 == 0o005
