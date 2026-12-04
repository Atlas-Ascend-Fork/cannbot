# CANN Bench campaign harness

This package runs a pinned CANN Bench operator campaign. It creates an operator baseline, builds and installs candidate source, evaluates the complete open case set, and stores immutable source snapshots, command logs, reports, and search decisions. The harness does not start a live run on import.

## Configure a campaign

Create a JSON file for `CampaignConfig` in `src/campaign_foundation/config.py`. It must identify the operator and task path, list every open case ID, set candidate and cycle limits, target score, SoC, device, and CANN version, and pin the CANN Bench and skills checkout commits. `task_hashes` must contain SHA256 values for `proto.yaml`, `cases.yaml`, `cases.csv`, `golden.py`, and `desc.md`. Source verification checks the commits, tracked-file cleanliness, task hashes, complete CSV/YAML case agreement, and selected skill paths before work begins.

Use a new campaign root for each distinct pinned identity. The SQLite state, source snapshots, command records, handoffs, preflight plans, simulator manifests, and evaluation reports are written under that root. An existing root rejects a different pinned configuration.

[`../config/runtime.example.json`](../config/runtime.example.json) illustrates separate run settings for `max_full_cycles`, `target_score`, absolute skill and framework-reference directories, and a buildable `baseline_scaffold` reference. Copy it to a local runtime file and edit the values for the target host. With `--runtime-config`, `prepare-settings` runs a setup role that creates and validates `<root>/agent_settings.json`; each role must select a concrete framework file and may select skills from the campaign's `selected_skills`. Without it, the bundled [`agent_settings.json`](../config/agent_settings.json) is used; `--agent-settings` can select another file. The optional `ideas_directory` points to the operator-independent [idea catalog](../ideas/README.md).

Use `--agent-provider codex`, `--agent-provider claude`, or `--agent-provider opencode` to choose the CLI for campaign roles. Pass `--agent-executable` for a custom binary and `--agent-model` to select a model. Codex also accepts the campaign's optional `codex_model` and the legacy CLI option `--codex PATH`. Codex transport failures before agent work starts are retried up to three times within the role timeout. Each attempt retains its command and event logs. Attempts scheduled for retry also record `retry.json`.

```bash
PYTHONPATH=src python -m campaign_foundation.cli prepare-settings --config /path/to/campaign.json --runtime-config /path/to/runtime.json --root /path/to/campaign-root
PYTHONPATH=src python -m campaign_foundation.cli baseline --config /path/to/campaign.json --runtime-config /path/to/runtime.json --root /path/to/campaign-root
```

The configured baseline scaffold must contain the operator's device kernel, host, ACLNN API, and plugin source tree. The contract, implementation, and diagnosis roles receive configured skills and code references. Implementation produces candidate source; the harness alone performs build, installation, and evaluation. The official complete CANN Bench `EvalReport` is the score and correctness authority. A target hit requires every open case to pass.

Generated source gets one correction attempt if it is missing the configured operator's kernel, host, API, or plugin files, or if its operator code is unchanged from a matching operator in the sample scaffold. If a submitted baseline then fails to build, `baseline` uses the captured diagnosis or build logs for one repair attempt, submits the edited copy as a new candidate, and evaluates it. Repairs may change any build input, including operator code and packaging files. The failed snapshot remains immutable. `baseline` exits nonzero if no candidate passes the complete official evaluation.

For a foundation reset, the operator source may declare `foundation_files.json` inside its `csrc/ops/<operator>` directory with a `regenerated_files` array of source-relative paths. The list must cover device kernel, host tiling, and API sources; all other files remain sealed. Without this manifest, the harness discovers kernel files, host `*tiling*.cpp`, and non-`aclnn_` API `.cpp` files.

## Search and diagnostics

`search` takes a separate JSON file for `SearchConfig` in `src/campaign_foundation/search.py`. It pins a baseline source snapshot and hash, search mode, budgets, and evidence. Set `simulator_cases` to one or more open case IDs. Search launches or reuses a pinned simulator capture for each successful parent before any design role; failure stops that round. Set `simulator_required: false` only for a campaign that deliberately omits simulation. Candidate branches are snapshotted before evaluation. The harness uses full reports for ranking, bounded repeats for near ties, and a second full evaluation to confirm a target hit. Direct ACLNN preflight checks a small representative case set before an official evaluation; it does not assign a score. Research and simulator outputs are diagnostic evidence only.

```bash
PYTHONPATH=src python -m campaign_foundation.cli search --config /path/to/campaign.json --search-config /path/to/search.json --root /path/to/campaign-root
PYTHONPATH=src python -m campaign_foundation.cli status --config /path/to/campaign.json --root /path/to/campaign-root
```

Build, installation, and evaluation are serialized by a host-wide lock and durable process marker. If a worker dies, inspect the recorded process tree and installation state before using `recover-process --confirm-stopped`. Different hosts require external coordination for shared installations.

