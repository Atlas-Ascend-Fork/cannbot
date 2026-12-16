#!/usr/bin/env bash
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------
# Test that the dependency graph gate fails when its validator exits non-zero.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

real_python3="$(command -v python3)"
cat > "$tmp/python3" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == */dependency_validator.py ]]; then
    echo "simulated validator crash" >&2
    exit 9
fi
exec "$REAL_PYTHON3" "$@"
SH
chmod +x "$tmp/python3"

set +e
PATH="$tmp:$PATH" REAL_PYTHON3="$real_python3" \
    bash "$SCRIPT_DIR/test-dependency-graph.sh" > "$tmp/gate.log" 2>&1
status=$?
set -e

if [ "$status" -ne 1 ]; then
    cat "$tmp/gate.log"
    echo "Expected dependency-graph gate to fail with status 1, got $status" >&2
    exit 1
fi

grep -q "dependency_validator.py failed with exit code 9" "$tmp/gate.log"
grep -q "simulated validator crash" "$tmp/gate.log"
printf '%s\n' "validator failure propagates as a gate failure"
