# Replace all TQue with TBuf and schedule synchronization explicitly

**Mechanism.** In one selected kernel candidate, replace every `TQue` used
for input and output tiles with fixed `TBuf` storage. Remove the queue
operations (`AllocTensor`, `EnQue`, `DeQue`, `FreeTensor`) and write down every
data dependency that those operations previously enforced. Implement the
required synchronization explicitly. This may remove queue bookkeeping and
unnecessary waiting, or it may lose useful overlap and perform worse. It is
one complete architecture experiment, not a universal rule for Ascend C.

The official API distinguishes the two objects: `TQue` manages
task communication, synchronization, and potentially several buffer slots;
`TBuf` provides one memory block per initialization, returns a tensor through
`Get`, has no enqueue/dequeue operations, and does not require `FreeTensor`.
Therefore a text substitution alone is incorrect. The candidate must replace
the queue's **scheduling contract** as well as its memory allocation.

## Scope and admission

The proposed change applies to **all `TQue` objects in the candidate kernel**
so that the experiment measures a coherent queue-free schedule. Inventory
every queue, its `TPosition`, depth, bytes per slot, producer, consumer,
number of in-flight tiles, and use by helper or high-level APIs. Include
`TQueBind` handoffs if the path depends on their synchronization; an
unconverted queue dependency invalidates the claimed all-queue experiment.
Keep `TPipe` if using `TBuf` through `TPipe::InitBuffer`; this is different
from Ascend C's separate static-tensor programming paradigm, which has its
own API and event restrictions.

Proceed only if the installed SoC/CANN version supports the chosen `TBuf`
positions and every former queue dependency can be expressed and validated
with the available synchronization APIs. A high-level API requiring a queue,
an unproved cross-core/lane handoff, or a required queue depth that cannot be
represented safely by distinct fixed buffers makes this complete conversion
`no_go`. The action may be reconsidered after a different schedule or API
path is established.

## Buffer and lifetime plan

For each former queue slot, reserve a distinct `TBuf<TPosition::...>` through
`TPipe::InitBuffer(buf, bytes)`, then obtain a bounded
`LocalTensor<T>` through `buf.Get<T>(elements)`. Check `elements * sizeof(T)
<= bytes`, alignment, target UB budget, and API-specific byte limits. Repeated
`Get` calls on the **same** `TBuf` return tensors starting at the same base;
they do not allocate additional slots. Explicit offsets need a proved
non-overlapping layout. If two tiles must be live at once, allocate enough
separate fixed buffers or establish disjoint slices and their lifetimes.

For every buffer, record the producer instruction, first consumer, final
consumer, and the completion point of asynchronous reads and writes. A buffer
may be overwritten only after its final consumer has completed. Account for
zero work, the last partial tile, all dtypes, and repeated loop iterations.
Compare peak UB with the parent, including any slots previously provided by
the queue's buffer count. If the action needs double buffering, represent it
as separate ping/pong `TBuf` slots with a proved manual event schedule; one
`TBuf` cannot preserve producer-consumer overlap by itself.

## Manual synchronization contract

After removing all queues, **spell out every required synchronization edge
manually**. For each edge record the source pipeline, destination pipeline,
buffer, tile index, hazard (`RAW`, `WAR`, or `WAW`), event or barrier, and when
the event ID can be reused. The core's MTE2, Vector, MTE3, and Scalar pipelines
can execute asynchronously; source-code order alone does not prove that an
earlier operation finished. Do not assume the compiler's auto-sync option
recreates `EnQue`/`DeQue` semantics after removing the queue programming
model.

For a simple single-buffer vector copy/compute/store loop, the proof normally
includes these edges:

```text
GM -> UB copy for tile i completes    before Vector reads input i      (MTE2 -> V)
Vector writes output i complete       before UB -> GM store reads it  (V -> MTE3)
Vector finishes reading input i       before MTE2 reuses input slot  (V -> MTE2)
MTE3 finishes reading output i        before V reuses output slot    (MTE3 -> V)
MTE3 finishes the final store         before buffer/pipe teardown or kernel end
```

Additional dependencies arise from Scalar reads/writes, multiple vector
operations on the same bytes, copy-to-copy reuse, multiple in-flight tiles,
and any cross-lane or cross-core handoff. Use the exact target's legal
`TQueSync<src,dst>::SetFlag/WaitFlag` pair for required cross-pipeline
ordering and `PipeBarrier<PIPE_...>` for required same-pipeline completion.
Allocate and release event IDs through the supported `TPipe` API; pair each
set with its wait and prove that an ID is not reused while an earlier signal
is outstanding. A pipe barrier orders only its specified pipeline. A
cross-pipeline event does not replace a necessary same-pipeline lifetime
fence. AIC and AIV have separate local memory; a handoff between them needs
an explicit supported communication path rather than a local event alone.

The sequence above is a dependency inventory, not copy-paste kernel code.
Determine exact instructions and event placement from the actual dataflow,
compiler output, target capability, and address aliasing. Keep any compiler
inserted synchronization in the audit. If a dependency cannot be proved,
the all-`TBuf` variant is not eligible for evaluation.

## Where the speed opportunity comes from

The candidate can reduce per-iteration queue state changes and tensor
allocation/free bookkeeping. More importantly, its explicit dependency
graph may allow a producer to start the next independent tile earlier and a
consumer to wait only for the bytes it actually needs. Optimize by narrowing
the waiting pipeline, event placement, and buffer lifetime after proving
the relevant hazard. Avoid broad barriers that serialize independent work,
but never delete a wait merely because it appears in a trace. The safe
minimal schedule is the transitive set of completion edges required by the
dataflow and buffer reuse.

Manual events and extra fixed buffers have costs. A queue-free version can
increase instruction count, event pressure, UB use, or lost overlap. CANN's
documented in-place `TQue` mode is a comparison option for a *separate*
action: it reduces repeated queue bookkeeping while retaining `EnQue` and
`DeQue` synchronization. It does not satisfy the all-`TBuf` experiment.

## Campaign action and falsification

Before generation, pin the parent source hash, exact SoC/CANN identity,
queue inventory, current and proposed buffer maps, dependency graph, event
ID plan, affected cases, and expected score opportunity. A prior source
observation that a queue exists is not evidence that its synchronization is
the device bottleneck. Use an exact-parent trace or generated instruction
summary to count queue-related instructions and waits; label simulator data
as diagnostic. Compare with any earlier buffer-lifetime or barrier attempt
and state what condition has changed.

Build and check zero, one, and multiple tiles; aligned and ragged tails;
each supported dtype; special values; and cases stressing buffer reuse or
event wraparound. Compare output with the same mathematical oracle and check
guard regions. Inspect the generated synchronization and a device profile
for actual wait reduction or restored overlap. The official complete CANN
Bench case set decides correctness and score; the harness's paired-repeat
rule decides near ties. Reject a build failure, correctness failure, hang,
or unconfirmed full-suite gain without treating it as a universal ban on
future, differently scheduled actions.

## Documentation basis

This card was written from documentation for
`TBuf`, `TQue`, `TBuf::Get`, automatic synchronization, intra-core
`TQueSync`/`PipeBarrier`, static tensor programming, and in-place `TQue`
operations. The documentation describes API behavior and legal scheduling;
it provides no measured speedup for a new campaign kernel. Recheck the
installed headers and target-specific support before
turning the idea into an implementation.
