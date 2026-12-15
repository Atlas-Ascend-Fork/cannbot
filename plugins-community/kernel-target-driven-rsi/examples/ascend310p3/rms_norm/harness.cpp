// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.


#include "harness_common.h"

#include <cstdint>
#include <iomanip>
#include <iostream>
#include <limits>
#include <random>
#include <vector>

extern "C" void launch_rms_norm(
    void *x, void *gamma, void *out, uint32_t rows, uint32_t width, float epsilon, aclrtStream stream);

namespace {
void CheckOutput(const std::vector<float> &x, const std::vector<float> &gamma,
                 const std::vector<float> &out, float epsilon)
{
    const size_t width = gamma.size();
    if (width == 0) {
        throw std::invalid_argument("RMSNorm requires a nonempty weight vector");
    }
    if (x.size() % width != 0 || out.size() != x.size()) {
        throw std::invalid_argument("RMSNorm input and output shapes do not match");
    }
    for (size_t offset = 0; offset < x.size(); offset += width) {
        double sum = 0;
        for (size_t col = 0; col < width; ++col) {
            const double value = x[offset + col];
            sum += value * value;
        }
        const double invRms = 1.0 / std::sqrt(sum / width + epsilon);
        for (size_t col = 0; col < width; ++col) {
            const double expected = x[offset + col] * invRms * gamma[col];
            const float actual = out[offset + col];
            if (!std::isfinite(actual) || std::abs(actual - expected) > 2e-6 + 2e-5 * std::abs(expected)) {
                throw std::runtime_error("RMSNorm mismatch at row " + std::to_string(offset / width) +
                    ", column " + std::to_string(col) + ": got " + std::to_string(actual) +
                    ", expected " + std::to_string(expected));
            }
        }
    }
}

double Evaluate(int device, uint32_t rows, uint32_t width, float epsilon)
{
    Resources acl;
    Initialize(acl, device);

    const size_t count = static_cast<size_t>(rows) * width;
    const size_t bytes = count * sizeof(float);
    const size_t weightBytes = width * sizeof(float);
    Check(aclrtMalloc(&acl.x, bytes, ACL_MEM_MALLOC_NORMAL_ONLY), "aclrtMalloc x");
    Check(aclrtMalloc(&acl.y, weightBytes, ACL_MEM_MALLOC_NORMAL_ONLY), "aclrtMalloc gamma");
    Check(aclrtMalloc(&acl.out, bytes, ACL_MEM_MALLOC_NORMAL_ONLY), "aclrtMalloc out");

    std::vector<float> x(count), gamma(width), out(count, std::numeric_limits<float>::quiet_NaN());
    std::mt19937 generator(310);
    for (float &weight : gamma) {
        weight = (static_cast<int>(generator() % 2049) - 1024) / 512.0f;
    }
    for (uint32_t row = 0; row < rows; ++row) {
        const float scale = row % 5 == 1 ? 0.0f : (row % 5 == 2 ? 1e-4f : 1.0f);
        for (uint32_t col = 0; col < width; ++col) {
            x[static_cast<size_t>(row) * width + col] =
                scale * (static_cast<int>(generator() % 4097) - 2048) / 512.0f;
        }
    }
    Check(aclrtMemcpy(acl.x, bytes, x.data(), bytes, ACL_MEMCPY_HOST_TO_DEVICE), "copy x");
    Check(aclrtMemcpy(acl.y, weightBytes, gamma.data(), weightBytes, ACL_MEMCPY_HOST_TO_DEVICE), "copy gamma");
    Check(aclrtMemcpy(acl.out, bytes, out.data(), bytes, ACL_MEMCPY_HOST_TO_DEVICE), "initialize output");

    const auto launch = [&]() {
        launch_rms_norm(acl.x, acl.y, acl.out, rows, width, epsilon, acl.stream);
    };
    launch();
    Check(aclrtSynchronizeStream(acl.stream), "synchronize correctness check");
    Check(aclrtMemcpy(out.data(), bytes, acl.out, bytes, ACL_MEMCPY_DEVICE_TO_HOST), "read output");
    CheckOutput(x, gamma, out, epsilon);

    for (int i = 0; i < 10; ++i) {
        launch();
    }
    Check(aclrtSynchronizeStream(acl.stream), "synchronize warmup");
    return Measure(acl, launch);
}
}

int main(int argc, char **argv)
{
    try {
        if (argc != 5) throw std::invalid_argument("Usage: rsi_rms_norm DEVICE ROWS WIDTH EPSILON");
        const int device = std::stoi(argv[1]);
        const auto rows = std::stoul(argv[2]);
        const auto width = std::stoul(argv[3]);
        const float epsilon = std::stof(argv[4]);
        if (device < 0 || rows == 0 || rows > UINT32_MAX || width == 0 || width > 4096 || width % 8 ||
            !std::isfinite(epsilon) || epsilon <= 0) {
            throw std::invalid_argument("Expected a device ID, positive row count and epsilon, and aligned FP32 width");
        }
        std::cout << std::setprecision(9) << Evaluate(device, rows, width, epsilon) << '\n';
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
