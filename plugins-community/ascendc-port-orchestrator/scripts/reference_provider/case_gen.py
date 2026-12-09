# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Op-agnostic test case generator for Phase O2.5 Reference Provider.

Given an operation schema and coverage tier, emit cases across three independent
bands rather than a full cross-product:

* Band A stresses shapes, including tails, alignment, partitioning, tiles,
  primes, and multidimensional layouts.
* Band B stresses distributions at a representative shape with one, two, or
  three seeds depending on the tier.
* Band C sweeps each scalar input's `probe_values` at the base shape.

A full shapes-by-distributions-by-seeds product would produce hundreds of
sign-off cases. Independent sweeps retain the highest-value coverage at roughly
forty to fifty cases. An operation that needs a specific cross-product, such as
a shape-dependent denormal case, should append explicit cases in its per-op
`input_gen.py`.

The primary call and result contract is:

```python
cases = generate_cases(schema, coverage_tier="sign_off", dtype=torch.float32)
```

Each result has integer `idx`, string `name`, integer-list `shape`, and an
`inputs` mapping from input name to tensor or scalar.

Core schema example:

```python
schema = {
    "op_name": "babelstream_triad",
    "formula": "a[i] = b[i] + scalar*c[i]",
    "tensor_inputs": [
        {"name": "b", "role": "operand"},
        {"name": "c", "role": "operand"},
    ],
    "scalar_inputs": [
        {
            "name": "scalar",
            "dtype": "float",
            "default": 0.4,
            "probe_values": [0.4, -0.4, 0.0, -1.0],
        },
    ],
    "tensor_output": "a",
    "rank": 1,
}
```

For fused operations with interdependent shapes, `base_shape_filter` rejects
invalid bases. Each tensor entry may override the global `dtype`; provide a
`shape_derive` callable taking either `base_shape` or
`base_shape, scalars_dict`; and provide a `value_gen` callable taking element
count, dtype, and seed. A tensor without `shape_derive` uses the base shape.

The optional tensor `invariant` accepts `permutation`, `positive`,
`non_negative`, or `index_range:<N>`, where N is an integer literal or scalar
input name. Correlated-cancellation and sprinkle bands do not overwrite a
tensor carrying one of these invariants, which keeps generated cases
semantically valid.

Optional tensor primitive, introduced in V1.6.B:

```python
tensor_inputs = [
    {"name": "input"},
    {"name": "target", "dtype": torch.int64, "invariant": "index_range_dim:dim"},
    {"name": "weight", "optional": True},
]
```

Each optional tensor doubles the presence combinations. The absent variant
stores Python `None` in `inputs[name]`, so a reference such as
`Model.forward(weight=None)` and the kernel under test both exercise the
unweighted path. The empirical anchor is 25_NLLLoss: 13 of 20 JSON cases use
`weight=None`, and preserving both variants exposed a one-character weighted
sum defect that an always-absent input would have missed.

Variable-length list primitive, introduced in V1.7:

```python
tensor_inputs = [
    {
        "name": "tensors",
        "kind": "list_of_tensors",
        "list_length_plan": [2, 3, 4],
        "per_item_shape_derive": lambda base, index, length: base,
    },
]
```

For every planned length N, the generated input is a Python list of N tensors.
The optional per-item shape callable may take three arguments
`base_shape, item_index, list_length` or four arguments with `scalars` added;
when omitted, every item uses the base shape. Combine this primitive with an
axis scalar such as `dim` for operations like `torch.cat`. It closes the
variable-length-input limitation previously documented for 13_Cat, 14_Split,
and similar operations.

A scalar entry may provide `derive`, a callable from base shape to value that
overrides `default`. Its optional `invariant` accepts `positive`,
`non_negative`, or informational `le:<other_scalar_name>`. The first two stop
the correlated-cancellation band from flipping the scalar's sign.

Coverage tiers are inclusive. `pilot` uses about 15 cases and one seed;
`sign_off` adds tail, degenerate, core-boundary, prime, and 2D-equivalence
shapes plus a second seed for about 50 cases; `production` adds NaN and Inf,
three seeds, three tile-boundary variants per distribution, and exhaustive
shape cross-products for about 150 cases.

Reduction-order semantics, indexed/scatter conjoint-shape semantics, and
multi-dtype precision policies may require operation-specific extensions.

Per-operation usage:

