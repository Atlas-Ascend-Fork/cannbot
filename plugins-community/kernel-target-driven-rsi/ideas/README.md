# Universal kernel search ideas

This directory is a standalone design for an action-aware search layer in `campaign_foundation`. Start with [DESIGN.md](DESIGN.md) for the data contract, lifecycle, integration points, and acceptance criteria. [example_action.json](example_action.json) is an illustrative concrete action. The family files below provide reusable search ideas.

The catalog contains reusable **hypothesis families**, not a legal action space for every operator. It describes mechanisms that can be instantiated only after checking the operator contract, implementation, hardware, and evidence. No tile size, queue depth, instruction, or measured gain is assumed to transfer between operators.

- [Work granularity](work_granularity.md): amortize fixed costs by changing the amount of useful work per transfer or iteration.
- [Dataflow and layout](dataflow_and_layout.md): reorganize data movement, storage, and reuse.
- [Vector work and arithmetic](vector_work.md): replace repeated scalar work or compare legal instruction sequences.
- [Overlap and synchronization](overlap_and_sync.md): overlap independent stages and synchronize their dependencies precisely.
- [Algorithms and specialization](algorithms_and_specialization.md): compare algorithm families and specialize only for proven case predicates.
- [Multi-output corner-case branches](multi_output_input_corner_cases.md): enumerate parameter combinations such as `BIAS == 0` and `alpha == 0`, preserving every output's contract.
- [Rolled-back tail copy](tail_rollback_copy.md): evaluate an idempotent overlapping final-block copy for ragged UB-to-GM tails.
- [TBufPool memory reuse](tbufpool_memory_reuse.md): reuse UB storage only across proved non-overlapping tensor and asynchronous lifetimes.
- [All TQue to TBuf with manual synchronization](tque_to_tbuf_manual_sync.md): replace every queue in one candidate kernel and explicitly schedule every former queue dependency, with a measured opportunity to reduce waiting.
- [Ping-pong pipeline with TBuf](tbuf_ping_pong.md): implement future double-buffering candidates with explicit ping/pong storage and synchronization.

Double-buffering proposals may use a documented `TQue<..., 2>` queue pipeline
or separate `TBuf` ping-pong slots with explicit dependencies. Each proposal
needs an exact-target UB budget and correctness checks. Historical attempts
remain evidence about their own source and schedule.

## How to use an idea

1. Start from the pinned mathematical contract, ABI, current source, full-case score report, and exact target SoC/CANN version. Pick the affected case class and estimate its score opportunity.
2. Identify one mechanism that could improve those cases. Label each claim as a source observation, device measurement, simulator observation, or inference. Simulator activity alone does not establish a device bottleneck.
3. Instantiate the family as a concrete operator-specific action. State the current and proposed implementation choices, prerequisites, dependency resets, affected files and cases, numerical and hardware risks, and a falsification condition. Check the relevant CANN documentation and available hardware resources before calling it legal.
4. Compare against prior attempts in the campaign. A previous regression, failed build, or inconclusive near tie is not a universal ban; retry only with a changed condition, repair, or new evidence. Distinguish performance failure from implementation failure.
5. Generate one candidate, check all open cases with the official evaluator, and use the campaign's paired-repeat rules for near ties and target hits. Record the outcome against the specific action and parent. A plausible mechanism is not a measured gain.

The directory describes the action-aware proposal mode. `search.py` pins the
catalog and records an action ledger when this mode is enabled.

## Limits

The same mechanism can help one kernel and hurt another. Earlier buffering, wide-tiling, and synchronization attempts in this harness did not establish a general gain. A recipe from another operator can suggest what to investigate, but cannot make a new action legal or predict its speedup. The official full-case evaluation remains decisive.
