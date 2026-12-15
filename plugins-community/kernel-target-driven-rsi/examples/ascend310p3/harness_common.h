// Copyright (c) 2026 Huawei Technologies Co., Ltd.
// This program is free software, you can redistribute it and/or modify it under the terms and conditions of
// CANN Open Software License Agreement Version 2.0 (the "License").
// Please refer to the License for details. You may not use this file except in compliance with the License.
// THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
// INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
// See LICENSE in the root of the software repository for the full text of the License.

#ifndef CANNBOT_310P3_HARNESS_COMMON_H
#define CANNBOT_310P3_HARNESS_COMMON_H

#include <acl/acl.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>
#include <string>

namespace {
void Check(aclError result, const char *operation)
{
    if (result != ACL_SUCCESS) {
        throw std::runtime_error(std::string(operation) + " returned " + std::to_string(result));
    }
}

struct Resources {
    int device = -1;
    bool initialized = false;
    aclrtStream stream = nullptr;
    aclrtEvent start = nullptr;
    aclrtEvent end = nullptr;
    void *x = nullptr;
    void *y = nullptr;
    void *out = nullptr;

    ~Resources()
    {
        if (stream) aclrtSynchronizeStream(stream);
        if (x) aclrtFree(x);
        if (y) aclrtFree(y);
        if (out) aclrtFree(out);
        if (start) aclrtDestroyEvent(start);
        if (end) aclrtDestroyEvent(end);
        if (stream) aclrtDestroyStream(stream);
        if (device >= 0) aclrtResetDevice(device);
        if (initialized) aclFinalize();
    }
};

void Initialize(Resources &acl, int device)
{
    Check(aclInit(nullptr), "aclInit");
    acl.initialized = true;
    Check(aclrtSetDevice(device), "aclrtSetDevice");
    acl.device = device;
    const char *soc = aclrtGetSocName();
    if (!soc || std::string(soc) != "Ascend310P3") {
        throw std::runtime_error("Expected Ascend310P3");
    }
    Check(aclrtCreateStream(&acl.stream), "aclrtCreateStream");
}

template <typename Launch>
double Measure(Resources &acl, const Launch &launch)
{
    Check(aclrtCreateEvent(&acl.start), "create start event");
    Check(aclrtCreateEvent(&acl.end), "create end event");
    constexpr int repetitions = 100;
    std::array<double, 5> times{};
    for (auto &time : times) {
        Check(aclrtRecordEvent(acl.start, acl.stream), "record start event");
        for (int i = 0; i < repetitions; ++i) {
            launch();
        }
        Check(aclrtRecordEvent(acl.end, acl.stream), "record end event");
        Check(aclrtSynchronizeStream(acl.stream), "synchronize timing batch");
        float milliseconds = 0;
        Check(aclrtEventElapsedTime(&milliseconds, acl.start, acl.end), "read device time");
        time = 1000.0 * milliseconds / repetitions;
        if (!std::isfinite(time) || time <= 0) {
            throw std::runtime_error("Invalid device event duration");
        }
    }
    std::sort(times.begin(), times.end());
    return times[times.size() / 2];
}
}

#endif
