# Pipeline overlap and synchronization

**Mechanism.** Overlap input transfer, compute, and output transfer when independent work exists. Reduce barriers only when the exact data dependency can be expressed with a narrower safe synchronization primitive.

**Possible actions.** Change the number of in-flight tiles, input or output buffering, buffer lifetime, or synchronization placement. A double-buffering candidate may use a documented `TQue<..., 2>` queue pipeline or separate TBuf ping/pong slots with explicit dependencies. Derive the concrete schedule from the actual dependency graph and available memory.

**Evidence to seek.** Draw the per-tile dependency chain and identify stalls or serialization in an exact-parent trace. Verify that enough independent tiles exist for overlap and that the generated code actually issues the next transfer early. Profile or simulation is diagnostic; official device timing decides gain.

**Prerequisites and risks.** Account for all extra UB buffers, their ping/pong lifetimes, explicit cross-pipe handoffs, event IDs, and the final partial tile. When converting a queue-based parent, inventory the old Alloc/EnQue/DeQue/Free handoffs and replace every required dependency manually. Do not remove a barrier based only on its appearance in a trace; establish which writes it orders and how that ordering remains safe. A failed historical double-buffering attempt is evidence about that particular schedule; another attempt needs a distinct mechanism.

**Falsification.** If the candidate fails correctness, hangs, or does not show a confirmed full-suite gain, retain the parent. Record whether failure was a performance result, an invalid synchronization, or an implementation failure.
