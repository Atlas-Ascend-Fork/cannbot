/**
 * Copyright (c) 2026 Huawei Technologies Co., Ltd.
 * This program is free software, you can redistribute it and/or modify it under the terms and conditions of
 * CANN Open Software License Agreement Version 2.0 (the "License").
 * Please refer to the License for details. You may not use this file except in compliance with the License.
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
 * INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
 * See LICENSE in the root of the software repository for the full text of the License.
 */

#ifndef CRC_EXP_SMOKE_H
#define CRC_EXP_SMOKE_H
#include <type_traits>
#include "kernel_operator.h"
#include "exp_tiling_data.h"

namespace NsExp {
using namespace AscendC;
// One in-flight tile, 4096 elements, contiguous whole-tile partitions.
// blockFactor carries the active core count for this baseline.
template <typename T>
class ExpKernel {
public:
    __aicore__ inline void Init(GM_ADDR x, GM_ADDR y, const ExpTilingData* t)
    {
        n_ = t->totalNum;
        tile_ = t->ubFactor;
        cores_ = t->blockFactor;
        scale_ = t->scale;
        shift_ = t->shift;
        logBase_ = t->logBase;
        applyBase_ = t->applyBase;
        x_.SetGlobalBuffer(reinterpret_cast<__gm__ T*>(x), n_);
        y_.SetGlobalBuffer(reinterpret_cast<__gm__ T*>(y), n_);
        pipe_.InitBuffer(in_, 1, tile_ * sizeof(T));
        pipe_.InitBuffer(out_, 1, tile_ * sizeof(T));
        pipe_.InitBuffer(a_, tile_ * sizeof(float));
        pipe_.InitBuffer(b_, tile_ * sizeof(float));
    }
    __aicore__ inline void Process()
    {
        const int64_t full = n_ / tile_, tail = n_ % tile_;
        const int64_t id = GetBlockIdx(), base = full / cores_, extra = full % cores_;
        const int64_t first = id * base + (id < extra ? id : extra);
        const int64_t count = base + (id < extra ? 1 : 0);
        for (int64_t i = 0; i < count; ++i)
            Tile((first + i) * tile_, tile_);
        if (id == cores_ - 1 && tail) {
            constexpr int64_t quantum = 32 / sizeof(T);
            const int64_t prefix = tail / quantum * quantum;
            if (prefix)
                Tile(full * tile_, prefix);
            // Only the last core rewrites its own preceding DMA block.
            if (tail % quantum)
                Tile(n_ - quantum, quantum);
        }
    }

private:
    __aicore__ inline void Tile(int64_t offset, int64_t count)
    {
        auto input = in_.template AllocTensor<T>();
        DataCopy(input, x_[offset], count);
        in_.EnQue(input);
        input = in_.template DeQue<T>();
        auto output = out_.template AllocTensor<T>();
        auto a = a_.Get<float>();
        auto b = b_.Get<float>();
        if constexpr (std::is_same_v<T, float>) {
            Muls(a, input, scale_, count);
        } else {
            Cast(a, input, RoundMode::CAST_NONE, count);
            PipeBarrier<PIPE_V>();
            Muls(b, a, scale_, count);
            a = b;
        }
        PipeBarrier<PIPE_V>();
        Adds(b, a, shift_, count);
        PipeBarrier<PIPE_V>();
        if (applyBase_) {
            Muls(a, b, logBase_, count);
            PipeBarrier<PIPE_V>();
            b = a;
        }
        if constexpr (std::is_same_v<T, float>) {
            Exp(output, b, count);
        } else {
            Exp(a, b, count);
            PipeBarrier<PIPE_V>();
            constexpr auto mode = std::is_same_v<T, bfloat16_t> ? RoundMode::CAST_RINT : RoundMode::CAST_NONE;
            Cast(output, a, mode, count);
        }
        out_.EnQue(output);
        in_.FreeTensor(input);
        output = out_.template DeQue<T>();
        DataCopy(y_[offset], output, count);
        out_.FreeTensor(output);
    }
    TPipe pipe_;
    TQue<QuePosition::VECIN, 1> in_;
    TQue<QuePosition::VECOUT, 1> out_;
    TBuf<TPosition::VECCALC> a_, b_;
    GlobalTensor<T> x_, y_;
    int64_t n_, tile_, cores_;
    float scale_, shift_, logBase_;
    int32_t applyBase_;
};
} // namespace NsExp
#endif
