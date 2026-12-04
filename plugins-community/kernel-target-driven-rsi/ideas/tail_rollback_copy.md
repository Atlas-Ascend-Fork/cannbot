# Rolled-back tail copy

**Mechanism.** For an idempotent UB-to-GM copy with a ragged final block,
copy the aligned prefix and then copy one full block ending at the logical
end. The second store overwrites part of the first with the *same source
bytes*. This is a candidate for replacing a separate tail path when the
exact target's copy and ordering APIs permit it. The extra traffic and
synchronization can also make it slower.

This is a self-contained search idea. It describes the byte contract,
selection rules, resource costs, and verification gates. It is not a ready-made
kernel or a claim of improvement for a particular operator.

## Geometry and legal cases

Normalize lengths to bytes before computing addresses:
`N = elements * sizeof(T)` with checked multiplication. Let `B` be the exact target's data
block size and `tail = N % B`. The Ascend targets for which this idea was
examined use `B = 32` bytes; still confirm that value for the campaign's
installed target and API. For `N >= B` and `tail != 0`:

```text
main_bytes       = N - tail
tail_start_bytes = N - B
overlap_bytes    = B - tail
main store       = dst[0:main_bytes]
tail store       = dst[tail_start_bytes:N]
tail source      = src[tail_start_bytes:N]
```

The tail store covers exactly `B` bytes. Its overlap is safe only when both
stores write the same value to each shared byte. Atomic accumulation and other
non-idempotent writes are ineligible. The destination's bytes outside `[0,N)`
must remain unchanged; source reads and destination writes must stay within
their declared accessible regions.

For example, with `N = 100` and `B = 32`, the main store writes `[0,96)`,
the tail writes `[68,100)`, and `[68,96)` is written twice with identical
values. Checked address arithmetic must prove that the final block neither
underflows the base nor extends past the destination allocation.

## Selection and resource model

| Length class | Condition | Required behavior |
| --- | --- | --- |
| Zero | `N == 0` | Return without DMA, event, UB/GM access, or derived address. |
| Short | `0 < N < B` | Use a proved masked store or safe read-modify-write path; never form `N - B`, access unallocated headroom, or change bytes outside `[0,N)`. |
| Aligned | `N > 0` and `tail == 0` | Issue only the aligned main copy. |
| Rollback | `N >= B` and `tail != 0` | Issue aligned main, complete it, then issue one final full-block copy and complete it before UB reuse. |

The rollback path needs a main and a tail store and transfers
`main_bytes + B = N + overlap_bytes` physical store bytes, compared with `N` logical bytes. It
needs an MTE3 completion boundary between the overlapping stores and one
after the tail before UB release. A producer on MTE2 also needs the
target-correct MTE2-to-MTE3 handoff. These are structural costs, not a
calibrated latency estimate. A short-copy path can require rounded reads or
destination preservation; prove its readable headroom and unchanged canary
bytes separately.

## Preconditions for a campaign action

Inspect the exact parent source and operator contract first. Identify the
actual output-copy path, tail frequencies by scored case, dtype, element size,
alignment, allocation bounds, and whether any output write is atomic. Check
the installed target SoC/CANN copy overloads and direction-specific support.
Treat native padded-store capability as an exact `(target, direction, dtype)`
fact, not something inferred from the name `DataCopyPad` or a chip-name
substring. Ascend910B1 functional support does not establish the same
behavior on another target variant. Unknown capability fails
closed: keep the existing safe copy until a compile probe and functional
check establish the exact path.

Prove the producer-to-MTE3 handoff, main-store completion before the overlapping
tail submission, and tail completion before UB release or reuse. Account for
the extra full-block read/store, MTE3 submission, and synchronization. A
candidate must preserve every dtype and special-value path and cannot assume
that a sampled simulator trace describes the full-shape tail frequency.

Instantiate an action with a concrete parent source hash, exact copy path,
affected case IDs, byte geometry, capability evidence, planned synchronization,
and a falsification condition. Compare with prior tail or aligned-copy attempts
on that parent before spending a candidate slot.
