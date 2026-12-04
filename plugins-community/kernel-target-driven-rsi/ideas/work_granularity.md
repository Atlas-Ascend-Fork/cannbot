# Work granularity and tiling

**Mechanism.** Process more useful elements per descriptor, loop iteration, or instruction setup. This can amortize fixed costs and increase contiguous transfer size. Smaller tiles may instead help when UB capacity, tails, imbalance, or occupancy dominate.

**Possible actions.** Change the number of rows or elements processed per tile, items grouped per batch, columns handled per iteration, or elements handled by one expensive final computation. Choose concrete sizes from the target's resource limits and measurements; there is no universal default.

**Evidence to seek.** Count descriptors and per-tile instructions in the current implementation. Compare official timing across case sizes. Use an exact-parent profile or simulator trace to investigate setup cost, while keeping simulated time separate from device time. Estimate the expected full-suite score effect before building.

**Prerequisites and risks.** Check UB use, maximum copy length, address and length alignment, vector repeat limits, core occupancy, tail masks, and short final tiles on the exact SoC/CANN version. A tile-size change may require a different dataflow or epilogue buffer lifetime. Changing only an aligned copy instruction at the same tile size is a distinct hypothesis and may have little effect.

**Falsification.** Reject the proposed size if any open case fails, if the intended case class does not improve on official device timing, or if full-suite score gain is not confirmed under the campaign's repeat rule. Record the size and parent context so the same attempt is not relabeled as new.
