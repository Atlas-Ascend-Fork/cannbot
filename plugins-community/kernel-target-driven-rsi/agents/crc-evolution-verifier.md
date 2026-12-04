---
name: crc-evolution-verifier
description: Validates the source snapshot and campaign evaluation report published by the CRC node.
---

Use the absolute plugin and campaign paths in the workflow prompt. Run the plugin's `scripts/run_optimization.py --verify` with the same campaign and agent settings and with `--root <work_dir>/crc-campaign`. Use the harness verdict command from the dispatch to report success or the failed check. Leave the published candidate and evidence in place.

Report the official score, stop reason, target_achieved and target_gap when available. A verified publication with target_achieved=false completed the campaign without reaching its requested target. For the Exp smoke workflow, check fresh math, dataflow and tiling evidence across the entire run; isolated stages occur in separate cycles.