Before design roles run, the controller summarizes the complete passing official report and pinned `cases.yaml`: every open case, dtype and shape, measured time, modeled hardware-anchor opportunity, target gap, and exact-device score-anchor availability. Set `device_profile_cases` to open case IDs when on-device pipe counters are needed; the harness reinstalls the exact passing source, captures one full-shape kernel per case, pins its profile manifest, and labels these counters diagnostic rather than official score evidence. The performance role must return observations, inferences, and unknowns. A proposal-shaped performance handoff is replaced by the controller summary before the hypothesis role receives it. Each proposal records the aggregate anchor opportunity of its affected cases and the remaining target gap. The anchor is a planning point, not a hard ceiling.

In proposal rounds, the harness retries a duplicate idea once, then skips that slot without implementing it. Set `prior_search_states` to `[{"path": "/absolute/prior/search/state.json", "sha256": "..."}]` to supply prior trials. An optional `ideas_directory` pins the family catalog and supplies mechanism, prerequisite and falsification guidance. Unknown preconditions remain blocked. Direct ACLNN preflight records a skipped plan for input formats it cannot preserve, and the complete official evaluation still runs.

For a new general search, set `proposal_axes: ["tiling", "dataflow", "math"]`. The controller rotates the axes across local slots, fixes each slot's allowed decisions and keeps sibling proposals out of the agent input. The structured handoff records a canonical decision and typed before/after settings. The trial key binds those settings to the parent source, pinned task, device and measurement protocol. Predicted affected cases, implementation symbols and prose are excluded from identity. Use file-specific `source_checks` for additions or removals and `source_invariants` for fragments that must retain their presence or absence. The controller checks both against the pinned parent at admission and checks the implemented source before the build. For older handoffs without `source_invariants`, it derives invariants from parent-matching checks and still requires a transition. Imported states with an unknown protocol supply advisory history. Add `perf_batch_cases` to a pinned history entry when the mode of an older run is known.

With `foundation_enabled: true`, set `foundation_trials` to reserve structural attempts before local rounds. The configured axes rotate with tiling last for these attempts. Each starts from the pinned baseline and uses the existing isolated foundation implementation path. One attempt includes bounded idea and implementation retries and can submit at most one candidate. A no-go, persistent duplicate or failed implementation consumes that attempt. A confirmed score target may end a non-runtime search early. In runtime mode the launcher adds candidate and evaluation capacity for the foundation attempts beyond the local idea goal. For a direct `search` invocation, include that capacity in the campaign JSON. The old handoff and scheduling stay available when `proposal_axes` is omitted. Start a fresh search root to change the pinned settings.

With `proposal_axes`, a local idea counts toward the runtime goal after its unique candidate passes the official full suite. Blocked implementations, duplicate sources, and failed official evaluations do not count. The score target and idea goal are reported independently.

Run the fake-tool test suite with `python -m pytest -q` from the plugin root on Linux.

## One-command baseline and search

`scripts/run_full_campaign.py` runs baseline evaluation, then starts search in a sibling `-search` campaign root. It writes a launch manifest, a summary, and separate stage logs under the baseline root. Supply a campaign config, a search template, and either runtime config or validated agent settings:

```bash
python scripts/run_full_campaign.py --config /path/to/campaign.json \
  --root /path/to/exp-run --search-template /path/to/search-template.json \
  --runtime-config /path/to/runtime.json
```

Use `--agent-settings /path/to/agent_settings.json` in place of `--runtime-config` for a prepared role map. Both stages receive the selected resource mode. Existing campaign roots pin their original settings; use new roots when changing resource configuration. Add `--baseline-source /path/to/operator/source` to submit existing source instead of generating it through contract and implementation roles. The launcher selects the successful baseline candidate and fills the search template's source, SHA256, and source campaign fields from its snapshot. It requires `max_near_tie_repeats_per_candidate: 2`. To evaluate `N` independent ideas with paired repeats, set `proposals_per_round: N`, `parent_policy: best`, at least `1 + 5*N` campaign cycles, and at least `N + 1` candidate slots. A close score without completed repeats is marked provisional and cannot become the next search parent. The launch summary reports the requested idea count, cycle budget, submitted candidate count, highest observed score, and highest nonprovisional score.

With `--runtime-config`, `max_full_cycles` is the number of distinct actionable ideas to generate and try. The controller checks action identity across rounds, retries a duplicate, and records progress in `search/state.json`. The launcher reserves one candidate slot per idea and enough full evaluation cycles for paired repeats and target confirmation. Runtime mode leaves agent tokens, role calls, and total search time uncapped and retains individual role and evaluation timeouts. It continues after an early target hit and publishes the best confirmed full-suite result after the idea goal. A run that cannot reach the requested count exits nonzero with its partial state. Without runtime mode, the campaign's `max_cycles` and `max_candidates` remain the search budgets.
