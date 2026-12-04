# Standalone design: reusable ideas and concrete search actions

## Purpose and boundary

This directory is a complete design for turning reusable kernel optimization ideas into auditable experiments in `campaign_foundation`. It contains the idea catalog, the decision model, an example record, and acceptance criteria. All concepts needed to understand the proposed action layer are defined here.

An **idea family** is a reusable mechanism, such as increasing work per DMA descriptor. A **concrete action** applies that mechanism to one operator, contract, target, case class, and parent implementation. A **trial** implements and evaluates an action against a particular parent snapshot. A **recipe** is a confirmed gain with its context and measured evidence. A **no-go** is a scoped reason to avoid or defer an action; it is never a universal verdict on the family.

The catalog is deliberately open-ended. The five family files cover recurring patterns but cannot enumerate every legal algorithm, dtype path, or architecture. An agent can propose a new operator-specific action, including one outside the catalog, through the same admission gate. A new reusable family belongs in a new catalog revision.

## Existing harness contract

The current harness selects a parent candidate, computes score priorities, obtains performance analysis, then asks an architecture or hypothesis role for the next change. It passes `search_brief` and text history. It stores branches, role calls, reports, and source hashes in `search/state.json`. The architecture handoff currently distinguishes `local`, `foundation`, and `no_go`; local work edits a copy of the parent source, while foundation work regenerates bounded computational files from a fresh scaffold. The official full-case CANN Bench report is the correctness and score gate. Near ties and target hits use repeated full evaluations. Candidate, cycle, role-call, elapsed-time, and token rules remain campaign bounds.

The action layer sits between analysis and candidate generation in proposal mode. It narrows what the role can select and records why, while the existing source snapshot, evaluator, score retention, process lock, and confirmation machinery remain authoritative. Proposal mode now records outcome-bearing history, checks explicit source and UB preconditions, runs a bounded build and accuracy precheck with repair, reuses verified packages by source hash, and records scoped recipes and no-gos. Static source conformance recognizes changed code lines containing the claimed typed value; it is a conservative lexical check, not a C++ semantic proof. Hardware checks currently cover aligned UB capacity only, using an exact installed platform record when available; alignment and API copy limits need further dedicated validators.

## Components and ownership

1. **Versioned family catalog.** The five Markdown files describe mechanisms, evidence, preconditions, risks, and falsifiers. They are search guidance, not SoC-specific legality rules. Pin a content hash when a campaign opts into the action layer. Compute `catalog_revision` as SHA256 of canonical JSON mapping each sorted family filename to the SHA256 of its exact UTF-8 bytes; edits to `DESIGN.md`, this README, or the illustrative JSON do not silently change an active catalog.
2. **Proposal intake.** The architecture or hypothesis role may instantiate a family as a concrete action. It may also propose `custom` with an explicit mechanism and reason the catalog does not cover it. The model supplies hypotheses; it cannot declare its own proposal legal, measured, or promoted.
3. **Deterministic admission.** The controller checks schema, pinned task and hardware, source boundary, current parent, search mode, required evidence, prerequisites, and duplicates. Hardware legality may require a named check against installed CANN documentation or a static validation result; unknown legality remains unresolved, not silently accepted.
4. **Action ledger.** Append-only events record proposal, admission, selection, source generation, evaluation, confirmation, block, reopen, and final outcome. A materialized inventory derives each action's current availability. Events preserve failed attempts and decisions across restarts.
5. **Selector.** Rank admitted available actions by case score opportunity, strength and freshness of evidence, estimated cost, and relevance to the measured parent. Ranking is advisory and records its reasons. It cannot bypass admission or campaign budgets.
6. **Evaluation bridge.** The selected action ID is attached to the existing role payload and branch record. Only the existing official evaluator can create a performance verdict. A confirmed gain may become a recipe; failed source generation cannot.

## Establishing the current decisions

The harness does not currently store a decision vector. At campaign bootstrap, record only architecture and local choices that can be verified in the pinned parent source or a trusted build artifact. Each field needs a semantic name, typed value, and evidence location. Unverified fields are `unknown`; do not fill them from an agent's description alone. There is no requirement to enumerate every possible value in advance.

Before admitting `change.from -> change.to`, verify that `from` matches the current parent implementation. For a local change, confirm that the resulting source implements `to` before the official probe; a nonconforming or unchanged source is a coding outcome, not a trial of the mechanism. For a foundation change, verify the coherent regenerated implementation and re-evaluate all dependent choices. A promoted candidate updates the recorded current decisions only for fields whose implementation was verified. New decisions discovered during source inspection may be added to the campaign ledger with evidence. This prevents a textual decision vector from drifting away from the kernel actually measured.

