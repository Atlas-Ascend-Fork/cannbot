---
schema_version: 1
id: strategy-card-replace-with-mechanism
kind: strategy-card
topics: ["performance-modeling"]
aliases: ["replace with a symptom", "replace with an API or mechanism"]
scope: Replace with the public execution pattern and its boundaries.
evidence: Replace with the measured environment, scope and paired result.
---

# Replace with the reusable decision and the affected cost

<!-- knowledge-section: {"id":"when-to-use","aliases":["replace with an observable symptom"]} -->
## When to use

- **Match.** Name the observable bottleneck, the actual path to inspect and the conditions the current implementation must meet.
- **Check.** Show how to derive those conditions from its layout, dispatch, resource budget or steady-state measurements.
- **Skip.** Give a concrete counterexample and identify the original path to keep.

## Why it works

Start with the choice the implementation can vary and the reason it is legal. State the dependency, ownership, lifetime, or numerical property that must hold. Explain why that property allows the same result after the change.

Give a decision the reader can recompute. Compare the existing and proposed paths in the same units. Tie the removed work or wait to the limiting stage, and account for the new cost that can reverse the decision. Counts, bytes and live ranges support the estimate. Measured elapsed time confirms the gain. Treat stage attribution as a hypothesis when the evidence measures only total time.

## Before and after

Replace both snippets with a short, self-contained example from a different computation. Define inputs, units, alignment, valid lanes and relevant event or ownership conditions in the card. Keep implementation-specific parameter choices open for the reader to derive.

```cpp
// Before: show the costly operation or dependency in context.
```

```cpp
// After: change one mechanism and show how the original fallback is retained.
```

Work through a match with numbers from a different computation. Change one relevant condition, such as reuse, stage readiness or storage capacity, and run the same calculation on the fallback. This checks whether the reader can reconstruct the decision from a new workload.

## How to verify

Name the observation that isolates the claimed mechanism. Specify which factors stay fixed and what observation would falsify the explanation. Check the actual device path, exact semantics, fallback, and complete elapsed time in paired runs. Distinguish a local improvement from a whole-task improvement.

**Transfer check.** Show how to make the same decision for a different computation. Give a similar-looking case where the invariant or cost estimate fails, and state which observation determines the fallback.
