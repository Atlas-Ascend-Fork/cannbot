/**
 * Copyright (c) 2025 Huawei Technologies Co., Ltd.
 * This program is free software, you can redistribute it and/or modify it under the terms and conditions of
 * CANN Open Software License Agreement Version 2.0 (the "License").
 * Please refer to the License for details. You may not use this file except in compliance with the License.
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
 * INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
 * See LICENSE in the root of the software repository for the full text of the License.
 */

#include <cstdint>
#include <limits>

#include <torch/extension.h>
#include <torch_npu/csrc/core/npu/NPUStream.h>
#include <torch_npu/csrc/core/npu/NPUFormat.h>
#include <torch_npu/csrc/framework/utils/CalcuOpUtil.h>
#include <torch_npu/csrc/framework/utils/OpAdapter.h>
#include <tiling/platform/platform_ascendc.h>
#include "catlass_kernel.h"

#define RUN_NPU_FUNC(func, ...) \
    do { \
        if ((func) == nullptr) { \
            throw std::runtime_error(std::string("Function pointer is null at ") + __FILE__ + ":" + \
                                     std::to_string(__LINE__) + " in " + #func); \
        } \
        at_npu::native::OpCommand::RunOpApiV2(#func, [=]() -> int { \
            func(__VA_ARGS__); \
            return 0; \
        }); \
    } while (false)

