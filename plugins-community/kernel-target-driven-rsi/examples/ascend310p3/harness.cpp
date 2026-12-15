// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

#include "harness_common.h"

#include <cstdint>
#include <iostream>
#include <limits>
#include <random>
#include <vector>

extern "C" void launch_addmul(void *x, void *y, void *out, uint32_t count, aclrtStream stream);

namespace {
double Evaluate(int device, uint32_t count)
{
    Resources acl;
    Initialize(acl, device);

    const size_t bytes = count * sizeof(float);
    Check(aclrtMalloc(&acl.x, bytes, ACL_MEM_MALLOC_NORMAL_ONLY), "aclrtMalloc x");
    Check(aclrtMalloc(&acl.y, bytes, ACL_MEM_MALLOC_NORMAL_ONLY), "aclrtMalloc y");
    Check(aclrtMalloc(&acl.out, bytes, ACL_MEM_MALLOC_NORMAL_ONLY), "aclrtMalloc out");

    std::vector<float> x(count), y(count), out(count, std::numeric_limits<float>::quiet_NaN());
    std::mt19937 generator(310);
    for (uint32_t i = 0; i < count; ++i) {
        x[i] = (static_cast<int>(generator() % 4097) - 2048) / 64.0f;
        y[i] = (static_cast<int>(generator() % 4097) - 2048) / 32.0f;
    }
    Check(aclrtMemcpy(acl.x, bytes, x.data(), bytes, ACL_MEMCPY_HOST_TO_DEVICE), "copy x");
    Check(aclrtMemcpy(acl.y, bytes, y.data(), bytes, ACL_MEMCPY_HOST_TO_DEVICE), "copy y");
    Check(aclrtMemcpy(acl.out, bytes, out.data(), bytes, ACL_MEMCPY_HOST_TO_DEVICE), "initialize out");

    const auto launch = [&]() { launch_addmul(acl.x, acl.y, acl.out, count, acl.stream); };
    for (int i = 0; i < 10; ++i) {
        launch();
    }
    Check(aclrtSynchronizeStream(acl.stream), "synchronize warmup");
    Check(aclrtMemcpy(out.data(), bytes, acl.out, bytes, ACL_MEMCPY_DEVICE_TO_HOST), "read out");
    for (uint32_t i = 0; i < count; ++i) {
        if (out[i] != (x[i] + y[i]) * y[i]) {
            throw std::runtime_error("AddMul mismatch at index " + std::to_string(i));
        }
    }

    return Measure(acl, launch);
}
}

int main(int argc, char **argv)
{
    try {
        if (argc != 3) throw std::invalid_argument("Usage: rsi_addmul DEVICE ELEMENTS");
        const int device = std::stoi(argv[1]);
        const int count = std::stoi(argv[2]);
        if (device < 0 || (count != 32768 && count != 262144)) {
            throw std::invalid_argument("Expected a device ID and 32768 or 262144 elements");
        }
        std::cout << Evaluate(device, count) << '\n';
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