## Concrete action record

`example_action.json` illustrates the proposed record shape. It is an example, not a real authorized experiment or a new campaign configuration. An implementation should validate these fields before assigning an action ID:

- `schema_version` and `catalog_revision`: version the data contract and the catalog snapshot. A custom proposal uses `family_id: "custom"` and a stated mechanism.
- `operator`, `contract_sha256`, `bench_commit`, `soc`, `cann_version`: bind the action to the exact task and target. Evidence from a different identity is advisory only.
- `parent_candidate` and `parent_source_sha256`: bind a trial to its immutable implementation. A new parent requires a new eligibility check.
- `scope`: `local` or `foundation`. For foundation, also supply a supported change type, affected computational files, and coherent host tiling, kernel, and launch plans. The current search mode determines which scopes are allowed.
- `change`: one canonical semantic change with `path`, `from`, and `to`. Multi-field foundation changes may be one coherent action when their dependency relation is explicit. Keep code edits and free-text labels out of identity keys.
- `case_classes`: exact affected case IDs or reproducible predicates. Do not claim an effect on all cases without a mechanism.
- `preconditions` and `dependency_resets`: machine-checkable conditions or named unresolved checks, plus fields that must be reconsidered when architecture changes. A failed prerequisite blocks a trial only while that condition holds.
- `evidence`: typed observations with source, artifact SHA256 where available, and concise interpretation. Types are `official_measurement`, `device_profile`, `simulator`, `source_observation`, `hardware_documentation`, and `inference`. Inference must be labeled as such; a simulator is never an official score.
- `expected_mechanism`, `risk`, `falsification`: explain the predicted effect, correctness hazards, and the exact result that would reject the hypothesis.

For machine checks, case predicates use only `all`, `any`, `eq`, `in`, `gte`, and `lte` over fields already available from the pinned case manifest. A case ID list restricts the action to those cases; a predicate may further narrow it. Unknown fields or an uncomputable predicate block admission. Preconditions use named controller checks with typed expected values; the controller computes observed values. A `source_property` check needs a computational `path` and literal `contains` string. A `hardware_check` needs a `ub_plan` containing positive `elements`, `element_bytes`, and `slots` for each simultaneously reserved buffer, plus optional `overhead_bytes`. An incomplete or unsupported check is invalid; a complete check awaiting installed hardware evidence is blocked; a failed check is invalid. Do not evaluate arbitrary code or free-text conditions as predicates. The example's UB check remains blocked until an exact platform capacity is available.

## Identity and scope

Compute `action_id` as SHA256 of canonical JSON containing the operator and pinned contract/hardware identity, scope, normalized semantic change, and the sorted case IDs obtained by evaluating the case predicate against the pinned manifest. Family ID is provenance, not identity: relabeling the same action as `custom` must not bypass deduplication. Canonicalization uses UTF-8 JSON with sorted keys, fixed separators, normalized path names, sorted case IDs, and typed values; do not coerce `true`, `1`, and `"1"` to the same value. Exclude free-text explanations, timestamps, and evidence from this key so paraphrasing cannot create a new action. Compute `trial_key` from `action_id`, parent source SHA256, and the current architecture/dependency fingerprint. Record both the canonical fields and their hashes for audit. If the implementation discovers that two different actions have the same semantic key, reject the duplicate or revise the change representation before evaluation.

A performance no-go is scoped to the tested trial context and explicitly states what would reopen it, such as a changed architecture, case class, bottleneck, or implementation. A coding no-go is scoped to the failed implementation attempts and a bounded retry policy. A recipe stores the exact source SHA256, parent, official report IDs, score comparison, target identity, and action. Cross-operator recipes may influence ranking, but cannot make another operator's action legal or measured.

## Lifecycle

