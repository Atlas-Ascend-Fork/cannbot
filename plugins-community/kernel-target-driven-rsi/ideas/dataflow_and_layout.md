# Dataflow, layout, and memory movement

**Mechanism.** Change how work and data move through the kernel: row-by-row versus contiguous tiles, per-item versus chunk processing, interleaved versus separated data, or repeated loads versus reuse. A structural change can remove a fixed cost that local arithmetic tuning cannot address.

**Possible actions.** Compare processing one logical item at a time with contiguous groups; alter data layout only when the consuming operations benefit; reuse small invariant inputs when their lifetime and synchronization are safe. Derive each candidate from the operator's shapes and access pattern.

**Evidence to seek.** Map reads, writes, dependent GM round trips, DMA descriptors, and the busiest pipe for each dataflow. Identify which cases and shapes benefit. Check whether the current source already performs the proposed transformation before spending a candidate.

**Prerequisites and risks.** An architecture change may require coherent updates to host tiling, kernel organization, launch parameters, UB allocation, and dependent local levers. Preserve input/output order, numerical evaluation order, all dtype paths, special values, and tails. For this harness, a foundation rewrite must stay within its computational file boundary and preserve the fixed ACLNN interface.

**Falsification.** The new dataflow must pass the complete official case set and improve the complete score. A profile showing transfer activity is a lead, not proof that a particular layout or copy rewrite will win.
