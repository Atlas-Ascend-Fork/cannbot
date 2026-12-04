# Vector work and arithmetic

**Mechanism.** Replace repeated scalar reads or per-element control with vector operations when the mathematical contract and hardware support them. Also compare equivalent instruction sequences when their numerical behavior is acceptable.

**Possible actions.** Use a vector reduction or final computation in place of repeated scalar reads; compare supported intrinsic sequences for reductions, nonlinear functions, or other operator-specific arithmetic. Consider fusion only when the numerical contract permits it.

**Evidence to seek.** Count scalar round trips, vector instructions, temporary buffers, and conversions in the current kernel. Confirm the expected bottleneck with official timing and, where available, an exact-parent profile. A faster instruction in isolation need not improve the full kernel.

**Prerequisites and risks.** Check vector lane/repeat rules, reduction semantics, accumulation dtype, rounding, evaluation order, and NaN/Inf behavior. A vector epilogue may depend on a vector reduction and need extra UB for broadcast or scratch. Fused arithmetic is legal only when the golden contract and tolerance allow its evaluation order.

**Falsification.** Reject on any correctness failure, including special values and boundary shapes. A passing focused case is insufficient; compare the full official score and repeat near ties as configured.
