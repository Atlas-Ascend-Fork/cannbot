#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
"""沙箱里伪造的 cannbot-knowledge 检出。

真实的知识仓安装器要联网下载外部文档、建检索索引。这里换成一份只记录入参的 install.sh：
没有收到 --skip-resources 时像真实安装器一样建出检索索引，收到时什么都不做。
"""

from pathlib import Path


KNOWLEDGE_REL = Path("vendor") / "cannbot-knowledge"
INDEX_REL = Path("artifacts/indexes/knowledge.sqlite3")
INSTALL_SH = """#!/usr/bin/env bash
# 伪造的知识仓安装器：只记录入参
printf '%s\\n' "$@" > "$(dirname "$0")/install.args.log"
case " $* " in
    *" --skip-resources "*) exit 0 ;;
esac
mkdir -p "$(dirname "$0")/artifacts/indexes"
touch "$(dirname "$0")/artifacts/indexes/knowledge.sqlite3"
"""
SKILLS = ("knowledge-query", "ascendc-api-knowledge-query")


def add_to(repo, indexed=False):
    """在沙箱仓库里伪造知识仓，返回记录入参的日志文件。indexed=True 表示检索索引已经建好。"""
    knowledge = Path(repo) / KNOWLEDGE_REL
    (knowledge / "knowledge").mkdir(parents=True)
    (knowledge / "governance/schemas").mkdir(parents=True)
    (knowledge / "governance/schemas/registries.yaml").write_text(
        "platforms:\n  a2:\n    vendor: ascend\n", encoding="utf-8"
    )
    for skill in SKILLS:
        (knowledge / ".agents/skills" / skill).mkdir(parents=True)
    (knowledge / "install.sh").write_text(INSTALL_SH, encoding="utf-8")
    if indexed:
        (knowledge / INDEX_REL).parent.mkdir(parents=True)
        (knowledge / INDEX_REL).touch()
    return knowledge / "install.args.log"


def args_of(log):
    """知识仓安装器最近一次收到的入参。"""
    return log.read_text(encoding="utf-8").splitlines()
