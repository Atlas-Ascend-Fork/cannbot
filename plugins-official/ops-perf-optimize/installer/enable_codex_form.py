# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Enable the native question tool in the target project's Codex configuration."""

import re
import stat
import sys
import tempfile
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    from pip._vendor import tomli as tomllib


FEATURE = "default_mode_request_user_input"


def candidate_edits(original: str):
    setting = f"{FEATURE} = true"
    yield original + ("\n" if original else "") + f"[features]\n{setting}\n"
    yield f"features.{setting}\n{original}"
    table = """(?:features|"features"|'features')"""
    key = f"""(?:{FEATURE}|"{FEATURE}"|'{FEATURE}')"""
    for pattern, replacement in (
        (rf"(^[ \t]*\[\s*{table}\s*\][^\n]*)", r"\g<1>\n" + setting),
        (rf"(^[ \t]*{table}\s*=\s*\{{)(?=[ \t]*\}})", r"\g<1>" + setting),
        (rf"(^[ \t]*{table}\s*=\s*\{{)", r"\g<1>" + setting + ", "),
        (rf"({key}\s*=\s*)false\b", r"\g<1>true"),
    ):
        for match in re.finditer(pattern, original, re.MULTILINE):
            yield original[:match.start()] + match.expand(replacement) + original[match.end():]


def enable_form(path: Path) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError(f"项目配置路径为符号链接，请手动启用 {FEATURE}: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    original = path.read_bytes().decode() if path.exists() else ""
    config = tomllib.loads(original)
    features = config.setdefault("features", {})
    if features.get(FEATURE) is True:
        return
    features[FEATURE] = True

    # Preserve the original TOML, including comments. Only accept an edit whose
    # parsed result differs from the original by the requested feature alone.
    for candidate in candidate_edits(original):
        try:
            if tomllib.loads(candidate) != config:
                continue
        except tomllib.TOMLDecodeError:
            continue
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            temp = Path(directory) / path.name
            temp.write_bytes(candidate.encode())
            temp.chmod(stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600)
            temp.replace(path)
        return
    raise ValueError(f"请在 {path} 的 [features] 下设置 {FEATURE} = true，然后重试安装")


if __name__ == "__main__":
    enable_form(Path(sys.argv[1]))