1. **Bootstrap.** Pin catalog revision alongside campaign identity. Read the current parent snapshot, complete report, search mode, `search_brief`, profile and simulator evidence, and the historical branch ledger. Existing campaigns should continue with their saved settings; adding a new catalog pin to a running campaign requires an explicit new campaign or a separately audited migration.
2. **Discover.** Ask a model to instantiate applicable family ideas using the operator contract and evidence; use deterministic instantiators only where an operator-specific adapter actually exists. Admit novel model proposals through the same gate. Preserve actions that are temporarily blocked rather than dropping them. The catalog is not a finite operator action space and cannot generate concrete values by itself.
3. **Admit.** Validate structure and task contract; check source and ABI boundaries, search mode, hardware requirements, prerequisites, dependency resets, parent identity, and duplicates. Store every rejection with its reason and evidence.
4. **Inventory.** Derive one of `available`, `blocked`, `in_progress`, `tried`, or `invalid` for each action under the current parent. `blocked` includes an explicit reopening predicate. `tried` requires an official completed trial for the same trial key. Build/runtime failure is recorded separately and does not prove a performance loss.
5. **Select.** Give the decision role only admitted available actions plus short evidence summaries, the current vector/state, blocked reasons, and history. Require an action ID in its handoff. Revalidate the chosen action immediately before source generation. If the role proposes a new action, run admission first. If it returns `no_go` while an available action remains, require a reason for declining each relevant action; do not treat that answer as search exhaustion.
6. **Execute.** Persist the selection and input hash before invoking the candidate or foundation role. Carry action ID and trial key through branch creation, immutable snapshot, official evaluation, confirmation, and retention. A local candidate with unchanged computational source is a no-change outcome, not a performance probe.
7. **Classify.** Correctness failure, build failure, runtime failure, timeout, incomplete official report, measured regression, unresolved near tie, and confirmed gain are distinct outcomes. Promote a recipe only after the existing official full-case and repeat gates confirm gain. Record a performance no-go only after a valid measured comparison; include the parent and reopening condition.
8. **Resume.** Reconcile selected actions with already committed roles, candidates, and reports before starting new work. Do not start the same trial twice because `search/state.json` lagged behind an evaluation commit. Existing role input hashes must include the selected action, catalog revision, and parent context.

A campaign ends with `complete`, a specific budget limit, `waiting_for_evidence`, or `search_exhausted`. `search_exhausted` requires no available admitted actions **and** a completed discovery pass that produced no new admissible action. A blocked action with a plausible unmet external prerequisite is reported as `waiting_for_evidence`; a failed role call or missing data is not proof of exhaustion. Campaign-level `no_go` explains the exhausted inventory and remains separate from per-action no-go entries.

## Ranking without false certainty

Filter by legality and eligibility first. For remaining actions, prefer actions aimed at high score-opportunity case classes and supported by measurements from the exact parent. Document the rank factors and a deterministic tie order. There is no universal speedup coefficient for buffering, vectorization, or any other mechanism. A recipe from another operator can increase interest in a mechanism but must not be multiplied into a predicted score or treated as a proof of transfer.

## Integration map for `campaign_foundation`

- Add a versioned action-catalog pin to `SearchConfig` for new campaigns. Preserve the existing saved-settings equality rule and budget amendment behavior; do not reinterpret old state without an explicit migration.
- Store action ledger events and inventory metadata under new keys in `search/state.json`, or in an append-only companion file referenced by that state. Keep branch source snapshots and official reports as the evidence authority.
- Compute inventory after parent selection and before `_architecture_payload` or the hypothesis role. The current `parent_policy` and `search_mode` still choose the parent and allowed scope.
- Include action ID, trial key, candidate scope, and short evidence in architecture/hypothesis payloads. Extend their handoff validation before candidate generation. Foundation actions must also pass the existing `validate_architecture` and computational-file boundary checks.
- Attach the action identity to branch records before `_role('candidate')` or `_role('foundation')`. After `_evaluate` and `_confirm_near_tie`, classify the trial using the existing report and near-tie records. `_retain` still decides which measured branch is kept.
- Preserve sealed task files, pinned source hashes, current evaluator and process lock, role budgets, immutable snapshots, target confirmation, and the distinction between official measurement and simulation.

## Acceptance criteria

A future implementation is complete when these behaviors can be demonstrated with fake tools and no NPU:

- A paraphrased action on the same parent gets the same identity and cannot consume another candidate slot.
- An unmet prerequisite blocks the action; changing the prerequisite or architecture re-evaluates it without deleting history.
- A measured regression is scoped to its trial; a build failure is never recorded as a performance no-go.
- A previously confirmed recipe is linked to official reports and source hashes. Cross-operator retrieval changes rank only.
- An available action prevents a bare campaign `no_go`; an empty fixed catalog does not prevent admission of a novel legal action.
- `foundation_only` rejects local actions, and foundation actions still satisfy the current file boundary and complete plan.
- Restart after role commit or evaluation commit resumes the same trial without repeating the role call or official evaluation.
- Correctness, full-suite score, paired near-tie, target confirmation, and budget gates behave exactly as they do without the action layer.

The proposal-round path now pins the family catalog, admits typed semantic actions, and records admission, selection, submission, and evaluation events in `search/state.json`. The richer inventory, ranking, recipe promotion, and architecture fingerprint described above remain design targets.
