# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software; you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""Op-agnostic test case generator for Phase O2.5 Reference Provider.

Given an op schema + coverage tier, emit a list of cases that stress **four
orthogonal axes** (NOT a full cross-product — see §Axes below).

CONTRACT:
    cases = generate_cases(schema, coverage_tier="sign_off", dtype=torch.float32)
    The returned cases have ``idx``, ``name``, ``shape``, and ``inputs`` fields.

AXES (three independent bands, not cross-produced):
    Band A — SHAPE stressors: N distinct shapes × single uniform distribution × 1 seed
             (targets the shape-tail / alignment / partition / tile / prime / 2D axis)
    Band B — DISTRIBUTION stressors: N distinct distributions × fixed base_shape
             (per rank) × K seeds (1/2/3 per tier)
             (targets precision-axis diversity at a representative shape)
    Band C — SCALAR probe variants: per scalar input's probe_values list × base_shape
             (targets degenerate scalar paths)

Rationale: full cross-product (shapes × distributions × seeds) would produce
~600+ cases at sign_off tier. Two independent 1-D sweeps cover the "most likely
to catch a bug" space at ~40 cases. For ops where cross-product coverage matters
(e.g. shape-dependent denormal triggers), add explicit cases to the per-op
`input_gen.py` beyond what this engine emits.

SCHEMA FORMAT:
    schema = {
        "op_name":       str,                  # e.g. "babelstream_triad"
        "formula":       str,                  # pseudo-code, e.g. "a[i] = b[i] + scalar*c[i]"
        "tensor_inputs": [                     # one entry per input tensor
            {"name": "b", "role": "operand"},  # role tags are informational
            {"name": "c", "role": "operand"},
        ],
        "scalar_inputs": [                     # optional scalar params
            {"name": "scalar", "dtype": "float", "default": 0.4,
             "probe_values": [0.4, -0.4, 0.0, -1.0]},
        ],
        "tensor_output": "a",                  # name (for verify.py output-key match)
        "rank": 1,                             # 1 for 1D, 2 for [H,W], etc.
        "max_case_tensor_bytes": 100 * 1024 * 1024,  # optional pre-allocation safety cap

        OPTIONAL extensions support fused ops with interdependent shapes:
        ``base_shape_filter`` is a callable accepting ``base_shape`` that skips
        invalid bases. Per-tensor overrides may define ``dtype``,
        ``shape_derive``, ``value_gen``, or ``invariant``. A shape derivation may
        accept either ``base_shape`` or ``(base_shape, scalars)``. Supported
        invariants are ``permutation``, ``positive``, ``non_negative``, and
        ``index_range:<N>``. Tensors without ``shape_derive`` use ``base_shape``.

        The ``optional`` boolean lets an input be ``None``. The generator creates
        materialized and absent variants, so each optional tensor doubles the
        relevant cases. This covers reference paths such as
        ``Model.forward(weight=None)``.

        A tensor with ``kind="list_of_tensors"`` is a variable-length list. Its
        ``list_length_plan`` controls the generated lengths, while an optional
        ``per_item_shape_derive`` accepts ``(base_shape, item_index, list_length)``
        or ``(base_shape, item_index, list_length, scalars)``. The resulting input
        is a list of ``torch.Tensor`` objects for models such as ``torch.cat``.

        Scalar input extensions include ``derive``, a callable accepting either
        ``base_shape`` or ``(base_shape, scalars)``, and ``invariant``. Scalar
        invariants include ``positive``, ``non_negative``, and
        ``le:<other_scalar_name>``.
    }

COVERAGE TIERS (mutually inclusive — sign_off adds to pilot, production adds to sign_off):
    pilot      ≈  15 cases: minimum to prove pipeline; ~1 per precision axis; single seed
    sign_off   ≈  50 cases: ADD shape-edge coverage (tail, degenerate, core-boundary, prime,
                            2D equivalence), 2 seeds per distribution
    production ≈ 150 cases: ADD NaN/Inf propagation, 3 seeds, 3 tile-boundary variants per
                            distribution, exhaustive shape cross-product

NOT YET IN SCOPE (needs separate engine):
    - reduction ops (Dot — per-element pattern same, but per-case shape semantics differ;
      reduce order tests need different template)
    - indexed/scatter ops (shape conjoint with index tensor; needs its own schema)
    - multi-dtype (fp16/bf16 — precision semantics per-dtype; future expansion)

USAGE IN PER-OP SCRIPT:
    from case_gen import generate_cases
    SCHEMA = {...}  # fill per op
    cases = generate_cases(SCHEMA, coverage_tier="sign_off", dtype=torch.float32)
    torch.save({"dtype": "float32", "op": SCHEMA["op_name"],
                "schema": SCHEMA, "cases": cases},
               "edge_inputs.pt")
