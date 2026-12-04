# TBufPool memory reuse

**Mechanism.** Reuse the same UB storage across stages whose scratch-tensor
lifetimes do not overlap. A `TBufPool` hierarchy or flat pool can share backing
bytes; fixed `TBuf` storage is a fallback when the exact target API does not
support the required pool behavior. Reuse can lower peak UB demand and make a
different tile or queue schedule legal. It does not by itself establish a
latency gain.

This is a self-contained search idea for the campaign. It defines lifetime
and capacity checks, legal strategy choices, and verification requirements;
it is not a ready-made kernel.

## Lifetime and capacity proof

For each scratch region, record its byte size and alignment, producer and
consumer pipes, queue owner, birth, final consumer, and completion point of
every asynchronous operation that references it. Use a half-open lifetime
`L(r) = [birth, release)` and an aligned UB byte span `span(r)`. Release
follows the final asynchronous consumer, including copy-out, rather than
just the last source-level use.

```text
L(a) intersects L(b)  => span(a) and span(b) are disjoint
0 <= peak live reserved UB <= pool capacity <= exact target UB budget
```

Reserve aligned sizes, queue slots, event/allocator overhead, and any bank
padding required by the exact target. Queue depth is a property of the proved
schedule; it is not copied from another chip. A region is still live while it
is owned by a producer, queued, held by a consumer, or referenced by an
outstanding event. `Reset()` invalidates the old pool generation's handles; it
does not synchronize pending operations. Free tensors and complete dependent
work before resetting a stage pool. Reset a root pool only after every child
and shared queue is finished. Simultaneously live tensors must never alias,
even if their dtypes differ.

For a two-stage example, stage A computes and stores its result, then stage B
uses the released scratch bytes. If each stage has three simultaneously live
aligned slots of `S` bytes, its peak live data is `3*S`, not `6*S`. A
hierarchical plan with a shared input queue may reserve `4*S`; a flat
stage-local pool may reserve `3*S`. Those numbers apply only to that graph.
They must be recalculated for the candidate's actual buffers, in-flight
tiles, events, and pool overhead. Treat a new double-buffering proposal as
a separate TPipe-plus-TBuf ping/pong action with distinct slots and explicit
synchronization. Pool reset cannot stand in for the slot-completion proof,
and the pool-reuse example does not establish safe manual reuse across
outstanding ping/pong events.

## Strategy choices

- `TbufPoolHierarchy`: a root pool owns shared queues and lends space to
  stage sub-pools. Reset a stage sub-pool only after all its tensors and
  asynchronous users finish. Reset the root only at the terminal point.
- `TbufPoolFlat`: one pool holds the maximum simultaneously live buffers of
  a stage. Reset it between fully completed stages. Check handle limits and
  generation behavior on the exact target.
- `StaticTbuf`: reserve distinct fixed buffers for simultaneous lifetimes;
  reuse storage across stages only after a proved completion fence. There is
  no pool `Reset()` to make reuse safe automatically.

The strategy is selected from exact architecture, lane, allocator API,
handle/event limits, UB budget, alignment, and stage schedule. An invalid
or unsupported choice fails before GM access; it must not silently fall
through to another strategy.

## Preconditions for a campaign action

Draw the parent kernel's stage and queue graph. Identify at least two
non-overlapping scratch groups and a specific UB pressure or schedule limit
that reuse could relieve. Check whether the parent already reuses those bytes.
Calculate peak live bytes for both the parent and proposed schedule, then
verify alignment, handle/event limits, exact lane/API support, and all
cross-pipe completion points on the installed SoC/CANN version. UB is local to
its lane/core; an AIC-to-AIV handoff requires an explicit GM/workspace path.

Prior functional examples used a hierarchy on Ascend310P and Ascend910B1,
a single-generation hierarchy or flat/fixed alternative on Ascend910A, and
a flat pool on Ascend950PR arch35. Ascend910A's hierarchy hit an event limit
under repeated generations, while the arch35 example could not use the
three-tier nesting. These facts do not select a strategy for another target.
A campaign action must select and justify one concrete strategy. A zero-work
path should touch no GM or UB bytes; invalid size, alignment, capacity,
lane, or strategy must fail before GM access.

Before retrying a buffer-reuse change, compare its parent, schedule,
prerequisites, and measurements with prior attempts. Record the parent source
hash, stage graph, capacity arithmetic, strategy, affected case IDs, and
falsification condition.
