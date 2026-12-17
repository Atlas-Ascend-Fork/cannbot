#!/usr/bin/env bash
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
# 知识 Skill 安装迁移回归：旧 vendor 路径缺失时从 cannbot-knowledge/.agents/skills 补齐。

set -euo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "$TEST_DIR/.." && pwd)"
INIT="$PLUGIN_ROOT/init.sh"
TMP="$(mktemp -d /tmp/triton-auto-evolve-kb-test.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

ok() { :; }
warn() { :; }
info() { :; }
step() { :; }

# 仅加载待测函数，避免执行完整安装流程及其系统副作用。
source <(python3 - "$INIT" <<'PY'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
for name in ("install_consumer_kb_skill_links", "write_manifest", "prime_knowledge_index"):
    start = text.index(name + "() {")
    if name == "write_manifest":
        end = text.index("\nshow_banner\n", start)
    elif name == "prime_knowledge_index":
        end = text.index("\n# 生成项目级 config.json", start)
    else:
        end = text.index("\ninstall_knowledge_base() {", start)
    print(text[start:end])
PY
)

KB_DEP_ROOT="$TMP/cannbot-knowledge"
CANNBOT_DIR="$TMP/project/.claude"
mkdir -p "$KB_DEP_ROOT/.agents/skills/knowledge-query/scripts" \
         "$KB_DEP_ROOT/.agents/skills/knowledge-ingest" \
         "$CANNBOT_DIR/skills"
printf '# query\n' > "$KB_DEP_ROOT/.agents/skills/knowledge-query/scripts/knowledge_query.py"
printf '# ingest\n' > "$KB_DEP_ROOT/.agents/skills/knowledge-ingest/SKILL.md"

# 旧 vendor 路径不参与本测试；直接验证新 consumer 源能够补齐三个入口。
LEVEL=project
install_consumer_kb_skill_links "$CANNBOT_DIR/skills"
for skill in knowledge-query knowledge-ingest ops-knowledge-ingest; do
    test -L "$CANNBOT_DIR/skills/$skill"
done
test -f "$CANNBOT_DIR/skills/knowledge-query/scripts/knowledge_query.py"
test "$(realpath "$CANNBOT_DIR/skills/ops-knowledge-ingest")" = \
     "$(realpath "$KB_DEP_ROOT/.agents/skills/knowledge-ingest")"

# 已有用户目录不得被覆盖或替换为链接。
rm "$CANNBOT_DIR/skills/knowledge-query"
mkdir "$CANNBOT_DIR/skills/knowledge-query"
printf '# user owned\n' > "$CANNBOT_DIR/skills/knowledge-query/USER_FILE"
install_consumer_kb_skill_links "$CANNBOT_DIR/skills"
test -d "$CANNBOT_DIR/skills/knowledge-query"
test ! -L "$CANNBOT_DIR/skills/knowledge-query"
test -f "$CANNBOT_DIR/skills/knowledge-query/USER_FILE"

# manifest 只登记真实目录，不得包含声明过但不存在的 Skill。
CONFIG_ROOT="$CANNBOT_DIR"
LOCAL_CTRL_SKILLS_DIR="$TMP/plugin/skills"
LOCAL_HOOK_ROOT="$TMP/plugin/hooks"
mkdir -p "$LOCAL_CTRL_SKILLS_DIR/triton-agent-loop" "$LOCAL_HOOK_ROOT"
INCLUDED_SKILLS="missing-operator knowledge-query"
KB_SKILLS="knowledge-query ops-knowledge-ingest missing-knowledge"
VERSION="test"
PLUGIN_ID="triton-auto-evolve"
TOOL="claude"
write_manifest
python3 - "$CANNBOT_DIR/cannbot-manifest.json" <<'PY'
import json
import sys
skills = set(json.load(open(sys.argv[1], encoding="utf-8"))["installed_skills"])
assert "knowledge-query" in skills, skills
assert "knowledge-ingest" in skills, skills
assert "ops-knowledge-ingest" in skills, skills
assert "missing-operator" not in skills, skills
assert "missing-knowledge" not in skills, skills
print("manifest skills:", sorted(skills))
PY

# 安装顺序必须先准备知识仓，再解析其中的 consumer Skills。
command grep -A2 '^install_knowledge_base$' "$INIT" | command grep -q 'install_consumer_kb_skill_links'

# 索引构建必须使用 knowledge_index.py，且识别当前与旧版索引路径。
command grep -q 'knowledge-query/scripts/knowledge_index.py' "$INIT"
command grep -q 'artifacts/indexes/knowledge.sqlite3' "$INIT"
command grep -q 'search/okf.index.json' "$INIT"
command grep -q 'python3 "\$index_script" --knowledge-root "\$kb_repo" build' "$INIT"
if command grep -q 'python3 "\$query" --knowledge-root "\$kb_root" build' "$INIT"; then
    echo "FAIL: knowledge_query.py is still used for index build" >&2
    exit 1
fi

# legacy 文件存在但新 SQLite 缺失时，仍须调用 knowledge_index.py 构建。
mkdir -p "$KB_DEP_ROOT/knowledge/search"
printf '{}\n' > "$KB_DEP_ROOT/knowledge/search/okf.index.json"
cat > "$KB_DEP_ROOT/.agents/skills/knowledge-query/scripts/knowledge_index.py" <<'PY'
import os
import sys

root = sys.argv[sys.argv.index("--knowledge-root") + 1]
os.makedirs(os.path.join(root, "artifacts/indexes"), exist_ok=True)
with open(os.path.join(root, "artifacts/indexes/knowledge.sqlite3"), "w") as stream:
    stream.write("test index\n")
with open(os.path.join(root, "index-build-root.txt"), "w") as stream:
    stream.write(root)
PY
INSTALL_BASE="$TMP/project"
SKILLS_REPO_ROOT="$TMP/no-such-repo"
prime_knowledge_index
test -f "$KB_DEP_ROOT/artifacts/indexes/knowledge.sqlite3"
test "$(cat "$KB_DEP_ROOT/index-build-root.txt")" = "$KB_DEP_ROOT"

# 新索引已存在时复用，不重复执行构建；显式 rebuild 时允许重建。
rm "$KB_DEP_ROOT/index-build-root.txt"
prime_knowledge_index
test ! -e "$KB_DEP_ROOT/index-build-root.txt"
CANNBOT_REBUILD_KNOWLEDGE_INDEX=1 prime_knowledge_index
test -f "$KB_DEP_ROOT/index-build-root.txt"

echo "PASS: consumer knowledge skill migration and manifest consistency"
