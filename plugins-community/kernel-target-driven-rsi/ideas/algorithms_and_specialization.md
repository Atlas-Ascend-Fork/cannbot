# Algorithms and specialization

**Mechanism.** Choose a different algorithm or specialize a hot path for a case class when the same mathematical result can be produced with less work. These are general search directions, while their concrete choices are highly operator-specific.

**Possible actions.** Compare algorithms with different work and memory costs; use a supported fused operation; select a dtype-specific path; hoist invariant decisions; or omit arithmetic only when the exact contract makes it semantically redundant. The candidate algorithms and predicates come from the current operator, not this catalog.

For an operator with multiple outputs, enumerate corner-case parameter combinations and prove the result of every output in each branch. A zero-valued bias or scale can remove work only where the full output contract permits it.

**Evidence to seek.** State the complexity and traffic difference at the actual shape, dtype, and parameter values. Identify a measured case-class opportunity and check whether the compiler already performs the proposed simplification.

**Prerequisites and risks.** Preserve output ordering, tie behavior and indices where applicable, dtype promotion, rounding, NaN/Inf propagation, and all optional attributes. An identity-looking parameter does not automatically make its arithmetic removable: intermediate operations can still affect special values. Any fast path must leave the general path correct for every open case.

**Falsification.** Reject if the full correctness gate fails or the complete official score has no confirmed improvement. Record the parameter predicate and implementation context; a result from one operator does not establish a universal recipe.