namespace catlass_torch {

struct MatmulShape {
    int64_t m;
    int64_t n;
    int64_t k;
};

MatmulShape validate_matmul_inputs(const at::Tensor& A, const at::Tensor& B)
{
    TORCH_CHECK(A.device().type() == c10::DeviceType::PrivateUse1, "A must be on NPU");
    TORCH_CHECK(B.device().type() == c10::DeviceType::PrivateUse1, "B must be on NPU");
    TORCH_CHECK(A.dim() == 2 && B.dim() == 2, "A and B must be 2D tensors");

    const int64_t m = A.size(0);
    const int64_t k = A.size(1);
    const int64_t bRows = B.size(0);
    const int64_t n = B.size(1);
    TORCH_CHECK(k == bRows, "Inner dimensions must match, got ", k, " vs ", bRows);
    TORCH_CHECK(m <= std::numeric_limits<uint32_t>::max() && n <= std::numeric_limits<uint32_t>::max() &&
                    k <= std::numeric_limits<uint32_t>::max(),
                "Matmul dimensions exceed the uint32_t range supported by the kernel, got m=", m, ", n=", n, ", k=", k);
    return {m, n, k};
}

// torch.matmul 对空张量返回空结果，这里保持同一语义（与 BLAS/NumPy 的约定一致）：
//   - m == 0 或 n == 0：输出形状为 (m, n) 的空张量（numel == 0），没有任何元素需要计算；
//   - k == 0：每个输出元素都是空点积，约定为 0，因此输出是 (m, n) 的全零矩阵。
// kernel 的 M/N/K 为 uint32_t 且不支持零维，因此这两种情况必须在调用 GetInstance() / kernel 之前返回。
static bool try_empty_matmul(const MatmulShape& shape, const at::Tensor& A, at::Tensor& C)
{
    if (shape.m == 0 || shape.n == 0) {
        C = at::empty({shape.m, shape.n}, A.options());
        return true;
    }
    if (shape.k == 0) {
        C = at::zeros({shape.m, shape.n}, A.options());
        return true;
    }
    return false;
}

struct MatmulContext {
    MatmulShape shape;
    at::Tensor C;
    uint32_t aicCoreNum = 0;
    void* stream = nullptr;
};

// 三个入口共用的前置逻辑：校验输入、按 torch.matmul 语义处理空张量，并准备好输出张量与 kernel 运行参数。
// 返回 false 表示输入为空张量，C 已就绪、调用方直接返回即可，不进入 kernel。
static bool prepare_matmul(const at::Tensor& A, const at::Tensor& B, MatmulContext& ctx)
{
    ctx.shape = validate_matmul_inputs(A, B);
    if (try_empty_matmul(ctx.shape, A, ctx.C)) {
        return false;
    }
    ctx.C = at::empty({ctx.shape.m, ctx.shape.n}, A.options());
    auto platformManager = platform_ascendc::PlatformAscendCManager::GetInstance();
    TORCH_CHECK(platformManager != nullptr, "PlatformAscendCManager::GetInstance() returned nullptr");
    ctx.aicCoreNum = platformManager->GetCoreNumAic();
    ctx.stream = c10_npu::getCurrentNPUStream().stream();
    return true;
}

at::Tensor basic_matmul(const at::Tensor& A, const at::Tensor& B)
{
    MatmulContext ctx;
    if (!prepare_matmul(A, B, ctx)) {
        return ctx.C;
    }

    auto aContig = A.contiguous();
    auto bContig = B.contiguous();

    RUN_NPU_FUNC(catlass_kernel::basic_matmul, ctx.aicCoreNum, ctx.stream, ctx.shape.m, ctx.shape.n, ctx.shape.k,
                 static_cast<uint8_t*>(aContig.data_ptr()), static_cast<uint8_t*>(bContig.data_ptr()),
                 static_cast<uint8_t*>(ctx.C.data_ptr()));

    return ctx.C;
}

at::Tensor splitk_matmul(const at::Tensor& A, const at::Tensor& B)
{
    MatmulContext ctx;
    if (!prepare_matmul(A, B, ctx)) {
        return ctx.C;
    }

    auto aContig = A.contiguous();
    // Kernel uses ColumnMajor for B, so transpose row-major (K,N) to (N,K) and interpret as ColumnMajor(K,N)
    auto bTransposed = B.t().contiguous();

    size_t workspaceSize =
        catlass_kernel::get_splitk_matmul_workspace_size(ctx.aicCoreNum, ctx.shape.m, ctx.shape.n, ctx.shape.k);
    auto workspace = at::empty(workspaceSize, at::dtype(at::kByte).device(aContig.device()));

    RUN_NPU_FUNC(catlass_kernel::splitk_matmul, ctx.aicCoreNum, ctx.stream, ctx.shape.m, ctx.shape.n, ctx.shape.k,
                 static_cast<uint8_t*>(aContig.data_ptr()), static_cast<uint8_t*>(bTransposed.data_ptr()),
                 static_cast<uint8_t*>(ctx.C.data_ptr()), static_cast<uint8_t*>(workspace.data_ptr()));

    return ctx.C;
}

at::Tensor optimized_matmul(const at::Tensor& A, const at::Tensor& B)
{
    MatmulContext ctx;
    if (!prepare_matmul(A, B, ctx)) {
        return ctx.C;
    }

    auto aContig = A.contiguous();
    // Transpose B: kernel expects ColumnMajor(K,N), PyTorch tensor is RowMajor(K,N).
    // Transpose to RowMajor(N,K) which is reinterpretable as ColumnMajor(K,N).
    auto bTransposed = B.t().contiguous();

    size_t workspaceSize = catlass_kernel::get_optimized_matmul_workspace_size(ctx.shape.m, ctx.shape.n, ctx.shape.k);
    auto workspace = at::empty(workspaceSize, at::dtype(at::kByte).device(aContig.device()));

    RUN_NPU_FUNC(catlass_kernel::optimized_matmul, ctx.aicCoreNum, ctx.stream, ctx.shape.m, ctx.shape.n, ctx.shape.k,
                 static_cast<uint8_t*>(aContig.data_ptr()), static_cast<uint8_t*>(bTransposed.data_ptr()),
                 static_cast<uint8_t*>(ctx.C.data_ptr()), static_cast<uint8_t*>(workspace.data_ptr()));

    return ctx.C;
}

} // namespace catlass_torch

TORCH_LIBRARY(catlass, m)
{
    m.def("basic_matmul(Tensor A, Tensor B) -> Tensor");
    m.def("optimized_matmul(Tensor A, Tensor B) -> Tensor");
    m.def("splitk_matmul(Tensor A, Tensor B) -> Tensor");
}

TORCH_LIBRARY_IMPL(catlass, PrivateUse1, m)
{
    m.impl("basic_matmul", catlass_torch::basic_matmul);
    m.impl("optimized_matmul", catlass_torch::optimized_matmul);
    m.impl("splitk_matmul", catlass_torch::splitk_matmul);
}