```python
from case_gen import generate_cases

SCHEMA = {...}
cases = generate_cases(SCHEMA, coverage_tier="sign_off", dtype=torch.float32)
torch.save(
    {"dtype": "float32", "op": SCHEMA["op_name"], "schema": SCHEMA, "cases": cases},
    "inputs.pt",
)
```
"""

from __future__ import annotations

import hashlib
from functools import partial
import math
import struct
from typing import Any, NamedTuple

import torch

# Coverage knobs
_TIER_SHAPE_EDGES = {
    "pilot": False,
    "sign_off": True,
    "production": True,
}
_TIER_SEEDS_PER_DIST = {
    "pilot": 1,
    "sign_off": 2,
    "production": 3,
}
_TIER_NAN_INF = {
    "pilot": False,
    "sign_off": False,
    "production": True,
}
_TIER_2D_EQUIV = {
    "pilot": False,
    "sign_off": True,
    "production": True,
}


# Hardware constants used to generate alignment-stress shapes. Current target is A5
# (Ascend950PR): 56 AIV cores, 32B alignment (= 8 fp32 / 16 fp16). UB tile size
# varies per kernel design but 4096 fp32 is a common choice (produces 16 KB × queues).
_A5 = {
    "n_cores": 56,
    "align_elems_fp32": 8,  # 32B / 4B
    "align_elems_fp16": 16,
    "default_tile_elems": 4096,
}


def _dtype_eps(dt: torch.dtype) -> float:
    return {
        torch.float32: 1.19e-7,
        torch.float16: 9.77e-4,
        torch.bfloat16: 7.81e-3,
        torch.float64: 2.22e-16,
    }[dt]


def _dtype_smallest_normal(dt: torch.dtype) -> float:
    return {
        torch.float32: 1.175494e-38,
        torch.float16: 6.103e-5,
        torch.bfloat16: 1.175494e-38,  # same mantissa range as fp32
        torch.float64: 2.225074e-308,
    }[dt]


def _shape_plan(coverage_tier: str, dtype: torch.dtype, rank: int) -> list[dict]:
    """Return list of {name, shape} pairs for this coverage tier.

    1D shapes span: degenerate / align-boundary / core-boundary / tile-boundary /
    typical / prime-non-aligned. 2D shapes added at sign_off+ when rank allows.
    """
    align = (
        _A5["align_elems_fp32"] if dtype != torch.float16 else _A5["align_elems_fp16"]
    )
    cores = _A5["n_cores"]
    tile = _A5["default_tile_elems"]

    shapes = []

    # --- TIER 1: TYPICAL (always) ---
    shapes += [
        {"name": "typical_1k", "shape": [1024]},
        {"name": "typical_32k", "shape": [32 * 1024]},
        {"name": "typical_1m", "shape": [1024 * 1024]},
    ]

    # --- TIER 2 (sign_off+): shape edges ---
    if _TIER_SHAPE_EDGES[coverage_tier]:
        shapes += [
            # Degenerate
            {"name": "degen_n1", "shape": [1]},
            {"name": "degen_n7", "shape": [align - 1]},  # below alignment
            # Align boundary
            {"name": "align_1u", "shape": [align]},  # exactly 1 aligned unit
            {"name": "align_1u_plus1", "shape": [align + 1]},  # 1 unit + 1 tail
            # Core-partition boundary
            {
                "name": "core_lt_cores",
                "shape": [cores - 1],
            },  # fewer elements than cores
            {"name": "core_eq_cores", "shape": [cores * align]},  # exactly 1 unit/core
            {
                "name": "core_not_multiple",
                "shape": [cores * align + 3],
            },  # 3-tail, uneven
            # Tile boundary
            {"name": "tile_minus1", "shape": [tile - 1]},  # 1-short of tile
            {"name": "tile_plus1", "shape": [tile + 1]},  # 1-over tile
            {"name": "tile_2_minus1", "shape": [2 * tile - 1]},
            # Prime / non-aligned (truly off-grid)
            {"name": "prime_1009", "shape": [1009]},
            {"name": "prime_32771", "shape": [32771]},
            # 2D equivalent (rank check)
        ]
        if rank >= 2 and _TIER_2D_EQUIV[coverage_tier]:
            shapes += [
                {"name": "d2_32x32", "shape": [32, 32]},  # = 1024 flat
                {
                    "name": "d2_64x16",
                    "shape": [64, 16],
                },  # = 1024 flat, different layout
            ]
        # P0aaa-extension (2026-05-06): rank-3 base_shape plan for ops like
        # 6_QuantMatmul [m,k,n], 9_QuantMatmulReduceSum [batch,m,k]. Multiple
        # representatives covering small / typical / non-square / batch=1.
        # base_shape_filter still gates which apply per-op.
        if rank >= 3 and _TIER_2D_EQUIV[coverage_tier]:
            shapes += [
                {"name": "d3_small", "shape": [16, 64, 64]},  # small all-square
                {"name": "d3_typical", "shape": [64, 256, 256]},  # typical
                {"name": "d3_non_square", "shape": [32, 128, 384]},  # non-square m≠k≠n
                {"name": "d3_batch1", "shape": [1, 256, 256]},  # batch=1 edge
                {"name": "d3_align_k", "shape": [16, 16, 256]},  # k at align boundary
                {"name": "d3_prime_inner", "shape": [16, 113, 64]},  # prime inner dim
            ]
        # rank-4 base_shape plan for ops like 2_FFN [M,K1,N1,N2],
        # 8_WeightQuantBatchmatmul [B,M,K,N], 1_LSTM-like [B,T,D,H].
        if rank >= 4 and _TIER_2D_EQUIV[coverage_tier]:
            shapes += [
                {"name": "d4_small", "shape": [16, 64, 64, 64]},  # all-square small
                {"name": "d4_typical", "shape": [64, 256, 256, 256]},  # typical
                {"name": "d4_non_square", "shape": [32, 128, 256, 64]},  # K1≠N1≠N2
                {"name": "d4_m1", "shape": [1, 256, 256, 256]},  # M=1 edge
                {
                    "name": "d4_align_inner",
                    "shape": [16, 16, 32, 64],
                },  # align-boundary inner dims
            ]

    # --- TIER 3 (production): even more boundaries ---
    if coverage_tier == "production":
        shapes += [
            {"name": "tile_3_plus3", "shape": [3 * tile + 3]},
            {"name": "huge_8m", "shape": [8 * 1024 * 1024]},  # multi-tile stress
        ]

    return shapes


# ---------------------------------------------------------------------------
# Op-class-aware SEMANTIC shape bands (2026-06-08, owner case_gen-coverage directive).
#
# `_shape_plan` above is systematic on HW edges (align/tile/core/prime) but NOT on
# DOMAIN-SEMANTIC bands: an attention op's correctness + tiling pivot on seqlen-tile
# crossings and head-dim splits; a matmul's on M/N/K bands. For ops that declare an
# `op_class`, the engine prepends op-class-specific semantic shape bands so a
# benchmark-LESS schema gets comprehensive domain coverage BY CONSTRUCTION — the
# domain knowledge lives in the ENGINE and any op of that class inherits it.
#
# Bar (owner 2026-06-08): case_gen self-generated coverage ≥ a curated benchmark
# (e.g. FA V2-64) WITHOUT needing the benchmark — because real a3-port/op-gen agents
# have no benchmark reference, only case_gen output. Reconcile + the V2-64 bands:
# docs/analysis/FA_VERIFY_SET_VS_SPEC64_RECONCILE_2026_06_08.md and
# docs/analysis/CASE_GEN_VS_V2_FA_COVERAGE_2026_06_05.md §5.
#
# Add a new op-class = register a band-emitter in `_OP_CLASS_SHAPE_BANDS`. Each emitter
# returns [{name, shape}] in the op-class's canonical base layout (attention base =
# rank-4 [B, S, N, D]; `make_layout_dispatch` then views it as BSH/SBH/BNSD/BSND).
# OPT-IN: fires only when `schema["op_class"]` matches a registered emitter; ops
# without `op_class` are byte-identical to before (no behavior change, all-op safe).
# ---------------------------------------------------------------------------


def _attention_layout_cases():
    return [
        {("name"): ("attn_b4_n32_s512_d64"), ("shape"): [4, 512, 32, 64]},
        {("name"): ("attn_b2_n16_s256_d128"), ("shape"): [2, 256, 16, 128]},
        {
            ("name"): ("attn_b1_n4_s192_d640"),
            ("shape"): [1, 192, 4, 640],
            ("scalars"): {("input_layout"): ("BNSD"), ("keep_prob"): 0.9},
        },
        {
            ("name"): ("attn_b1_n2_s384_d768"),
            ("shape"): [1, 384, 2, 768],
            ("scalars"): {("input_layout"): ("SBH"), ("keep_prob"): 0.8},
        },
    ]


def _attention_axis_bands():
    axes = [
        ("D", 3, [64, 128, 256, 512, 640, 768]),
        ("S", 1, [64, 128, 192, 256, 384, 512]),
        ("B", 0, [1, 2, 4]),
        ("N", 2, [8, 16, 32]),
    ]
    bands = []
    for label, axis, values in axes:
        for value in values:
            shape = [1, 256, 8, 128]
            shape[axis] = value
            bands.append({"name": f"attn_{label}{value}", "shape": shape})
    return bands


def _attention_shape_bands(
    coverage_tier: str, dtype: torch.dtype, rank: int
) -> list[dict]:
    """FA / attention semantic shape bands. Base layout = rank-4 [B, S, N, D].

    Covers the domain stressors FA correctness + tiling pivot on (which the generic
    `_shape_plan` square-ish shapes miss):
      - D (head_dim): single-tile (64/128) / multi-tile boundary (256) / multi-tile
        (512) / non-pow2 multi-tile (640) / max (768) — incl 640/768 the generic plan
        NEVER emits (the exact V2-64 gap that produced the case-gen reconcile).
      - S (seqlen): tile multiples + tails (64/128/192/256/384/512).
      - B (batch): 1/2/4.   N (head_num): 8/16/32.
    Systematic one-axis-at-a-time sweep around a baseline + representative combinations
    — comparable-to-exceeds a hand-curated set (FA V2-64) without a full cross-product.
    dtype + layout sweeps multiply via schema['dtypes'] + make_layout_dispatch.
    """
    if rank != 4:
        return []
    base_batch, base_sequence, base_heads = 1, 256, 8
    if not _TIER_SHAPE_EDGES[coverage_tier]:
        return [
            {
                "name": "attn_typ_d128",
                "shape": [base_batch, base_sequence, base_heads, 128],
            },
            {"name": "attn_typ_d64", "shape": [base_batch, 128, base_heads, 64]},
        ]
    bands = _attention_axis_bands()
    bands += _attention_layout_cases()
    bands += [
        {
            ("name"): ("attn_d128_drop"),
            ("shape"): [base_batch, base_sequence, base_heads, 128],
            ("scalars"): {("keep_prob"): 0.9},
        },
        {
            ("name"): ("attn_d512_drop"),
            ("shape"): [1, 128, 8, 512],
            ("scalars"): {("keep_prob"): 0.8},
        },
    ]
    if coverage_tier == "production":
        bands.append({"name": "attn_b4_n8_s512_d768", "shape": [4, 512, 8, 768]})
    return bands


def _matmul_shape_bands(
    coverage_tier: str, dtype: torch.dtype, rank: int
) -> list[dict]:
    """Matmul / GEMM semantic shape bands. Base layout = rank-3 [M, N, K]; the schema's
    shape_derive views it as A=[M,K], B=[K,N] (+ optional transpose/quant variants).

    A matmul's correctness + tiling pivot on cube-tile crossings (the 16x16x16 fractal /
    256-element L1 block on A5), NOT on square align edges — so the generic `_shape_plan`
    misses them. Bands sweep each of M / N / K across single-tile / multi-tile / tail
    (tile + remainder, off-by-one) + the tall-skinny / short-wide / deep-K aspect ratios
    that stress the accumulate-vs-output-tile balance. This is the 2nd op-class emitter —
    it proves the op-class mechanism generalizes (same registry, same per-plan scalar
    override, different domain bands).
    """
    if rank != 3:
        # matmul base is rank-3 [M,N,K]; nothing semantic to add at other ranks.
        return []
    bM, bN, bK = 256, 256, 256
    if not _TIER_SHAPE_EDGES[coverage_tier]:
        return [
            {"name": "mm_typ", "shape": [256, 256, 256]},
            {"name": "mm_small", "shape": [64, 64, 64]},
        ]
    MNK_BANDS = [16, 64, 256, 512, 1024]  # single-tile -> multi-tile
    TAILS = [17, 255, 257]  # tile-boundary tails: tile-1, tile, tile+1
    bands: list[dict] = []
    for m in MNK_BANDS:
        bands.append({"name": f"mm_M{m}", "shape": [m, bN, bK]})
    for n in MNK_BANDS:
        bands.append({"name": f"mm_N{n}", "shape": [bM, n, bK]})
    for k in MNK_BANDS:
        bands.append({"name": f"mm_K{k}", "shape": [bM, bN, k]})
    for t in TAILS:
        bands.append({"name": f"mm_Mtail{t}", "shape": [t, bN, bK]})
        bands.append(
            {"name": f"mm_Ktail{t}", "shape": [bM, bN, t]}
        )  # K tail = reduction-depth remainder
    bands += [  # aspect-ratio stressors
        {"name": "mm_tall_skinny", "shape": [2048, 64, 256]},  # M >> N
        {"name": "mm_short_wide", "shape": [64, 2048, 256]},  # N >> M
        {"name": "mm_deep_k", "shape": [256, 256, 2048]},  # large reduction depth
    ]
    if coverage_tier == "production":
        bands.append({"name": "mm_large", "shape": [4096, 4096, 4096]})  # max stress
    return bands


# Registry: op_class (lowercased) -> band-emitter(coverage_tier, dtype, rank) -> [{name, shape}].
# Generalizes — register conv, moe-routing, etc. the same way (attention + matmul below).
_OP_CLASS_SHAPE_BANDS = {
    "attention": _attention_shape_bands,
    "fa_class": _attention_shape_bands,  # alias for the FA-class tag
    "matmul": _matmul_shape_bands,
    "gemm": _matmul_shape_bands,  # alias
}


def _op_class_shape_bands(
    op_class: "str | None", coverage_tier: str, dtype: torch.dtype, rank: int
) -> list[dict]:
    """Dispatch to the op-class semantic band-emitter; [] if no op_class / none registered."""
    if not op_class:
        return []
    emitter = _OP_CLASS_SHAPE_BANDS.get(str(op_class).lower())
    if emitter is None:
        return []
    return emitter(coverage_tier, dtype, rank)


def _distribution_plan(coverage_tier: str) -> list[dict]:
    """Return list of {name, gen_fn} for this tier.

    gen_fn: called as fn(n_elem, dtype, seed) -> torch.Tensor of shape (n_elem,).
    """
    plans = []

    def mk_const(v):
        return lambda n, dt, _seed: torch.full((n,), v, dtype=dt)

    def mk_randn():
        return lambda n, dt, seed: torch.randn(
            n, generator=torch.Generator().manual_seed(seed), dtype=dt
        )

    def mk_uniform(lo, hi):
        def _f(n, dt, seed):
            g = torch.Generator().manual_seed(seed)
            return (torch.rand(n, generator=g, dtype=dt) * (hi - lo) + lo).to(dt)

        return _f

    def mk_uniform_dtype_large():
        # large-but-VALID magnitude stressor. Scaled to sqrt(finfo(dtype).max)/16
        # so that pairwise products AND moderate accumulation (reduction depth up
        # to ~256 — covers FA Q@K over head-dim and topK/seq reductions) stay
        # within the dtype range. This is:
        #   * large (fp16 ~8-16, bf16 ~1e18 — far above the ~N(0,1) `uniform`
        #     distribution, stressing the high-magnitude regime), AND
        #   * finite (never inf on cast — the old fixed [1e20,1e30] made every
        #     fp16 value inf since finfo(fp16).max=6.5e4 → degenerate all-inf
        #     INPUTS → fp64 oracle nan/inf → unscoreable), AND
        #   * SCOREABLE for accumulation ops (gradients don't overflow the dtype).
        # Generated in fp32 then cast for precision. (Ops with very deep (>256)
        # accumulation may still overflow; the scorer's degenerate-guard handles
        # non-finite references — but the INPUTS are always valid + finite.)
        def _f(n, dt, seed):
            g = torch.Generator().manual_seed(seed)
            m = float(torch.finfo(dt).max) if dt.is_floating_point else 1e30
            scale = math.sqrt(m) / 16.0
            lo, hi = 0.5 * scale, 1.0 * scale
            vals = torch.rand(n, generator=g, dtype=torch.float32) * (hi - lo) + lo
            return vals.to(dt)

        return _f

    def mk_uniform_dtype_small():
        # small-but-REPRESENTABLE stressor scaled to the dtype's smallest normal.
        # The old fixed [1e-30,1e-20] underflowed every fp16 value to 0 (fp16
        # smallest-normal ~6e-5), making small_mag a trivial all-zero case.
        def _f(n, dt, seed):
            g = torch.Generator().manual_seed(seed)
            tiny = float(torch.finfo(dt).tiny) if dt.is_floating_point else 1e-20
            lo, hi = tiny * 16.0, tiny * 1024.0
            vals = torch.rand(n, generator=g, dtype=torch.float32) * (hi - lo) + lo
            return vals.to(dt)

        return _f

    def mk_mixed_sign():
        def _f(n, dt, seed):
            g1 = torch.Generator().manual_seed(seed)
            g2 = torch.Generator().manual_seed(seed + 17)
            t = torch.randn(n, generator=g1, dtype=dt)
            mask = (torch.rand(n, generator=g2) < 0.5).to(dt) * 2 - 1
            return (t * mask).to(dt)

        return _f

    def mk_denormal():
        def _f(n, dt, seed):
            g = torch.Generator().manual_seed(seed)
            small = _dtype_smallest_normal(dt)
            return (
                torch.rand(n, generator=g, dtype=dt) * (1.5 * small) + 0.5 * small
            ).to(dt)

        return _f

    def mk_cancellation_pair(scalar_val):
        """For cancellation, we need correlated tensors; caller handles."""
        return scalar_val  # signal

    # --- Core distributions (all tiers) ---
    plans += [
        {"tag": "const_sanity", "kind": "const", "fn": mk_const(1.0)},
        {"tag": "uniform", "kind": "randn", "fn": mk_randn()},
        {"tag": "large_mag", "kind": "single", "fn": mk_uniform_dtype_large()},
        {"tag": "small_mag", "kind": "single", "fn": mk_uniform_dtype_small()},
        {"tag": "denormal", "kind": "single", "fn": mk_denormal()},
        {"tag": "mixed_sign", "kind": "single", "fn": mk_mixed_sign()},
    ]

    if coverage_tier in ("sign_off", "production"):
        plans += [
            {
                "tag": "cancellation",
                "kind": "correlated_cancel",
            },  # custom handling below
            {
                "tag": "const_near_zero",
                "kind": "const",
                "fn": mk_const(_dtype_eps(torch.float32) * 5),
            },
        ]

    if _TIER_NAN_INF[coverage_tier]:
        # WARNING: NaN cases break `torch.equal` bit-exact comparison since NaN != NaN.
        # verify.py must use NaN-aware compare (equal_nan=True or same-mask + value check)
        # when production tier cases are present. Pilot/sign_off do NOT emit these.
        plans += [
            {"tag": "sparse_nan", "kind": "sprinkle_nan"},
            {"tag": "sparse_inf", "kind": "sprinkle_inf"},
        ]

    return plans


def _mk_tensor(gen_fn, shape: list[int], dtype: torch.dtype, seed: int) -> torch.Tensor:
    """Generate a 1D tensor of correct product-of-shape size, then reshape."""
    n = int(math.prod(shape))
    flat = gen_fn(n, dtype, seed)
    return flat.reshape(*shape)


def _tensor_shape_for(
    tinput: dict, base_shape: list[int], scalars: dict[str, Any] | None = None
) -> list[int]:
    """Compute per-tensor shape. Uses shape_derive if present, else base_shape.

    shape_derive contract:
      - 1-arg:  callable(base_shape) -> list[int]  (current behavior, backward-compat)
      - 2-arg:  callable(base_shape, scalars) -> list[int]  (added 2026-04-24)
        lets tensor shapes depend on scalar inputs — e.g. op#3 sampled_token_ids
        shape [num_queries, 1] where num_queries is a scalar input derived per-case.

    Example for op#11 (base_shape [N, 2H], 1-arg derive):
        x:      lambda s: list(s)            → [N, 2H]
        ws:     lambda s: [1, s[-1]]         → [1, 2H]

    Example for op#3 (base_shape [num_seqs], 2-arg derive, num_queries is derived scalar):
        sampled_token_ids: lambda s, sc: [sc["num_queries"], 1]
        block_tables:      lambda s, sc: [s[0], sc["max_blocks_per_seq"]]
    """
    import inspect

    derive = tinput.get("shape_derive")
    if derive is None:
        return list(base_shape)
    try:
        sig = inspect.signature(derive)
        positional_kinds = (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
        n_positional = sum(
            1 for p in sig.parameters.values() if p.kind in positional_kinds
        )
    except (TypeError, ValueError):
        n_positional = 1  # fallback: assume 1-arg
    if n_positional >= 2:
        result = derive(list(base_shape), dict(scalars or {}))
    else:
        result = derive(list(base_shape))
    if not isinstance(result, (list, tuple)) or not all(
        isinstance(x, int) and x >= 0 for x in result
    ):
        raise ValueError(
            f"shape_derive for {tinput.get('name')!r} returned {result!r}; "
            f"must be list[int] of non-negative ints"
        )
    return list(result)


def make_layout_dispatch(
    layouts: dict[str, "list[int] | callable"],
    *,
    scalar_name: str = "input_layout",
) -> "callable":
    """P0aba_layout_dispatch (2026-05-07): build a 2-arg shape_derive that
    dispatches per-tensor shape based on a string-typed scalar.

    Designed for L4 attention-class ops where the operator accepts multiple
    layout strings (BSH / SBH / BSND / BNSD / TND etc.) that collapse or
    permute the same logical (B, S, N, D) dimensions:

        BSH  → [B, S, N*D]    (rank-3, head-dim collapsed into H)
        SBH  → [S, B, N*D]    (rank-3)
        BSND → [B, S, N, D]   (rank-4, head-dim explicit)
        BNSD → [B, N, S, D]   (rank-4, num_heads ahead of seq)
        TND  → [T, N, D]      (rank-3, batch+seq collapsed into T)

    All cases come from the SAME rank-4 base_shape (typically [B, S, N, D])
    and the layout scalar selects which view of those dims this tensor uses.
    Without this primitive, the SCHEMA author has to write the dispatch
    lambda by hand; this factory makes it declarative.

    Usage in SCHEMA:

        from case_gen import make_layout_dispatch

        SCHEMA = {
            "tensor_inputs": [
                {"name": "query",
                 "shape_derive": make_layout_dispatch({
                     "BSH":  lambda s: [s[0], s[1], s[2] * s[3]],
                     "SBH":  lambda s: [s[1], s[0], s[2] * s[3]],
                     "BSND": lambda s: [s[0], s[1], s[2], s[3]],
                     "BNSD": lambda s: [s[0], s[2], s[1], s[3]],
                 })},
                # key/value follow same pattern...
            ],
            "scalar_inputs": [
                {"name": "input_layout", "dtype": "str",
                 "default": "BSH",
                 "probe_values": ["BSH", "SBH", "BSND", "BNSD"]},
            ],
            "rank": 4,  # base_shape is [B, S, N, D]
            ...
        }

    Args:
        layouts: dict mapping layout string → either a fixed shape list[int]
                 OR a callable(base_shape) → list[int]. Callable form lets
                 the layout consult the actual base dims. Fixed form is for
                 layouts that don't vary by base.
        scalar_name: name of the layout scalar in scalar_inputs (defaults to
                     "input_layout"; some ops use "layout_query" / "layout_kv").

    Returns:
        2-arg shape_derive callable suitable for a tensor_input's
        `shape_derive` field. case_gen's _tensor_shape_for detects 2-arg
        signature and passes scalars dict.

    Raises (when called):
        ValueError if the resolved layout value is not in the layouts dict
        (catches typos / missing layout entries instead of silently
        falling back to base_shape).
    """

    def _dispatch(base, scalars):
        layout = scalars.get(scalar_name)
        if layout is None:
            raise ValueError(
                f"layout_dispatch: scalar {scalar_name!r} missing from scalars; "
                f"declare it in SCHEMA's scalar_inputs with probe_values "
                f"covering: {sorted(layouts.keys())}"
            )
        if layout not in layouts:
            raise ValueError(
                f"layout_dispatch: scalar {scalar_name}={layout!r} not in "
                f"declared layouts {sorted(layouts.keys())}; either add a "
                f"mapping for this layout OR remove it from probe_values"
            )
        spec = layouts[layout]
        if callable(spec):
            result = spec(base)
        elif isinstance(spec, (list, tuple)):
            result = spec
        else:
            raise ValueError(
                f"layout_dispatch: layouts[{layout!r}] must be list[int] or "
                f"callable(base) -> list[int], got {type(spec).__name__}"
            )
        return list(result)  # always return list (not tuple) per case_gen contract

    return _dispatch


def _tensor_dtype_for(tinput: dict, global_dtype: torch.dtype) -> torch.dtype:
    """Per-tensor dtype override (for heterogeneous ops like op#11 int32 x + fp32 scales)."""
    dt = tinput.get("dtype")
    if dt is None:
        return global_dtype
    if isinstance(dt, torch.dtype):
        return dt
    if isinstance(dt, str):
        mapping = {
            "float32": torch.float32,
            "float16": torch.float16,
            "bfloat16": torch.bfloat16,
            "float64": torch.float64,
            "int32": torch.int32,
            "int64": torch.int64,
            "int8": torch.int8,
            "bool": torch.bool,
        }
        if dt in mapping:
            return mapping[dt]
        raise ValueError(f"unknown dtype string {dt!r} in tensor_input")
    raise ValueError(f"dtype must be torch.dtype or str, got {type(dt)}")


def _build_inputs(
    tensor_inputs: list[dict],
    base_shape: list[int],
    default_gen_fn,
    global_dtype: torch.dtype,
    seed_base: int,
    force_gen_fn_per_tensor: dict | None = None,
    scalars: dict[str, Any] | None = None,
) -> dict[str, torch.Tensor]:
    """Construct all tensor inputs for one case, honoring per-tensor shape_derive + dtype.

    force_gen_fn_per_tensor: optional dict {tensor_name: callable(n, dtype, seed) -> tensor}
        Used by special bands (NaN sprinkle, cancellation) that want a specific tensor built
        differently from the band's default. HOWEVER: tensors declaring `invariant` in their
        schema entry (permutation / positive / non_negative / index_range:<N>) are exempt
        from forced override — those invariants must hold across all bands to keep cases
        semantically valid (fixes handover T12 "correlated_cancel breaks permutation").

    scalars: current per-case scalar values (for 2-arg shape_derive / invariant="index_range:<scalar>").
    """
    inputs: dict[str, torch.Tensor] = {}
    for i, tinput in enumerate(tensor_inputs):
        name = tinput["name"]
        # V1.7 (2026-05-21): list_of_tensors primitive. Build a Python list
        # of N tensors per scalars["__list_length__<name>"] (set by the
        # post-expansion pass `_expand_list_of_tensors_lengths`). Each item
        # may use per_item_shape_derive(base_shape, item_idx, N, scalars).
        if tinput.get("kind") == "list_of_tensors":
            inputs[name] = _build_list_of_tensors_item(
                tinput,
                base_shape,
                default_gen_fn,
                global_dtype,
                seed_base + i * 17,
                scalars or {},
            )
            continue
        shape = _tensor_shape_for(tinput, base_shape, scalars)
        dtype = _tensor_dtype_for(tinput, global_dtype)
        seed = seed_base + i * 17
        invariant = tinput.get("invariant")

        # Resolve generator: (force EXCEPT when invariant prohibits) > per-tensor value_gen > invariant auto-gen > default
        forced = force_gen_fn_per_tensor and name in force_gen_fn_per_tensor
        if forced and not invariant:
            gen = force_gen_fn_per_tensor[name]
        elif "value_gen" in tinput and callable(tinput["value_gen"]):
            gen = tinput["value_gen"]
        elif invariant:
            gen = _mk_invariant_gen(invariant, tinput, scalars or {}, base_shape)
        else:
            gen = default_gen_fn

        # Non-float dtypes may not accept randn/rand from torch_generator; use int variant
        # (skip when invariant gen already handles dtype)
        if dtype in (torch.int8, torch.int32, torch.int64) and gen is default_gen_fn:
            gen = _mk_int_uniform_gen(tinput.get("int_range", (0, 1000)))
        if dtype == torch.bool and gen is default_gen_fn:
            gen = _mk_bool_uniform_gen()

        inputs[name] = _mk_tensor(gen, shape, dtype, seed)
    return inputs


def _build_list_of_tensors_item(
    tinput: dict,
    base_shape: list[int],
    default_gen_fn,
    global_dtype: torch.dtype,
    seed_base: int,
    scalars: dict[str, Any],
) -> list[torch.Tensor]:
    """V1.7 (2026-05-21): build the per-case list of tensors for a
    `kind="list_of_tensors"` input. Used by torch.cat / torch.stack / similar
    variadic-list ops.

    The current list length is read from scalars[`__list_length__<name>`],
    set by `_expand_list_of_tensors_lengths` during the post-expansion pass.
    If absent (single-length case or non-expanded usage), falls back to the
    first entry of `tinput["list_length_plan"]`.

    Each list item uses:
      - `per_item_shape_derive(base_shape, item_idx, list_length[, scalars])`
        if present, else `base_shape` (uniform list).
      - The tensor's global dtype + the default generator (same as a normal
        single-tensor input). Per-item dtype/invariant overrides are NOT
        supported in V1.7 (future work; YAGNI until a real op needs it).

    Returns: list[torch.Tensor] of length N.
    """
    import inspect

    name = tinput["name"]
    list_length_plan = tinput.get("list_length_plan")
    if not list_length_plan:
        raise ValueError(
            f"tensor_input {name!r} declared kind=list_of_tensors but "
            f"missing list_length_plan (need non-empty list[int])"
        )
    # Per-case length (post-expansion sets the per-case value; otherwise default
    # to first plan value so a single-length-test sweep still works).
    n = int(scalars.get(f"__list_length__{name}", list_length_plan[0]))
    if n <= 0:
        raise ValueError(
            f"tensor_input {name!r}: per-case list_length must be > 0, got {n}"
        )

    derive = tinput.get("per_item_shape_derive")
    dtype = _tensor_dtype_for(tinput, global_dtype)

    items: list[torch.Tensor] = []
    for item_idx in range(n):
        if derive is not None:
            try:
                n_params = len(inspect.signature(derive).parameters)
            except (TypeError, ValueError):
                n_params = 3
            if n_params >= 4:
                shape = derive(base_shape, item_idx, n, scalars)
            else:
                shape = derive(base_shape, item_idx, n)
            if not isinstance(shape, (list, tuple)) or not all(
                isinstance(d, int) for d in shape
            ):
                raise ValueError(
                    f"per_item_shape_derive for {name!r} item {item_idx}/{n} "
                    f"returned {shape!r}; expected list[int]"
                )
            shape = list(shape)
        else:
            shape = list(base_shape)

        gen = default_gen_fn
        if dtype in (torch.int8, torch.int32, torch.int64) and gen is default_gen_fn:
            gen = _mk_int_uniform_gen(tinput.get("int_range", (0, 1000)))
        if dtype == torch.bool and gen is default_gen_fn:
            gen = _mk_bool_uniform_gen()
        # Per-item seed: derive deterministically from seed_base + item_idx.
        items.append(_mk_tensor(gen, shape, dtype, seed_base + item_idx * 23))
    return items


def _dimension_index_upper(invariant, scalars, base_shape):
    scalar_name = invariant.split(":", 1)[1]
    if base_shape is None or len(base_shape) == 0:
        raise ValueError(
            (
                f"invariant="
                f"{invariant!r}"
                f" requires base_shape but caller passed None/empty. "
                f"_build_inputs must pass base_shape through to "
                f"_mk_invariant_gen."
            )
        )
    rank = len(base_shape)
    dim_raw = scalars.get(scalar_name)
    if dim_raw is None:
        raise ValueError(
            (
                f"invariant="
                f"{invariant!r}"
                f" refers to scalar "
                f"{scalar_name!r}"
                f" which is absent from per-case scalars "
                f"{sorted(scalars.keys())!r}"
                f". Make sure scalar "
                f"{scalar_name!r}"
                f" is declared in SCHEMA's scalar_inputs."
            )
        )
    dim_norm = int(dim_raw) if int(dim_raw) >= 0 else rank + int(dim_raw)
    if dim_norm < 0 or dim_norm >= rank:
        raise ValueError(
            (
                f"invariant="
                f"{invariant!r}"
                f": scalar "
                f"{scalar_name!r}"
                f"="
                f"{dim_raw!r}"
                f" normalizes to "
                f"{dim_norm}"
                f" which is out of bounds for rank="
                f"{rank}"
            )
        )
    upper = int(base_shape[dim_norm])
    if upper <= 0:
        raise ValueError(
            f"invariant={invariant!r}: base_shape[{dim_norm}]={upper} must be positive"
        )
    return upper


def _dimension_index_generator(
    invariant: str,
    tinput: dict,
    scalars: dict[str, Any],
    base_shape: list[int] | None = None,
):
    upper = _dimension_index_upper(invariant, scalars, base_shape)
    allow_dup = bool(tinput.get("allow_dup_indices", True))

    def _fn(n, dt, seed):
        g = torch.Generator().manual_seed(seed)
        if not allow_dup and n <= upper:
            return torch.randperm(upper, generator=g)[:n].to(dt)
        return torch.randint(0, upper, (n,), generator=g, dtype=dt)

    return _fn


def _scalar_index_generator(
    invariant: str,
    tinput: dict,
    scalars: dict[str, Any],
    base_shape: list[int] | None = None,
):
    spec = invariant.split(":", 1)[1]
    try:
        upper = int(spec)
    except ValueError as exc:
        upper = int(scalars.get(spec, 0))
        if upper <= 0:
            raise ValueError(
                (
                    f"invariant="
                    f"{invariant!r}"
                    f" refers to scalar "
                    f"{spec!r}"
                    f" which is "
                    f"{scalars.get(spec)!r}"
                    f" — must be positive integer. Make sure scalar "
                    f"{spec!r}"
                    f" has a `derive` or `default` that resolves before this "
                    f"tensor is built."
                )
            ) from exc
    allow_dup = bool(tinput.get("allow_dup_indices", False))

    def _fn(n, dt, seed):
        g = torch.Generator().manual_seed(seed)
        if not allow_dup and n <= upper:
            return torch.randperm(upper, generator=g)[:n].to(dt)
        return torch.randint(0, upper, (n,), generator=g, dtype=dt)

    return _fn


def _mk_invariant_gen(
    invariant: str,
    tinput: dict,
    scalars: dict[str, Any],
    base_shape: list[int] | None = None,
):
    """Generator factory for tensors with declared invariants.

    invariant ∈ {
        "permutation", "positive", "non_negative",
        "index_range:<spec>",
        "index_range_dim:<scalar>",      # NEW V3.7.5 (2026-05-02): scatter/gather/index ops
    }
    where <spec> is a scalar input name (resolved via scalars dict) or integer literal.

    `index_range_dim:<scalar>` resolves the upper bound dynamically per-case as
    `base_shape[normalize_dim(scalars[<scalar>], rank)]`. This is the canonical
    invariant for ops where index values must be valid offsets along a runtime-
    selected axis (torch.scatter, torch.gather, torch.index_select, torch.scatter_add,
    torch.gather along configurable dim). Without this, scalar-shaped ops like
    21_Scatter (where dim attr varies per-case and index.shape[dim] != x.shape[dim])
    cannot express "indices must be in [0, x.shape[dim])" cleanly. base_shape is
    the per-case base_shape passed by _build_inputs.
    """
    if invariant == "permutation":

        def _fn(n, dt, seed):
            g = torch.Generator().manual_seed(seed + 31337)
            return torch.randperm(n, generator=g).to(dt)

        return _fn
    if invariant == "non_negative":
        (lo, hi) = tinput.get("int_range", (0, 1000))

        def _fn(n, dt, seed):
            g = torch.Generator().manual_seed(seed)
            return torch.randint(max(0, lo), max(1, hi), (n,), generator=g, dtype=dt)

        return _fn
    if invariant == "positive":
        (lo, hi) = tinput.get("int_range", (1, 1000))
        lo = max(1, lo)

        def _fn(n, dt, seed):
            g = torch.Generator().manual_seed(seed)
            return torch.randint(lo, max(lo + 1, hi), (n,), generator=g, dtype=dt)

        return _fn
    if invariant.startswith("index_range_dim:"):
        return _dimension_index_generator(invariant, tinput, scalars, base_shape)
    if invariant.startswith("index_range:"):
        return _scalar_index_generator(invariant, tinput, scalars, base_shape)
    raise ValueError(f"unknown tensor invariant {invariant!r}")


def _mk_int_uniform_gen(int_range: tuple[int, int]):
    lo, hi = int_range

    def _f(n, dt, seed):
        g = torch.Generator().manual_seed(seed)
        return torch.randint(lo, hi, (n,), generator=g, dtype=dt)

    return _f


def _mk_bool_uniform_gen():
    def _f(n, _dt, seed):
        g = torch.Generator().manual_seed(seed)
        return torch.rand(n, generator=g) > 0.5

    return _f


def _base_shape_for_rank(rank: int) -> list[int]:
    """Pick a representative shape matching the op's rank for distribution-band cases.
    1D → [1024]; 2D → [32, 32]; 3D → [8, 8, 16]; 4D → [2, 2, 16, 16] (=1024 flat, last dim even for rotary-style ops);
    5D → [1, 2, 4, 8, 16] (=1024 flat; for video / 3D-conv / pool3d / NCDHW ops).
    """
    if rank == 1:
        return [1024]
    if rank == 2:
        return [32, 32]
    if rank == 3:
        return [8, 8, 16]
    if rank == 4:
        return [2, 2, 16, 16]
    if rank == 5:
        return [1, 2, 4, 8, 16]
    raise ValueError(f"rank={rank} not supported; extend _base_shape_for_rank.")


def _coerce_scalar_only(val, dtype_str):
    if dtype_str in ("int", "int32", "int64"):
        return int(val)
    if dtype_str == "bool":
        return bool(val)
    if dtype_str in ("str", "string"):
        return str(val)
    return float(val)


def _scalar_only_probe_values(s_spec, rank_for_probe):
    pv = s_spec.get("probe_values", [])
    if not callable(pv):
        return list(pv)
    import inspect as _inspect

    try:
        sig = _inspect.signature(pv)
        param_names = [p.name for p in sig.parameters.values()]
    except (TypeError, ValueError):
        param_names = []
    if param_names and param_names[0] in ("base_shape", "shape"):
        return list(pv(_base_shape_for_rank(rank_for_probe or 1)))
    return list(pv(rank_for_probe if rank_for_probe is not None else 1))


def _add_scalar_cross_case(cases, scalar_inputs, defaults, rank_for_probe):
    idx = len(cases)
    probed = [s for s in scalar_inputs if s.get("probe_values")]
    if len(probed) >= 2:
        (s1, s2) = (probed[0], probed[1])
        s1_values = _scalar_only_probe_values(s1, rank_for_probe)
        s2_values = _scalar_only_probe_values(s2, rank_for_probe)
        v1 = next((v for v in s1_values if v != s1.get("default")), None)
        v2 = next((v for v in s2_values if v != s2.get("default")), None)
        if v1 is not None and v2 is not None:
            inputs = dict(defaults)
            inputs[s1["name"]] = _coerce_scalar_only(v1, s1.get("dtype", "float"))
            inputs[s2["name"]] = _coerce_scalar_only(v2, s2.get("dtype", "float"))
            cases.append(
                {
                    ("idx"): idx,
                    ("name"): (f"scalar_cross_{s1['name']}_{v1}_{s2['name']}_{v2}"),
                    ("shape"): [],
                    ("inputs"): inputs,
                    ("meta"): {
                        ("band"): ("S_cross"),
                        ("scalars"): [s1[("name")], s2[("name")]],
                        ("values"): [v1, v2],
                        ("note"): ("interaction probe"),
                    },
                }
            )
            idx += 1


def _scalar_only_cases(schema: dict[str, Any], coverage_tier: str) -> list[dict]:
    """Scalar-only schema case generation (tensor_inputs empty).

    Coverage = baseline (all defaults) + per-scalar probe variants + at
    sign_off/production tier, also emit 1-2 "cross-probe" combinations
    (two scalars varied simultaneously) for interaction coverage.

    Each case's `inputs` dict is purely scalars. `shape` is omitted
    (set to [] — consumers should treat as "shape derived from scalars
    per op semantics"; edge_runner computes it at Model.forward time).
    """
    scalar_inputs = schema.get("scalar_inputs", [])
    defaults = {
        s["name"]: _coerce_scalar_only(s.get("default", 0), s.get("dtype", "float"))
        for s in scalar_inputs
    }
    cases = []
    idx = 0
    cases.append(
        {
            ("idx"): idx,
            ("name"): ("scalar_only_baseline"),
            ("shape"): [],
            ("inputs"): dict(defaults),
            ("meta"): {("band"): ("S_baseline"), ("note"): ("all defaults")},
        }
    )
    idx += 1
    rank_for_probe = schema.get("rank")
    for s_spec in scalar_inputs:
        name = s_spec["name"]
        dtype_str = s_spec.get("dtype", "float")
        for probe_v in _scalar_only_probe_values(s_spec, rank_for_probe):
            if probe_v == s_spec.get("default"):
                continue
            inputs = dict(defaults)
            inputs[name] = _coerce_scalar_only(probe_v, dtype_str)
            cases.append(
                {
                    ("idx"): idx,
                    ("name"): (f"scalar_{name}_{probe_v}"),
                    ("shape"): [],
                    ("inputs"): inputs,
                    ("meta"): {
                        ("band"): ("S_probe"),
                        ("scalar"): name,
                        ("value"): probe_v,
                    },
                }
            )
            idx += 1
    if coverage_tier in ("sign_off", "production"):
        _add_scalar_cross_case(cases, scalar_inputs, defaults, rank_for_probe)
    return cases


def _normal_tensor_values(numel, dtype, seed):
    generator = torch.Generator().manual_seed(seed)
    return torch.randn(numel, generator=generator, dtype=dtype)


class _CasePlan(NamedTuple):
    schema: dict[str, Any]
    tier: str
    dtype: torch.dtype
    tensor_inputs: list[dict]
    scalar_inputs: list[dict]
    tensor_names: list[str]
    defaults: dict[str, Any]
    scalar_dtypes: dict[str, str]
    shapes: list[dict]
    distributions: list[dict]
    base_shape: list[int]
    base_scalars: dict[str, Any]
    uniform_gen: Any
    max_case_tensor_bytes: int | None = None


def _merge_case_axis(merged, cases, axis, value, prefix):
    for case in cases:
        case = dict(case)
        case["idx"] = len(merged)
        case["name"] = f"{prefix}_{case['name']}"
        meta = dict(case.get("meta", {}))
        meta[axis] = value
        case["meta"] = meta
        merged.append(case)


def _cases_by_rank(schema, tier, dtype, generator):
    ranks = schema["ranks"]
    if not isinstance(ranks, (list, tuple)) or not ranks:
        raise ValueError("schema['ranks'] must be a non-empty list of ints")
    if "rank" in schema:
        raise ValueError(
            "schema cannot declare BOTH 'rank' (single) AND 'ranks' (list); use one"
        )
    merged = []
    for rank in ranks:
        sub_schema = dict(schema)
        sub_schema.pop("ranks", None)
        sub_schema["rank"] = int(rank)
        cases = generator(sub_schema, coverage_tier=tier, dtype=dtype)
        _merge_case_axis(merged, cases, "rank", int(rank), f"r{rank}")
    return merged


def _cases_by_dtype(schema, tier, generator):
    dtypes = schema["dtypes"]
    if not isinstance(dtypes, (list, tuple)) or not dtypes:
        raise ValueError("schema['dtypes'] must be a non-empty list of torch.dtype")
    sub_schema = dict(schema)
    sub_schema.pop("dtypes", None)
    merged = []
    for dtype in dtypes:
        cases = generator(sub_schema, coverage_tier=tier, dtype=dtype)
        tag = str(dtype).replace("torch.", "")
        _merge_case_axis(merged, cases, "dtype", tag, tag)
    return merged


def _case_shapes(schema, tier, dtype, shape_plan, shape_bands, base_shape_for_rank):
    rank = schema.get("rank", 1)
    shapes = shape_plan(tier, dtype, rank)
    bands = shape_bands(schema.get("op_class"), tier, dtype, rank)
    if bands:
        shapes = list(bands) + list(shapes)
    extra = schema.get("extra_shape_plans", [])
    if extra:
        shapes = list(extra) + list(shapes)
    shape_filter = schema.get("base_shape_filter")
    if shape_filter is not None:
        shapes = [entry for entry in shapes if shape_filter(entry["shape"])]
    base_shape = base_shape_for_rank(rank)
    if shape_filter is not None and not shape_filter(base_shape):
        if not shapes:
            raise ValueError(
                "base_shape_filter excludes default base_shape AND every shape_plan entry"
            )
        base_shape = shapes[0]["shape"]
    return shapes, base_shape


def _coerce_case_scalar(value, dtype_name):
    if dtype_name in ("int", "int32", "int64"):
        return int(value)
    if dtype_name == "bool":
        return bool(value)
    if dtype_name in ("str", "string"):
        return str(value)
    if dtype_name == "tuple_of_int":
        if isinstance(value, (list, tuple)):
            return tuple(int(item) for item in value)
        raise ValueError(
            f"tuple_of_int scalar value must be list/tuple, got {type(value).__name__}"
        )
    return float(value)


def _case_plan(
    schema, tier, dtype, shapes, base_shape, distributions, max_case_tensor_bytes=None
):
    tensors = schema.get("tensor_inputs", [])
    scalars = schema.get("scalar_inputs", [])
    defaults = {
        spec["name"]: _coerce_case_scalar(
            spec.get("default", 0), spec.get("dtype", "float")
        )
        for spec in scalars
    }
    scalar_dtypes = {spec["name"]: spec.get("dtype", "float") for spec in scalars}
    uniform = next(dist["fn"] for dist in distributions if dist["tag"] == "uniform")
    return _CasePlan(
        schema,
        tier,
        dtype,
        tensors,
        scalars,
        [spec["name"] for spec in tensors],
        defaults,
        scalar_dtypes,
        shapes,
        distributions,
        base_shape,
        {},
        uniform,
        max_case_tensor_bytes,
    )


def _scalars_for_shape(shape, scalar_inputs, defaults):
    import inspect
    import random

    scalars = dict(defaults)
    for spec in scalar_inputs:
        derive = spec.get("derive")
        length_derive = spec.get("length_derive")
        dtype_name = spec.get("dtype", "float")
        if callable(derive):
            try:
                parameters = len(inspect.signature(derive).parameters)
            except (TypeError, ValueError):
                parameters = 1
            value = (
                derive(list(shape), dict(scalars))
                if parameters >= 2
                else derive(list(shape))
            )
            scalars[spec["name"]] = _coerce_case_scalar(value, dtype_name)
        elif callable(length_derive) and dtype_name == "tuple_of_int":
            length = int(length_derive(list(shape)))
            if length < 0:
                raise ValueError(
                    f"length_derive for {spec['name']!r} returned {length}; must be non-negative"
                )
            low, high = spec.get("value_range", (0, 5))
            rng = random.Random(repr((spec["name"], tuple(shape), length)))
            scalars[spec["name"]] = tuple(
                rng.randint(int(low), int(high)) for _ in range(length)
            )
    return scalars


def _case_record(name, shape, inputs, meta):
    return {"idx": 0, "name": name, "shape": shape, "inputs": inputs, "meta": meta}


def _case_inputs(plan, shape, generator, seed, scalars, label):
    inputs = _build_inputs(
        plan.tensor_inputs,
        shape,
        generator,
        plan.dtype,
        seed_base=seed,
        scalars=scalars,
    )
    inputs.update(scalars)
    return inputs


def _shape_scalars(plan, shape_spec):
    scalars = _scalars_for_shape(shape_spec["shape"], plan.scalar_inputs, plan.defaults)
    for name, value in (shape_spec.get("scalars") or {}).items():
        if name in plan.defaults:
            scalars[name] = _coerce_case_scalar(
                value, plan.scalar_dtypes.get(name, "float")
            )
    return scalars


def _add_shape_cases(cases, plan, build_inputs):
    for shape_spec in plan.shapes:
        shape = shape_spec["shape"]
        scalars = _shape_scalars(plan, shape_spec)
        name = f"shape_{shape_spec['name']}"
        inputs = build_inputs(plan, shape, plan.uniform_gen, 1000, scalars, name)
        meta = {
            "band": "A_shape",
            "distribution": "uniform",
            "shape_class": shape_spec["name"],
            "seed_base": 1000,
        }
        cases.append(_case_record(name, shape, inputs, meta))


def _extra_tensor_generator(
    spec, dtype, scalars, invariant_generator, int_generator, bool_generator
):
    invariant = spec.get("invariant")
    if invariant:
        return invariant_generator(invariant, spec, scalars)
    if callable(spec.get("value_gen")):
        return spec["value_gen"]
    if dtype in (torch.int8, torch.int32, torch.int64):
        return int_generator(spec.get("int_range", (0, 1000)))
    if dtype == torch.bool:
        return bool_generator()
    return _normal_tensor_values


def _build_remaining_inputs(
    plan, start, seed_base, resolve_input, build_tensor, generators
):
    inputs = {}
    for index in range(start, len(plan.tensor_names)):
        spec = plan.tensor_inputs[index]
        shape, dtype = resolve_input(index)
        generator = _extra_tensor_generator(spec, dtype, plan.base_scalars, *generators)
        inputs[plan.tensor_names[index]] = build_tensor(
            generator, shape, dtype, seed_base + index
        )
    return inputs


def _input_shape_dtype(plan, index):
    spec = plan.tensor_inputs[index]
    return (
        _tensor_shape_for(spec, plan.base_shape, plan.base_scalars),
        _tensor_dtype_for(spec, plan.dtype),
    )


def _remaining_inputs(plan, start, seed_base):
    return _build_remaining_inputs(
        plan,
        start,
        seed_base,
        partial(_input_shape_dtype, plan),
        _mk_tensor,
        (_mk_invariant_gen, _mk_int_uniform_gen, _mk_bool_uniform_gen),
    )


def _cancellation_scalar(plan):
    if len(plan.tensor_names) < 2 or not plan.scalar_inputs:
        return None
    spec = plan.scalar_inputs[0]
    if spec.get("dtype", "float") in ("str", "string", "bool"):
        return None
    if spec.get("invariant") in ("positive", "non_negative"):
        return None
    if callable(spec.get("derive")):
        return None
    return spec


def _distribution_record(plan, tag, offset, inputs, note=None):
    meta = {"distribution": tag, "seed_offset": offset}
    if note is not None:
        meta["note"] = note
    return _case_record(f"dist_{tag}_seed{offset}", plan.base_shape, inputs, meta)


def _flipped_scalar_case(plan, offset, scalar_spec, inputs):
    scalar = plan.base_scalars[scalar_spec["name"]]
    inputs[scalar_spec["name"]] = -scalar
    note = (
        f"invariant-preserving: scalar {scalar_spec['name']} flipped {scalar}→{-scalar}"
    )
    return _distribution_record(plan, "cancellation", offset, inputs, note)


def _invariant_cancellation_case(plan, offset, scalar_spec):
    name = f"dist_cancellation_seed{offset}"
    inputs = _case_inputs(
        plan,
        plan.base_shape,
        plan.uniform_gen,
        3000 + offset * 11,
        plan.base_scalars,
        name,
    )
    return _flipped_scalar_case(plan, offset, scalar_spec, inputs)


def _normal_tensor_for_shape(shape, dtype, seed):
    return _normal_tensor_values(int(math.prod(shape)), dtype, seed).reshape(*shape)


def _cancellation_pair_case(plan, offset, scalar_spec):
    first_shape = _tensor_shape_for(
        plan.tensor_inputs[0], plan.base_shape, plan.base_scalars
    )
    second_shape = _tensor_shape_for(
        plan.tensor_inputs[1], plan.base_shape, plan.base_scalars
    )
    if first_shape != second_shape:
        return None
    second = _normal_tensor_for_shape(second_shape, plan.dtype, 3000 + offset * 11)
    noise = _normal_tensor_for_shape(first_shape, plan.dtype, 3001 + offset * 11)
    noise = noise * _dtype_eps(plan.dtype) * 10
    scalar = plan.base_scalars[scalar_spec["name"]]
    first = (scalar * second + noise).to(plan.dtype)
    inputs = {plan.tensor_names[0]: first, plan.tensor_names[1]: second}
    inputs.update(_remaining_inputs(plan, 2, 3100))
    inputs.update(plan.base_scalars)
    inputs[scalar_spec["name"]] = -scalar
    note = f"{plan.tensor_names[0]} ≈ {-scalar}*{plan.tensor_names[1]}"
    return _distribution_record(plan, "cancellation", offset, inputs, note)


def _cancellation_case(plan, offset, invariant_case, pair_case):
    scalar_spec = _cancellation_scalar(plan)
    if scalar_spec is None:
        return None
    first_invariant = plan.tensor_inputs[0].get("invariant")
    second_invariant = plan.tensor_inputs[1].get("invariant")
    if first_invariant or second_invariant:
        return invariant_case(plan, offset, scalar_spec)
    return pair_case(plan, offset, scalar_spec)


def _sprinkle_tensor(shape, dtype, kind, offset):
    base = _normal_tensor_for_shape(shape, dtype, 4000 + offset * 13)
    count = int(math.prod(shape))
    indices = torch.randperm(count, generator=torch.Generator().manual_seed(4500))[
        : max(1, count // 10)
    ]
    bad = base.clone().flatten()
    bad[indices] = float("nan") if kind == "sprinkle_nan" else float("inf")
    return bad.reshape(*shape)


def _sprinkle_case(plan, dist, offset):
    if plan.tensor_inputs[0].get("invariant"):
        return None
    shape = _tensor_shape_for(plan.tensor_inputs[0], plan.base_shape, plan.base_scalars)
    inputs = {
        plan.tensor_names[0]: _sprinkle_tensor(shape, plan.dtype, dist["kind"], offset)
    }
    inputs.update(_remaining_inputs(plan, 1, 4100))
    inputs.update(plan.base_scalars)
    note = f"10% NaN/Inf in {plan.tensor_names[0]}"
    return _distribution_record(plan, dist["tag"], offset, inputs, note)


def _distribution_case(plan, dist, offset):
    name = f"dist_{dist['tag']}_seed{offset}"

    kind = dist["kind"]
    if kind in ("const", "single", "randn"):
        inputs = _case_inputs(
            plan,
            plan.base_shape,
            dist["fn"],
            2000 + offset * 37,
            plan.base_scalars,
            name,
        )
        return _distribution_record(plan, dist["tag"], offset, inputs)
    if kind == "correlated_cancel":
        return _cancellation_case(
            plan, offset, _invariant_cancellation_case, _cancellation_pair_case
        )
    if kind in ("sprinkle_nan", "sprinkle_inf"):
        return _sprinkle_case(plan, dist, offset)
    return None


def _add_distribution_cases(cases, plan, distribution_case, seeds_per_distribution):
    for dist in plan.distributions:
        for offset in range(seeds_per_distribution):
            case = distribution_case(plan, dist, offset)
            if case is not None:
                cases.append(case)


def _valid_scalar_probe(spec, value):
    if value == spec.get("default"):
        return False
    invariant = spec.get("invariant")
    if isinstance(value, (int, float)):
        if invariant == "positive" and value <= 0:
            return False
        if invariant == "non_negative" and value < 0:
            return False
    return True


def _add_scalar_cases(cases, plan, build_inputs):
    for spec in plan.scalar_inputs:
        if callable(spec.get("derive")):
            continue
        for value in spec.get("probe_values", []):
            if not _valid_scalar_probe(spec, value):
                continue
            scalars = dict(plan.base_scalars)
            scalars[spec["name"]] = _coerce_case_scalar(
                value, spec.get("dtype", "float")
            )
            name = f"scalar_{spec['name']}_{value}"
            inputs = build_inputs(
                plan, plan.base_shape, plan.uniform_gen, 5000, scalars, name
            )
            meta = {
                "distribution": "scalar_probe",
                "scalar": spec["name"],
                "value": value,
            }
            cases.append(_case_record(name, plan.base_shape, inputs, meta))


def _expand_case_inputs(cases, plan, expand_lists, **list_options):
    for index, case in enumerate(cases):
        case["idx"] = index
    optional_names = [
        spec["name"] for spec in plan.tensor_inputs if spec.get("optional", False)
    ]
    if optional_names:
        cases = _expand_optional_tensor_presence(cases, optional_names)
    list_specs = [
        spec for spec in plan.tensor_inputs if spec.get("kind") == "list_of_tensors"
    ]
    if list_specs:
        cases = expand_lists(
            cases,
            list_specs,
            plan.tensor_inputs,
            plan.schema,
            coverage_tier=plan.tier,
            global_dtype=plan.dtype,
            **list_options,
        )
    return cases


def _special_cases(schema, coverage_tier, dtype, generator):
    if schema.get("ranks") is not None:
        return _cases_by_rank(schema, coverage_tier, dtype, generator)
    if schema.get("dtypes") is not None:
        return _cases_by_dtype(schema, coverage_tier, generator)
    tensor_inputs = schema.get("tensor_inputs", [])
    tensor_names = [spec["name"] for spec in tensor_inputs]
    if not tensor_names:
        scalar_inputs = schema.get("scalar_inputs", [])
        if not any(spec.get("probe_values") for spec in scalar_inputs):
            raise ValueError(
                "scalar-only schema must declare probe_values for at least one "
                "scalar_input (otherwise no variation to generate). "
                "Add probe_values: [list] to at least one entry in scalar_inputs, "
                "or add a tensor_input."
            )
        return _scalar_only_cases(schema, coverage_tier)
    return None


def _generate_from_plan(
    plan,
    build_inputs,
    distribution_case,
    expand_lists,
    seeds_per_distribution,
    **list_options,
):
    cases = []
    _add_shape_cases(cases, plan, build_inputs)
    base_scalars = _scalars_for_shape(
        plan.base_shape, plan.scalar_inputs, plan.defaults
    )
    plan = plan._replace(base_scalars=base_scalars)
    _add_distribution_cases(cases, plan, distribution_case, seeds_per_distribution)
    _add_scalar_cases(cases, plan, build_inputs)
    return _expand_case_inputs(cases, plan, expand_lists, **list_options)


def generate_cases(
    schema: dict[str, Any],
    coverage_tier: str = "sign_off",
    dtype: torch.dtype = torch.float32,
) -> list[dict]:
    """Main entry. Returns list of case dicts keyed (idx, name, shape, inputs, meta).

    Three orthogonal bands (see module docstring §AXES):
      Band A — SHAPE stressors × uniform distribution
      Band B — DISTRIBUTION stressors × base_shape (rank-matched) × n_seeds
      Band C — SCALAR probe variants at base_shape

    Multi-axis sweeps (added 2026-05-18, Gap #3 unblock for 5_Cumsum /
    8_Sort / 9_TopK / 25_NLLLoss class of ops that legitimately admit
    multiple ranks and/or multiple dtypes in their reference spec):

      schema["ranks"] = [1, 2, 3, 4]
          → Loop generate_cases per rank, merge cases. Each emitted
            case carries `meta.rank` so downstream filtering is easy.
            Mutually exclusive with `schema["rank"]` (V1 single-rank).

      schema["dtypes"] = [torch.float32, torch.float16, torch.bfloat16]
          → Loop generate_cases per dtype, merge. The single-dtype
            `dtype=` keyword arg remains the V1 path; if both are
            provided, `schema["dtypes"]` takes precedence and the
            kwarg becomes a fallback for the not-listed case.

    Per-scalar callable extensions:

      scalar_inputs[i]["derive"] may take EITHER
          (base_shape,)                 # V1 1-arg form, unchanged
          (base_shape, scalars)         # 2-arg form (added 2026-05-18)
              where `scalars` is the dict of already-resolved scalars
              from the same case. Scalars are resolved in declaration
              order, so a later derive can reference an earlier one.

      scalar_inputs[i]["probe_values"] may be EITHER
          [v1, v2, ...]                 # V1 static list, unchanged
          lambda rank: [...]            # rank-dependent (added 2026-05-18)
          lambda base_shape: [...]      # shape-dependent variant
    """
    if coverage_tier not in _TIER_SHAPE_EDGES:
        raise AssertionError(f"unknown tier: {coverage_tier}")

    special = _special_cases(schema, coverage_tier, dtype, generate_cases)
    if special is not None:
        return special
    shapes, base_shape = _case_shapes(
        schema,
        coverage_tier,
        dtype,
        _shape_plan,
        _op_class_shape_bands,
        _base_shape_for_rank,
    )
    plan = _case_plan(
        schema,
        coverage_tier,
        dtype,
        shapes,
        base_shape,
        _distribution_plan(coverage_tier),
    )
    return _generate_from_plan(
        plan,
        _case_inputs,
        _distribution_case,
        _expand_list_of_tensors_lengths,
        _TIER_SEEDS_PER_DIST[coverage_tier],
    )


def _list_input_seed(case_index: int, input_name: str, length: int) -> int:
    """Derive a stable seed from the case, input name, and list length."""
    name_seed = int.from_bytes(
        hashlib.sha256(input_name.encode("utf-8")).digest()[:4], "big"
    )
    return (case_index + 9001) * 31 + name_seed % 997 + int(length) * 7


def _expand_list_of_tensors_lengths(
    cases: list[dict],
    list_specs: list[dict],
    tensor_inputs: list[dict],
    schema: dict[str, Any],
    *,
    coverage_tier: str,
    global_dtype: torch.dtype,
) -> list[dict]:
    """V1.7 (2026-05-21): fork each case over the cartesian product of
    `list_length_plan` values across all `kind=list_of_tensors` inputs.

    For each fork (per-case x per-list-length-combo), re-materialize the
    list-of-tensors inputs at the new N (using the per-case base_shape from
    `case["shape"]` + scalars + the spec's `per_item_shape_derive`). Non-list
    inputs and scalars are preserved verbatim from the original case.

    Case count multiplier = Π_i len(spec_i.list_length_plan). For a single
    list with plan=[2,3,4] over 50 base cases → 150 cases.

    Mutates: new case `name` gets `_N<value>` suffix per list spec; `meta`
    records the per-list length value at `list_length_<name>` key.
    """
    import itertools

    if not list_specs:
        return cases

    # Cartesian product of all plans (handles multi-list ops if any exist;
    # 13_Cat has only one but future ops may have several).
    plans = [spec["list_length_plan"] for spec in list_specs]
    spec_names = [spec["name"] for spec in list_specs]
    combos = list(itertools.product(*plans))

    expanded: list[dict] = []
    next_idx = 0
    for c in cases:
        base_shape = c["shape"]
        # Scalars present in the case (everything in inputs that's not a Tensor
        # and not a list-of-Tensors and not None).
        scalars: dict[str, Any] = {
            k: v
            for k, v in c["inputs"].items()
            if v is not None and not isinstance(v, (torch.Tensor, list))
        }
        for combo in combos:
            # Inject per-fork list lengths into scalars dict so the per-item
            # shape derive callable + builder helper can read them.
            fork_scalars = dict(scalars)
            for name, n in zip(spec_names, combo):
                fork_scalars[f"__list_length__{name}"] = int(n)
            new_inputs = dict(c["inputs"])
            for spec, n in zip(list_specs, combo):
                # Re-materialize THIS list spec at the new length.
                # Seed deterministically from case idx + spec name + N so
                # the same (case, spec, N) triple always produces the same
                # tensors across runs.
                seed_base = _list_input_seed(c["idx"], spec["name"], n)
                # Default generator: standard randn — matches single-tensor path.

                def _randn(num, dt, seed):
                    g = torch.Generator().manual_seed(seed)
                    return torch.randn(num, generator=g, dtype=dt)

                new_inputs[spec["name"]] = _build_list_of_tensors_item(
                    spec,
                    base_shape,
                    _randn,
                    global_dtype,
                    seed_base,
                    fork_scalars,
                )
            new_meta = dict(c.get("meta", {}))
            for name, n in zip(spec_names, combo):
                new_meta[f"list_length_{name}"] = int(n)
            length_tags = "_".join(f"{name}N{n}" for name, n in zip(spec_names, combo))
            expanded.append(
                {
                    "idx": next_idx,
                    "name": c["name"] + "_" + length_tags,
                    "shape": c["shape"],
                    "inputs": new_inputs,
                    "meta": new_meta,
                }
            )
            next_idx += 1
    return expanded


def _expand_optional_tensor_presence(
    cases: list[dict], optional_names: list[str]
) -> list[dict]:
    """Fork each case into 2^k variants for k optional tensors.

    Each fork sets `inputs[name]` to either the original tensor (present=True)
    or `None` (present=False). The case `name` and `meta` get a `_<name>{T|F}`
    suffix per optional tensor so downstream filters can locate the absent-path
    cases.

    Args:
        cases: list of case dicts as produced by the main band loops
        optional_names: tensor names declared `optional=True` in SCHEMA

    Returns:
        new list of cases, length = len(cases) * (2 ** len(optional_names))
    """
    if not optional_names:
        return cases
    expanded: list[dict] = []
    next_idx = 0
    # All 2^k presence patterns (k=len(optional_names))
    n_patterns = 1 << len(optional_names)
    for c in cases:
        for pattern in range(n_patterns):
            new_inputs = dict(c["inputs"])
            new_meta = dict(c.get("meta", {}))
            presence_tags = []
            for j, name in enumerate(optional_names):
                present = bool(pattern & (1 << j))
                if not present:
                    new_inputs[name] = None
                presence_tags.append(f"{name}{'T' if present else 'F'}")
                new_meta[f"optional_{name}_present"] = present
            new_case = {
                "idx": next_idx,
                "name": c["name"] + "_" + "_".join(presence_tags),
                "shape": c["shape"],
                "inputs": new_inputs,
                "meta": new_meta,
            }
            expanded.append(new_case)
            next_idx += 1
    return expanded


# ---------------- data-identity hash ----------------


def dataset_data_sha256(cases: list[dict]) -> str:
    """Version-independent hash of case tensor data.

    torch.save file bytes differ across torch versions (observed 2.11 vs 2.3 on
    BabelStream Copy pilot 2026-04-20 — file SHA differed but tensor data was
    bit-exact identical). This helper hashes ONLY the tensor data, independent
    of torch.save serialization format.

    Covers: idx + name + shape + each input (key + dtype + contiguous tensor
    bytes for tensors, or dtype + float-bits for scalars). Output-side cases
    do not apply here because the hash identifies reference inputs.

    Used by input_gen.py to stamp manifest + inputs.pt with `data_sha256`.
    Reference providers verify the same value before accepting outputs.
    """
    h = hashlib.sha256()
    for case in sorted(cases, key=lambda c: c["idx"]):
        _update_hash_for_case(h, case)
    return h.hexdigest()


def _update_hash_for_case(h: "hashlib._Hash", case: dict) -> None:
    """Add one case's bytes to a running sha256 stream.

    Extracted from `dataset_data_sha256` (2026-05-20, edge-data design S2)
    so that `case_data_sha256(case)` can produce a per-case hash using the
    EXACT same byte protocol as the dataset hash. Per-case hash is the
    load-bearing audit field for the new `edge_manifest.json` schema; it
    matches against `dataset_data_sha256(cases) == sha256(concat(per-case))`
    is INTENTIONALLY NOT guaranteed because the dataset hash includes
    cross-case sequencing (sort + case-separator semantics). The per-case
    hash is a stable identity for one case's tensor content.
    """
    h.update(struct.pack("<q", int(case["idx"])))
    h.update(str(case.get("name", "")).encode("utf-8"))
    h.update(b"|")
    shape = case.get("shape", [])
    h.update(struct.pack(f"<{len(shape)}q", *[int(s) for s in shape]))
    h.update(b"|")
    inputs = case["inputs"]
    for key in sorted(inputs.keys()):
        v = inputs[key]
        h.update(key.encode("utf-8"))
        h.update(b"=")
        if isinstance(v, torch.Tensor):
            t = v.detach().contiguous().cpu()
            h.update(b"T")
            h.update(str(t.dtype).encode("utf-8"))
            h.update(b":")
            h.update(struct.pack(f"<{t.ndim}q", *[int(s) for s in t.shape]))
            h.update(b":")
            # numpy() doesn't support bf16/fp16 on all platforms; view as int16/int32 bytes
            # (same bit-pattern, numpy-compatible).
            if t.dtype == torch.bfloat16:
                h.update(t.view(torch.int16).numpy().tobytes())
            elif t.dtype == torch.float16:
                h.update(t.view(torch.int16).numpy().tobytes())
            else:
                h.update(t.numpy().tobytes())
        elif isinstance(v, list) and v and isinstance(v[0], torch.Tensor):
            # V1.7 (2026-05-21): kind=list_of_tensors hash protocol — emit
            # length sentinel + per-item tensor bytes (using the same tensor
            # protocol as the single-tensor path above so list-of-Tensors
            # cases hash consistently with single-tensor cases that happen
            # to contain the same data).
            h.update(b"L")
            h.update(struct.pack("<q", len(v)))
            h.update(b":")
            for tt in v:
                t = tt.detach().contiguous().cpu()
                h.update(b"T")
                h.update(str(t.dtype).encode("utf-8"))
                h.update(b":")
                h.update(struct.pack(f"<{t.ndim}q", *[int(s) for s in t.shape]))
                h.update(b":")
                if t.dtype == torch.bfloat16:
                    h.update(t.view(torch.int16).numpy().tobytes())
                elif t.dtype == torch.float16:
                    h.update(t.view(torch.int16).numpy().tobytes())
                else:
                    h.update(t.numpy().tobytes())
                h.update(b";")
        elif isinstance(v, (int, float, bool)):
            h.update(b"S")
            h.update(type(v).__name__.encode("utf-8"))
            h.update(b":")
            h.update(struct.pack("<d", float(v)))
        else:
            h.update(b"O")
            h.update(repr(v).encode("utf-8"))
        h.update(b"|")


def case_data_sha256(case: dict) -> str:
    """Per-case version of `dataset_data_sha256`.

    Added 2026-05-20 (edge-data design S2). The new `edge_manifest.json`
    archives one `input_sha256` per case so the S5 finalize gate can verify
    regenerated inputs against the archive without re-loading the .pt blob.

    Uses the same byte protocol as `dataset_data_sha256` (per-case section)
    so the hash is stable across torch versions and matches between archive
    creation and A3-side regen verification.
    """
    h = hashlib.sha256()
    _update_hash_for_case(h, case)
    return h.hexdigest()


# ---------------- smoke test helpers ----------------


def _summary(cases: list[dict]) -> dict:
    shapes = {}
    dists = {}
    for c in cases:
        shapes[str(c["shape"])] = shapes.get(str(c["shape"]), 0) + 1
        tag = c["meta"].get("distribution", "unknown")
        dists[tag] = dists.get(tag, 0) + 1
    return {
        "n_cases": len(cases),
        "shape_buckets": shapes,
        "distribution_buckets": dists,
    }


# Public hooks used by the bundled engine and its standalone runtime.
summarize_cases = _summary
update_hash_for_case = _update_hash_for_case
case_shapes = _case_shapes
normal_tensor_for_shape = _normal_tensor_for_shape
distribution_record = _distribution_record
flipped_scalar_case = _flipped_scalar_case
sprinkle_tensor = _sprinkle_tensor
case_plan = _case_plan
build_remaining_inputs = _build_remaining_inputs
cancellation_case = _cancellation_case
special_cases = _special_cases
generate_from_plan = _generate_from_plan
scalar_only_cases = _scalar_only_cases
list_input_seed = _list_input_seed


if __name__ == "__main__":
    # Self-test with Triad schema
    import json

    triad_schema = {
        "op_name": "babelstream_triad",
        "formula": "a[i] = b[i] + scalar * c[i]",
        "tensor_inputs": [
            {"name": "b", "role": "operand"},
            {"name": "c", "role": "operand"},
        ],
        "scalar_inputs": [
            {
                "name": "scalar",
                "dtype": "float",
                "default": 0.4,
                "probe_values": [0.4, -0.4, 0.0, -1.0],
            }
        ],
        "tensor_output": "a",
        "rank": 1,
    }
    for tier in ["pilot", "sign_off", "production"]:
        cases = generate_cases(triad_schema, coverage_tier=tier, dtype=torch.float32)
        print(f"tier={tier:10s} → {json.dumps(_summary(cases), indent=2)}")
