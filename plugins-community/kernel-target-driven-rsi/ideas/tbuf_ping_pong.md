# Ping-pong pipeline with TBuf

**Mechanism.** Double buffering overlaps work on adjacent tiles by alternating
between two independent local-memory slots: ping for even tiles and pong for
odd tiles. One implementation uses separate `TBuf` objects for those slots
and schedules their dependencies explicitly. A documented `TQue<..., 2>`
pipeline is also eligible as a separate action when its queue handoffs, UB
footprint, and exact-target API behavior are verified. The goal is to issue a later tile's transfer while an earlier
tile computes or stores, without overwriting data that is still in use.

`TBuf` is a storage object, not a double-buffer switch. One `TPipe::InitBuffer`
call for a `TBuf` provides one memory block. `Get<T>()` can obtain a tensor
view of that block, but repeated `Get` calls start at the same address and do
not create a second slot. Ping and pong therefore require two distinct
`TBuf`s for each value whose lifetimes overlap. Retain `TPipe` to initialize
the buffers and manage supported event IDs. This TPipe-plus-TBuf design is
separate from Ascend C's static-tensor programming mode.

## Admission and slot inventory

Start with the exact parent source, SoC/CANN version, official case timings,
and the tile dependency graph. Confirm at least two tiles exist in the case
class of interest and that input transfer, vector/cube work, and output
transfer have independent work to overlap. For each live value, record its
`TPosition`, dtype, bytes per tile, alignment, producer pipe, consumer pipes,
last asynchronous use, and whether a second slot is necessary. Count input,
output, conversion, and scratch tensors separately. The current kernel may
already pipeline some stages; do not count the same overlap twice.

Allocate a ping and a pong `TBuf` wherever the schedule keeps two versions of
a value live simultaneously. Obtain one bounded `LocalTensor` view per slot.
The slot for tile `i` is `i & 1`; tile `i + 2` reuses that slot only after the
last consumer of tile `i` completes. A buffer whose lifetime is proven to
end before the next tile begins may remain single-slot; state that exception
in the buffer map. A second input/output slot is not useful if the schedule
still waits for every stage of tile `i` before issuing tile `i + 1`.

The following sketch allocates storage only; the dependency schedule below
must still be implemented around every use:

```cpp
AscendC::TPipe pipe;
AscendC::TBuf<AscendC::TPosition::VECIN> inPing, inPong;
AscendC::TBuf<AscendC::TPosition::VECOUT> outPing, outPong;
pipe.InitBuffer(inPing, inBytes);
pipe.InitBuffer(inPong, inBytes);
pipe.InitBuffer(outPing, outBytes);
pipe.InitBuffer(outPong, outBytes);

// For tile i, select the matching slot and a checked element length.
auto in = (i & 1) ? inPong.Get<T>(tileElements)
                  : inPing.Get<T>(tileElements);
auto out = (i & 1) ? outPong.Get<T>(tileElements)
                   : outPing.Get<T>(tileElements);
```

The required capacity is the sum of all *simultaneously reserved* aligned
slot sizes, plus event and allocator overhead and any target-specific
padding. A full two-slot plan for input, work, and output often approaches
twice their single-slot footprint, but no universal multiplier applies when
some values remain single-slot or can legally share storage. Prove that the
plan fits the exact target's UB and per-position limits and that each
`Get<T>(elements)` view stays within its initialized byte length.

## Dependency and event schedule

Removing `TQue` also removes its automatic handoffs. Write every required
edge in a schedule table for ping **and** pong, including pipeline pair,
tile index, buffer, read/write hazard, event ID, and signal/wait placement.
At minimum, a vector GM-to-UB, compute, UB-to-GM path usually needs:

```text
MTE2(i) complete -> V(i) reads input[i & 1]
V(i) output complete -> MTE3(i) reads output[i & 1]
V(i) finished reading input -> MTE2(i+2) may refill input[i & 1]
MTE3(i) finished reading output -> V(i+2) may overwrite output[i & 1]
final MTE3 complete -> slot/pipe teardown or kernel exit
```

If a slot is used in place or by another pipeline, add its actual read-after-
write, write-after-read, and write-after-write edges. Same-pipeline overlap
may require a `PipeBarrier` before reuse; cross-pipeline dependencies require
an exact-target supported `TQueSync<src,dst>` signal/wait pair or another
proven primitive. Allocate, pair, and release event IDs through the supported
`TPipe` API. Keep ping and pong event generations distinct while either is
outstanding. Do not wait on an event that the prologue has not signaled, or
reuse an ID whose previous wait has not consumed it. Neither source-code
order nor compiler auto-sync is a substitute for this proof.

Use a prologue to start the first legal transfer, a steady state that issues
ready transfers and compute/store operations for different tiles without
unnecessary global waits, and an epilogue that drains all outstanding work.
This is a scheduling description, not copy-paste code: exact event placement
depends on the kernel's instructions, address aliasing, and target lane.
Preserve the exact last-tile length and masking; an odd tile count leaves
the final tile in ping, an even count in pong. Zero work must issue no DMA
or event, and a single tile must execute without waiting for a nonexistent
second tile. Cross-core or AIC/AIV handoffs require an explicit supported
communication path; local `TBuf` storage is not shared across lanes.

## Performance hypothesis

The possible gain comes from shortening idle intervals between MTE2, compute,
and MTE3, and from replacing broad queue-imposed waits with the minimum
dependency edges needed for correctness. Manual events can let the next
independent copy start earlier while the current tile computes. They can
also add scalar instructions, event pressure, UB usage, and serialization.
The candidate must demonstrate actual overlap in generated code or a device
profile; two buffers alone do not prove it. A simulator trace is diagnostic,
while the official full-case device score and paired repeats decide whether
the design is retained.

## Campaign action and falsification

Pin the parent source hash and exact hardware/software identity. Record the
old stage schedule, new ping/pong buffer map, all event edges, peak UB,
targeted case IDs, expected bottleneck reduction, and a falsification
condition. Keep the numerical computation, ABI, dtype promotion, special
values, and logical output intervals unchanged. Historical queue-based
double buffering or buffer-reuse regressions do not establish the outcome of
this distinct TBuf schedule, but a repeated attempt needs a specific changed
mechanism or measurement.

Exercise zero, one, two, three, and many tiles, both parities, short and
aligned final tiles, all supported dtypes, and adversarial event reuse.
Check guarded bytes, output against the operator oracle, hangs, and the
complete official case set. Inspect exact-parent and candidate profiles for
earlier transfer issue, reduced waits, and total device time. Reject a
correctness failure, deadlock, resource overflow, or unconfirmed full-suite
score gain; classify build and synchronization failures separately from a
measured performance regression.

## Documentation basis

This standalone card uses Huawei Ascend C CANN 9.1.X documentation for
`TBuf` and `TBuf::Get`, `TPipe::InitBuffer`, intra-core synchronization,
automatic synchronization, and the ping-pong schedule described under
static-tensor programming. That static-tensor example demonstrates the
dependency pattern; it does not authorize mixing its direct-address APIs or
event-ID rules into a TPipe-plus-TBuf kernel. No documented speedup is
assumed to transfer to another operator or target.
