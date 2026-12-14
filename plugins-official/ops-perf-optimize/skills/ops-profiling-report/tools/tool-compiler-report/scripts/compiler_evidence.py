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

"""JSON Pointer selection for compiler evidence and protocol checks."""

import re


class ProtocolError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def require(condition, code, message):
    if not condition:
        raise ProtocolError(code, message)


def pointer_lookup(value, pointer):
    require(
        pointer == "" or pointer.startswith("/"),
        "selector_invalid",
        "Invalid JSON Pointer",
    )
    if pointer == "":
        return value
    for token in pointer[1:].split("/"):
        require(
            re.search(r"~(?![01])", token) is None,
            "selector_invalid",
            "Invalid JSON Pointer escape",
        )
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            require(
                token in value,
                "selector_missing",
                "JSON Pointer key not found: " + token,
            )
            value = value[token]
        elif isinstance(value, list):
            require(
                re.fullmatch(r"0|[1-9][0-9]*", token) is not None,
                "selector_invalid",
                "Invalid array index",
            )
            position = int(token)
            require(
                position < len(value),
                "selector_missing",
                "JSON Pointer array index out of bounds",
            )
            value = value[position]
        else:
            raise ProtocolError("selector_missing", "JSON Pointer traverses a scalar")
    return value
