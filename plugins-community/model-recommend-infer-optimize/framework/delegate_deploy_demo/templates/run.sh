#!/usr/bin/env bash
# 构建并运行 EpairModelLoader 随机输入执行示例
# 用法: ./run.sh [model.epair 路径] [选项]
# 选项:
#   --profiling              开启 profiling
#   --profiling-output DIR   profiling 输出目录 (默认: profiling_output)
#   --autofuse               开启 GE 自动融合 (提速~26%, 但会改变数值输出, 需验证精度)
#   --autofuse-passes LIST   自动融合 pass 列表 (默认: reduce,concat,transpose,gather,split,slice)
#   --jit2                   开启 experimental_enable_jit_executor_v2, 可与 --autofuse 组合或单独使用
#   --warmup N               预热迭代次数 (默认: 3)
#   --iters N                计时迭代次数 (默认: 10)
#   --device N               NPU 卡号 (默认: 0)
#   --input_dir FILE         指定输入文件 (单个 .bin, 由 export_inputs_bin.py 导出);
#                            不指定则用随机输入
#   --dump_graph [DIR]       导出 GE 图 (默认目录: dump_graph)。
#                            当前 GE 版本不读取 DUMP_GRAPH_PATH, dump 文件固定落进程工作目录;
#                            因此 run.sh 会 cd 到 DIR 运行, 使 dump 文件落该目录
#   --profiling              开启 profiling; 运行结束自动执行
#                            msprof --export=on --output=<profiling_output>/PROF_* 解析
# 示例: ./run.sh ../model.epair --profiling --iters 20
#       ./run.sh ../model.epair --autofuse              # 开自动融合
#       ./run.sh ../model.epair --autofuse --autofuse-passes gather,transpose
#       ./run.sh ../model.epair --device=4 --input_dir=input_pack/inputs.bin
#       ./run.sh ../model.epair --dump_graph=../dump_graph
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ORIG_CWD="$(pwd)"
EPAIR_FILE="${1:-${SCRIPT_DIR}/../model.epair}"
# 模型路径绝对化 (后面可能 cd 到 dump 目录运行, 相对路径不能失效)
if [[ "${EPAIR_FILE}" != /* ]]; then EPAIR_FILE="${ORIG_CWD}/${EPAIR_FILE}"; fi

: "${ASCEND_HOME_PATH:?请先 source CANN 环境 (set_env.sh)}"
: "${TORCH_DELEGATE_ROOT:?请设置 TORCH_DELEGATE_ROOT}"

if [[ -z "${TORCH_PKG_DIR:-}" ]]; then
    TORCH_PKG_DIR="$(python3 -c 'import torch; print(torch.__path__[0])')"
fi
export TORCH_PKG_DIR

# Ascend NPU driver 库路径 (libascend_hal.so 等, 链接和运行时都需要)
DRIVER_LIB_DIR="${NPU_DRIVER_PATH:-/usr/local/Ascend/driver/lib64/driver}"
export NPU_DRIVER_PATH="${DRIVER_LIB_DIR}"

# 算子实现模式配置 (GatherV2=high_performance); main.cpp 经 IMPLMODE_INI 读取,
# 缺省回落相对路径 implmode.ini (从工作目录直接运行二进制时)
export IMPLMODE_INI="${SCRIPT_DIR}/implmode.ini"

echo "[1/2] 构建"
cmake -S "${SCRIPT_DIR}" -B "${SCRIPT_DIR}/build" \
    -DTorchDelegate_ROOT_DIR="${TORCH_DELEGATE_ROOT}" \
    -DCANN_ROOT="${ASCEND_HOME_PATH}" \
    -DTORCH_PKG_DIR="${TORCH_PKG_DIR}" \
    -DDRIVER_LIB_DIR="${DRIVER_LIB_DIR}" >/dev/null
cmake --build "${SCRIPT_DIR}/build" -j"$(nproc)"


echo "[2/2] 运行: ${EPAIR_FILE}"
export ASCEND_SLOG_PRINT_TO_STDOUT=${ASCEND_SLOG_PRINT_TO_STDOUT:-0}
export ASCEND_GLOBAL_LOG_LEVEL=${ASCEND_GLOBAL_LOG_LEVEL:-4}
export LD_LIBRARY_PATH="${TORCH_DELEGATE_ROOT}/lib:${ASCEND_HOME_PATH}/lib64:${TORCH_PKG_DIR}/lib:${DRIVER_LIB_DIR}:${LD_LIBRARY_PATH:-}"

if [[ -d "${TORCH_PKG_DIR%/*}/torch.libs" ]]; then
    export LD_LIBRARY_PATH="${TORCH_PKG_DIR%/*}/torch.libs:${LD_LIBRARY_PATH}"
fi

# 解析需要 run.sh 自行处理的选项 (--profiling-output 落盘目录 / --dump_graph 目录)
PROF_OUT_DIR="profiling_output"
PROF_ON=0
DUMP_DIR=""
prev=""
for a in "${@:2}"; do
    if [[ "${prev}" == "--profiling-output" ]]; then PROF_OUT_DIR="${a}"; fi
    if [[ "${a}" == "--profiling" ]]; then PROF_ON=1; fi
    if [[ "${a}" == "--dump_graph" ]]; then DUMP_DIR="dump_graph"; fi
    if [[ "${a}" == --dump_graph=* ]]; then DUMP_DIR="${a#--dump_graph=}"; fi
    if [[ "${prev}" == "--dump_graph" && "${a}" != --* ]]; then DUMP_DIR="${a}"; fi
    prev="${a}"
done
# --input_dir/--profiling-output 相对路径绝对化 (基于调用方 cwd)
args=("${@:2}")
for idx in "${!args[@]}"; do
    if [[ "${args[$idx]}" == "--input_dir" || "${args[$idx]}" == "--profiling-output" ]]; then
        nxt=$((idx+1))
        if [[ -n "${args[$nxt]:-}" && "${args[$nxt]}" != /* ]]; then
            args[$nxt]="${ORIG_CWD}/${args[$nxt]}"
        fi
    fi
done
# dump 目录绝对化
if [[ -n "${DUMP_DIR}" && "${DUMP_DIR}" != /* ]]; then DUMP_DIR="${ORIG_CWD}/${DUMP_DIR}"; fi

RUN_RC=0
if [[ -n "${DUMP_DIR}" ]]; then
    # GE 不读取 DUMP_GRAPH_PATH, dump 文件固定落进程 cwd → cd 到目标目录运行
    mkdir -p "${DUMP_DIR}"
    (
        cd "${DUMP_DIR}"
        exec "${SCRIPT_DIR}/build/epair_cpp_demo" "${EPAIR_FILE}" "${args[@]}"
    ) || RUN_RC=$?
else
    "${SCRIPT_DIR}/build/epair_cpp_demo" "${EPAIR_FILE}" "${args[@]}" || RUN_RC=$?
fi

# ---- profiling 结果自动解析 (msprof --export) ----
if [[ "${PROF_ON}" -eq 1 && "${RUN_RC}" -eq 0 ]]; then
    echo "[3/3] 解析 profiling 结果: msprof --export=on --output=${PROF_OUT_DIR}/PROF_*"
    for prof in "${PROF_OUT_DIR}"/PROF_*; do
        if [[ -d "${prof}" ]]; then
            msprof --export=on --output="${prof}" || echo "[WARN] msprof 解析失败: ${prof}"
        fi
    done
    echo "[Profiling] 解析完成, 关键输出: ${PROF_OUT_DIR}/*/mindstudio_profiler_output/op_summary_*.csv"
fi
exit "${RUN_RC}"
