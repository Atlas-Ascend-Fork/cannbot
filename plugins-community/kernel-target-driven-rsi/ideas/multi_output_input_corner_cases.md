# Corner-case branches for operators with multiple outputs/inputs

**Mechanism.** Give a multi-output/input operator explicit branches for parameter
combinations that change its legal work, such as `BIAS == 0` and
`alpha == 0`. Specialization can avoid arithmetic, transfers, or temporary
storage, but a branch is valid only if it produces **every** required output
with the contract's shape, dtype, value, and memory behavior. A zero-looking
parameter is a candidate predicate, not proof that an output is constant.

This is an operator-specific search idea. The exact predicates, branch
bodies, and numerical rules come from the pinned mathematical contract and
reference implementation. Do not select a branch by benchmark case ID or
assume that another operator's zero-parameter semantics transfer here.

## Build the complete output contract first

For each output, record its name and ABI position, shape, dtype, layout,
valid element interval, source inputs, parameter dependencies, rounding and
comparison rule, and whether it may alias an input or another output. Include
auxiliary outputs such as indices, masks, statistics, saved intermediates,
or status flags. Record which outputs must be written even when their
logical size is zero or their value appears constant. Establish the exact
general-path evaluation order and any explicit rules for ignoring a
zero-scaled input.

Consider the illustrative contract:

```text
tmp = f(x)
out0 = BIAS + alpha * tmp
out1 = tmp
```

If `BIAS == 0` and `alpha == 0`, `out1` still needs `f(x)`. Whether `out0`
can be filled with zero depends on the contract: under ordinary floating
point evaluation, `0 * NaN` and `0 * Inf` need not behave like a constant
zero, and signed zero or rounding may matter. Some APIs explicitly say that
a zero-scaled operand is ignored, including its `NaN` and `Inf` values;
others do not. Determine the actual rule before removing reads or arithmetic.
The example is not a prescription for any particular kernel.

## Enumerate parameter predicates

If `BIAS` and `alpha` are uniform scalar parameters, start with four
mutually exclusive branches. Write the value of **each** output and the
operations needed to produce it under every branch:

1. `BIAS == 0 && alpha == 0`.
2. `BIAS == 0 && alpha != 0`.
3. `BIAS != 0 && alpha == 0`.
4. General path: `BIAS != 0 && alpha != 0`.

Add separate predicates for other contract-relevant corner cases: absent
optional bias, empty dimensions, one-element reductions, ties, ragged tails,
dtype-specific saturation, and documented special parameter values. Cover
all combinations that can change legal output behavior. Several predicates
may share one implementation if their per-output semantics and dependencies
are proved identical; the branch map must still show where each combination
goes. Keep a correct general fallback for unrecognized values.

Do not apply a kernel-wide `BIAS == 0` branch to an arbitrary bias tensor
without proving that **all** relevant elements are zero. Such a proof may
need a reduction whose cost defeats specialization. If the predicate varies
per element, use a contract-correct masked or elementwise path and measure
its branch/divergence cost. Decide at host tiling or kernel entry only from
legal public parameters and metadata; never inspect sealed expected outputs
or choose a path using case identity.

## Numerical and memory equivalence

For every branch, check `+0` versus `-0`, `NaN` and `Inf` propagation,
subnormals, overflow/underflow, accumulation dtype, casting, fused versus
unfused arithmetic, and evaluation order. `BIAS == 0` may not justify
omitting an addition if that changes a signed zero or a special value.
`alpha == 0` may not justify skipping a producer if another output consumes
it. An exact-zero test itself must follow the parameter type and contract:
integer zero, floating `+0` and `-0`, and an optional missing value may be
distinct cases. Follow the evaluator's stated tolerance where applicable;
do not invent a universal bitwise or approximate rule.

Each branch must initialize all nonempty output elements exactly once or
through a proved idempotent overlap, preserve output order and indices, and
stay within its output allocation. Check output aliasing before reusing a
buffer or writing one output early: a permitted alias can change what a
later branch reads. A zero-work branch still follows the ABI and must not
leave an observable output partially initialized. Preserve launch, tiling,
workspace, and synchronization obligations that remain after specialization.

## Performance decision

Hoist uniform predicate checks out of the per-tile loop when legal. Estimate
the cost of each branch, including dispatch, extra code size, lost
vectorization, output writes, and any remaining shared computation. Compare
with generated code: the compiler may already eliminate the nominal work.
For multiple outputs, removing one output's arithmetic may save little if
another output still requires the same producer and transfers. Rank branch
work by the official case-class score opportunity, not by the number of
source instructions removed.

Pin the parent source hash, exact SoC/CANN version, branch predicates, full
per-output branch map, affected files/cases, semantic proof, and
falsification condition. Compare with previous identity-value attempts on
the same parent so a renamed predicate does not consume another candidate
slot. A prior branch can be retried only after a changed parent, contract
fact, implementation, or measurement justifies it.