"""

from __future__ import annotations

from functools import partial
from typing import Any

import torch

from case_shared import load_shared_cases

from case_schema import (  # re-export (2026-07-05)
    _dtype_eps,
    _dtype_smallest_normal as _dtype_smallest_normal,
    _shape_plan,
    _attention_shape_bands as _attention_shape_bands,
    _matmul_shape_bands as _matmul_shape_bands,
    _op_class_shape_bands,
    _distribution_plan,
    _tensor_shape_for as _tensor_shape_for,
    make_layout_dispatch as make_layout_dispatch,
    _tensor_dtype_for as _tensor_dtype_for,
    _base_shape_for_rank,
    _A5 as _A5,
    _OP_CLASS_SHAPE_BANDS as _OP_CLASS_SHAPE_BANDS,
    _TIER_2D_EQUIV as _TIER_2D_EQUIV,
    _TIER_NAN_INF as _TIER_NAN_INF,
    _TIER_SHAPE_EDGES,
)
from case_synth import (  # re-export (2026-07-05)
    _DEFAULT_MAX_CASE_TENSOR_BYTES as _DEFAULT_MAX_CASE_TENSOR_BYTES,
    _guard_case_tensor_budget,
    _resolve_case_tensor_plan,
    _mk_tensor,
    _build_inputs,
    _build_list_of_tensors_item as _build_list_of_tensors_item,
    _mk_invariant_gen,
    _scalar_only_cases as _scalar_only_cases,
    _mk_int_uniform_gen,
    _mk_bool_uniform_gen,
    _expand_optional_tensor_presence as _expand_optional_tensor_presence,
    _expand_list_of_tensors_lengths,
)

# Coverage knobs
_TIER_SEEDS_PER_DIST = {
    "pilot": 1,
    "sign_off": 2,
    "production": 3,
}


# Hardware constants used to generate alignment-stress shapes. Current target is A5
# (Ascend950PR): 56 AIV cores, 32B alignment (= 8 fp32 / 16 fp16). UB tile size
# varies per kernel design but 4096 fp32 is a common choice (produces 16 KB × queues).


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


# Registry: op_class (lowercased) -> band-emitter(coverage_tier, dtype, rank) -> [{name, shape}].
# Generalizes — register conv, moe-routing, etc. the same way (attention + matmul below).


_shared_cases = load_shared_cases()
_summary = _shared_cases.summarize_cases
case_data_sha256 = _shared_cases.case_data_sha256
_update_hash_for_case = _shared_cases.update_hash_for_case
dataset_data_sha256 = _shared_cases.dataset_data_sha256
_case_shapes = _shared_cases.case_shapes
_normal_tensor_for_shape = _shared_cases.normal_tensor_for_shape
_distribution_record = _shared_cases.distribution_record
_flipped_scalar_case = _shared_cases.flipped_scalar_case
_sprinkle_tensor = _shared_cases.sprinkle_tensor


def _case_plan(schema, tier, dtype, max_case_tensor_bytes):
    shapes, base_shape = _case_shapes(
        schema, tier, dtype, _shape_plan, _op_class_shape_bands, _base_shape_for_rank
    )
    return _shared_cases.case_plan(
        schema,
        tier,
        dtype,
        shapes,
        base_shape,
        _distribution_plan(tier),
        max_case_tensor_bytes,
    )


def _case_inputs(plan, shape, generator, seed, scalars, label, resolved_plan=None):
    inputs = _build_inputs(
        plan.tensor_inputs,
        shape,
        generator,
        plan.dtype,
        seed_base=seed,
        scalars=scalars,
        max_case_tensor_bytes=plan.max_case_tensor_bytes,
        case_label=label,
        resolved_plan=resolved_plan,
    )
    inputs.update(scalars)
    return inputs


def _resolved_shape_dtype(resolved_plan, index):
    return list(resolved_plan[index].shapes[0]), resolved_plan[index].dtype


def _remaining_inputs(plan, start, seed_base, resolved_plan):
    return _shared_cases.build_remaining_inputs(
        plan,
        start,
        seed_base,
        partial(_resolved_shape_dtype, resolved_plan),
        _mk_tensor,
        (_mk_invariant_gen, _mk_int_uniform_gen, _mk_bool_uniform_gen),
    )


def _invariant_cancellation_case(plan, offset, scalar_spec, resolved_plan):
    name = f"dist_cancellation_seed{offset}"
    inputs = _case_inputs(
        plan,
        plan.base_shape,
        plan.uniform_gen,
        3000 + offset * 11,
        plan.base_scalars,
        name,
        resolved_plan,
    )
    return _flipped_scalar_case(plan, offset, scalar_spec, inputs)


def _cancellation_pair_case(plan, offset, scalar_spec, resolved_plan):
    first_shape = list(resolved_plan[0].shapes[0])
    second_shape = list(resolved_plan[1].shapes[0])
    first_dtype = resolved_plan[0].dtype
    second_dtype = resolved_plan[1].dtype
    if (
        first_shape != second_shape
        or first_dtype != second_dtype
        or not first_dtype.is_floating_point
    ):
        return None
    second = _normal_tensor_for_shape(second_shape, second_dtype, 3000 + offset * 11)
    noise = _normal_tensor_for_shape(first_shape, first_dtype, 3001 + offset * 11)
    noise = noise * _dtype_eps(first_dtype) * 10
    scalar = plan.base_scalars[scalar_spec["name"]]
    first = (scalar * second + noise).to(first_dtype)
    inputs = {plan.tensor_names[0]: first, plan.tensor_names[1]: second}
    inputs.update(_remaining_inputs(plan, 2, 3100, resolved_plan))
    inputs.update(plan.base_scalars)
    inputs[scalar_spec["name"]] = -scalar
    note = f"{plan.tensor_names[0]} ≈ {-scalar}*{plan.tensor_names[1]}"
    return _distribution_record(plan, "cancellation", offset, inputs, note)


def _cancellation_case(plan, offset, resolved_plan):
    return _shared_cases.cancellation_case(
        plan,
        offset,
        partial(_invariant_cancellation_case, resolved_plan=resolved_plan),
        partial(_cancellation_pair_case, resolved_plan=resolved_plan),
    )


def _sprinkle_case(plan, dist, offset, resolved_plan):
    if plan.tensor_inputs[0].get("invariant"):
        return None
    shape = list(resolved_plan[0].shapes[0])
    dtype = resolved_plan[0].dtype
    if not dtype.is_floating_point:
        return None
    inputs = {
        plan.tensor_names[0]: _sprinkle_tensor(shape, dtype, dist["kind"], offset)
    }
    inputs.update(_remaining_inputs(plan, 1, 4100, resolved_plan))
    inputs.update(plan.base_scalars)
    note = f"10% NaN/Inf in {plan.tensor_names[0]}"
    return _distribution_record(plan, dist["tag"], offset, inputs, note)


def _distribution_case(plan, dist, offset):
    name = f"dist_{dist['tag']}_seed{offset}"
    resolved_plan = _resolve_case_tensor_plan(
        plan.tensor_inputs, plan.base_shape, plan.dtype, plan.base_scalars
    )
    _guard_case_tensor_budget(
        plan.tensor_inputs,
        plan.base_shape,
        plan.dtype,
        plan.base_scalars,
        max_case_tensor_bytes=plan.max_case_tensor_bytes,
        case_label=name,
        resolved_plan=resolved_plan,
    )
    kind = dist["kind"]
    if kind in ("const", "single", "randn"):
        inputs = _case_inputs(
            plan,
            plan.base_shape,
            dist["fn"],
            2000 + offset * 37,
            plan.base_scalars,
            name,
            resolved_plan,
        )
        return _distribution_record(plan, dist["tag"], offset, inputs)
    if kind == "correlated_cancel":
        return _cancellation_case(plan, offset, resolved_plan)
    if kind in ("sprinkle_nan", "sprinkle_inf"):
        return _sprinkle_case(plan, dist, offset, resolved_plan)
    return None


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
        raise ValueError(f"unknown tier: {coverage_tier}")
    configured_limit = schema.get("max_case_tensor_bytes")
    max_case_tensor_bytes = (
        int(configured_limit) if configured_limit is not None else None
    )
    if max_case_tensor_bytes is not None and max_case_tensor_bytes <= 0:
        raise ValueError("schema['max_case_tensor_bytes'] must be a positive integer")
    special = _shared_cases.special_cases(schema, coverage_tier, dtype, generate_cases)
    if special is not None:
        return special
    plan = _case_plan(schema, coverage_tier, dtype, max_case_tensor_bytes)
    return _shared_cases.generate_from_plan(
        plan,
        _case_inputs,
        _distribution_case,
        _expand_list_of_tensors_lengths,
        _TIER_SEEDS_PER_DIST[coverage_tier],
        max_case_tensor_bytes=max_case_tensor_bytes,
    )


# ---------------- data-identity hash ----------------


# ---------------- smoke test helpers ----------------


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
