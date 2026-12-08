#!/usr/bin/env bash
# ----------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------

set -euo pipefail

usage() {
  cat <<'EOF'
Usage: bash init.sh [--mode pro|tensor] [project] [tool] [install_path] [--skills <SHA|path>]

Select a workflow with the arrow keys and press Enter to confirm. The menu starts on Pro.
Without an interactive terminal, the default is Pro. Pass --mode tensor to select Tensor.
Tools: opencode (default), codex, claude, trae, dsh, codearts.
The default install path is the CANNBot repository root. --skills applies to Tensor.
EOF
}

for arg in "$@"; do
  if [[ "$arg" == "--help" || "$arg" == "-h" ]]; then
    usage
    exit 0
  fi
done

PLUGIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_ARGS=()
unset CANNBOT_PYPTO_MODE
while (( $# )); do
  case "$1" in
    --mode)
      mode="${2:-}"
      if (( $# > 1 )); then shift; fi
      ;;
    --mode=*) mode="${1#--mode=}" ;;
    *) INSTALL_ARGS+=("$1"); shift; continue ;;
  esac
  if [[ "$mode" != pro && "$mode" != tensor ]]; then
    echo "cannbot: --mode requires pro or tensor" >&2
    exit 1
  fi
  if [[ -n "${CANNBOT_PYPTO_MODE:-}" && "$CANNBOT_PYPTO_MODE" != "$mode" ]]; then
    echo "cannbot: conflicting --mode values" >&2
    exit 1
  fi
  export CANNBOT_PYPTO_MODE="$mode"
  shift
done

if [[ -f "${PLUGIN_DIR}/../../script/bin/source-plugin-init.sh" ]]; then
  adapter="${PLUGIN_DIR}/../../script/bin/source-plugin-init.sh"
else
  adapter="${PLUGIN_DIR}/../../../bin/source-plugin-init.sh"
fi
exec "$BASH" "$adapter" "$PLUGIN_DIR" "${INSTALL_ARGS[@]}"
