# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

from contextlib import ExitStack, contextmanager

try:
    import fcntl
except ImportError:

    class _FcntlShim:
        LOCK_SH = 1
        LOCK_EX = 2
        LOCK_NB = 4
        LOCK_UN = 8

        @staticmethod
        def flock(fd, operation):
            pass

    fcntl = _FcntlShim()


@contextmanager
def _exclusive(lock_path):
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def campaign_locks(campaign):
    with _exclusive(campaign.host_lock), _exclusive(campaign.lock):
        yield


@contextmanager
def try_campaign_locks(campaign):
    with ExitStack() as locks:
        try:
            locks.enter_context(campaign_locks(campaign))
        except BlockingIOError:
            yield False
            return
        yield True
