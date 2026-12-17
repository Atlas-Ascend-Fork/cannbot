# Copyright (c) 2026 CANNBot contributors
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Preserve a useful validation witness at the point a model invariant fails."""


class ScheduleError(ValueError):
    def __init__(
        self, code, message, *, objects=None, location=None, witness=None, repair=None
    ):
        super().__init__(message)
        self.details = dict(
            code=code,
            severity="error",
            message=message,
            objects=objects or {},
            location=location or "$",
            witness=witness or {},
            repair=repair,
        )
