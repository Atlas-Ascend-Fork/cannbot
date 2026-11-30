# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""The Codex installer enables the form without changing other project preferences."""

import runpy
from pathlib import Path

import pytest


installer = runpy.run_path(str(Path(__file__).resolve().parents[1] / "installer/enable_codex_form.py"))


@pytest.mark.parametrize("source", [
    "",
    "[features] # project settings\nother = true\n",
    "features = { other = false }\n",
    'features.default_mode_request_user_input = false\n',
    "[features]\ndefault_mode_request_user_input = false\n"
    "[profiles.test.features]\ndefault_mode_request_user_input = false\n",
])
def test_enable_project_form_is_idempotent(tmp_path, source):
    path = tmp_path / ".codex/config.toml"
    if source:
        path.parent.mkdir()
        path.write_text(source)
    expected = installer["tomllib"].loads(source)
    expected.setdefault("features", {})["default_mode_request_user_input"] = True
    installer["enable_form"](path)
    first = path.read_text()
    assert installer["tomllib"].loads(first) == expected
    assert "# project settings" not in source or "# project settings" in first
    installer["enable_form"](path)
    assert path.read_text() == first
