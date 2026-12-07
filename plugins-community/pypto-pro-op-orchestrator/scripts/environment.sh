#!/usr/bin/env bash
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
entry="$script_dir/environment.mjs"
case "$(uname -s)" in
  MINGW*|MSYS*)
    # Only these two paths belong to the Windows client.
    entry=$(cygpath -am -- "$entry")
    if (( $# >= 2 )); then
      manifest=$(cygpath -am -- "$2")
      set -- "$1" "$manifest" "${@:3}"
    fi
    export MSYS2_ARG_CONV_EXCL='*'
    ;;
esac

exec node "$entry" "$@"
