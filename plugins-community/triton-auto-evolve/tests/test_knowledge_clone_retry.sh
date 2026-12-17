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
# Bounded cannbot-knowledge clone retry regression with unchanged console output.

set -euo pipefail

TEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INIT="$TEST_DIR/../init.sh"
TMP="$(mktemp -d /tmp/triton-knowledge-retry-test.XXXXXX)"
trap 'rm -rf "$TMP"' EXIT

source <(python3 - "$INIT" <<'PY'
import sys
text = open(sys.argv[1], encoding="utf-8").read()
start = text.index("clone_knowledge_repo() {")
end = text.index("\ninstall_knowledge_base() {", start)
print(text[start:end])
PY
)

ok() { :; }
info() { :; }
warn() { :; }
REPO_URL="https://example.invalid/cannbot-knowledge.git"
COUNT_FILE="$TMP/clone-count"
printf '0\n' > "$COUNT_FILE"

git() {
    local count target
    count=$(cat "$COUNT_FILE")
    count=$((count + 1))
    printf '%s\n' "$count" > "$COUNT_FILE"
    target="${!#}"
    if [ "${MODE:-success}" = "success" ] && [ "$count" -eq 3 ]; then
        mkdir -p "$target/.git" "$target/knowledge" "$target/governance/schemas"
        : > "$target/governance/schemas/registries.yaml"
        return 0
    fi
    mkdir -p "$target/partial"
    printf 'simulated network error\n' >&2
    return 1
}

TARGET="$TMP/cannbot-knowledge"
MODE=success
output=$(CANNBOT_KNOWLEDGE_CLONE_ATTEMPTS=3 CANNBOT_KNOWLEDGE_CLONE_RETRY_DELAY=0 \
    clone_knowledge_repo "$REPO_URL" master "$TARGET" 2>&1)
test -z "$output"
test "$(cat "$COUNT_FILE")" = "3"
test -f "$TARGET/governance/schemas/registries.yaml"

MODE=fail
printf '0\n' > "$COUNT_FILE"
if output=$(CANNBOT_KNOWLEDGE_CLONE_ATTEMPTS=3 CANNBOT_KNOWLEDGE_CLONE_RETRY_DELAY=0 \
    clone_knowledge_repo "$REPO_URL" master "$TARGET" 2>&1); then
    echo "FAIL: clone unexpectedly succeeded after all attempts" >&2
    exit 1
fi
test -z "$output"
test "$(cat "$COUNT_FILE")" = "3"
test ! -e "$TARGET"

printf '0\n' > "$COUNT_FILE"
if CANNBOT_KNOWLEDGE_CLONE_ATTEMPTS=1 CANNBOT_KNOWLEDGE_CLONE_RETRY_DELAY=0 \
    clone_knowledge_repo "$REPO_URL" master "$TARGET"; then
    echo "FAIL: clone unexpectedly succeeded with attempts=1" >&2
    exit 1
fi
test "$(cat "$COUNT_FILE")" = "1"
test ! -e "$TARGET"

echo "PASS: bounded quiet knowledge clone retries"
