#!/bin/bash
# ============================================================
# delegate_deploy_demo build script
#   Output: templates/build/epair_cpp_demo
#   Depends: CANN toolchain + torch_delegate (TORCH_DELEGATE_ROOT)
#   环境要求: 先 source CANN set_env.sh，并设置 TORCH_DELEGATE_ROOT
# ============================================================
set -e

ROOT=$(cd "$(dirname "$0")" && pwd)
TPL="$ROOT/templates"

: "${ASCEND_HOME_PATH:?请先 source CANN 环境 (set_env.sh)}"
: "${TORCH_DELEGATE_ROOT:?请设置 TORCH_DELEGATE_ROOT}"

if [ -z "${TORCH_PKG_DIR:-}" ]; then
    TORCH_PKG_DIR="$(python3 -c 'import torch; print(torch.__path__[0])')"
fi
export TORCH_PKG_DIR

DRIVER_LIB_DIR="${NPU_DRIVER_PATH:-/usr/local/Ascend/driver/lib64/driver}"

cmake -S "$TPL" -B "$TPL/build" \
    -DTorchDelegate_ROOT_DIR="${TORCH_DELEGATE_ROOT}" \
    -DCANN_ROOT="${ASCEND_HOME_PATH}" \
    -DTORCH_PKG_DIR="${TORCH_PKG_DIR}" \
    -DDRIVER_LIB_DIR="${DRIVER_LIB_DIR}"

cmake --build "$TPL/build" -j"$(nproc)"

echo "[compile] done -> $TPL/build/epair_cpp_demo"
