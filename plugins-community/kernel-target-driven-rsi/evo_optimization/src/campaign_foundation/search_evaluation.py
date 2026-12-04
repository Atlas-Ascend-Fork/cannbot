# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Evaluate candidates, confirm near ties and retain reproducible measurements."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from .decisions import classify_close
from .execution import CannBenchSteps, _require_own_kernel
from .report import validate_success_report
from .state import _digest


def _successful_branches(search, rows):
    for b in search.data["branches"]:
        if not (
            b.get("candidate") in rows and rows[b["candidate"]]["state"] == "succeeded"
        ):
            continue
        yield b


def _ranked_candidates(search, states):
    items = []
    for c in search.campaign.candidates():
        if (
            c["state"] not in states
            or c["score"] is None
            or bool(search.is_provisional(c["id"]))
        ):
            continue
        items.append(c)
    return items


def _needs_manual_pairing(search, cid, rows, pid):
    if not (cid in rows and pid in rows):
        return False
    if not (rows[cid]["state"] == "succeeded" and rows[pid]["state"] == "succeeded"):
        return False
    return not any(
        (t["candidate"] == cid for t in search.data.get("near_ties", []))
    ) and any((m["candidate"] == cid for m in search.data.get("measurements", [])))


class CandidateEvaluation:
    """Evaluate candidates, confirm near ties and retain reproducible measurements."""

    def paired_compare(self, candidate_id: str, reason: str):
        """Force the pinned full-suite pairing after inspecting timing drift."""
        if not reason or not reason.strip():
            raise ValueError("paired comparison requires an audit reason")
        self.campaign.config.verify_sources()
        rows = {row["id"]: row for row in self.campaign.candidates()}
        branch = next(
            (b for b in self.data["branches"] if b.get("candidate") == candidate_id),
            None,
        )
        if branch is None or candidate_id not in rows or branch["parent"] not in rows:
            raise ValueError("candidate must be a recorded search branch")
        parent, candidate = rows[branch["parent"]], rows[candidate_id]
        if parent["state"] != "succeeded" or candidate["state"] != "succeeded":
            raise ValueError("paired comparison requires two passing full evaluations")
        if any(t["candidate"] == candidate_id for t in self.data.get("near_ties", [])):
            raise ValueError("paired comparison already recorded")
        active = self.data.get("pairing_plan")
        if (
            active
            and active.get("status") == "active"
            and active["candidate"] != candidate_id
        ):
            raise ValueError("another paired comparison is unfinished")
        if not active or active.get("status") != "active":
            self.data.setdefault("manual_pairings", []).append(
                {
                    "candidate": candidate_id,
                    "parent": parent["id"],
                    "reason": reason.strip(),
                    "at": datetime.now(timezone.utc).isoformat(),
                }
            )
            self.save_state()
        self.confirm_near_tie(parent, candidate, force=True)
        self.retain_candidates()
        return self.data.get("near_ties", [])

    def evaluation_steps(self, candidate_id):
        steps = self.steps_factory(candidate_id)
        if isinstance(steps, CannBenchSteps):
            steps.deadline = (
                self.data["started"] + self.settings.max_elapsed_s
                if self.settings.max_elapsed_s
                else None
            )
            steps.auto_diagnose = False  # Search accounts for its own diagnosis role.
            steps.preflight_max_elements = (
                self.settings.preflight_max_elements
                if self.settings.proposal_axes
                or self.settings.proposals_per_round > 1
                or self.data.get("catalog_revision")
                else 0
            )
            steps.preflight_max_cases = self.settings.preflight_max_cases
            steps.timeouts = (
                *steps.timeouts[:2],
                min(steps.timeouts[2], self.settings.evaluation_timeout_s),
            )
        return steps

    def evaluate_candidate(self, candidate_id, *, confirmation=False):
        if self.budget_stop_reason() in (
            "elapsed time budget exhausted",
            "cycle budget exhausted",
        ):
            return next(
                c for c in self.campaign.candidates() if c["id"] == candidate_id
            )
        started = self.campaign.run_next(
            self.evaluation_steps(candidate_id),
            require_confirmation=not confirmation,
            confirmation_for=candidate_id if confirmation else None,
            continue_after_target=bool(self.settings.target_ideas),
        )
        if started != candidate_id:
            raise RuntimeError(
                "exclusive evaluation worker busy or candidate unavailable"
            )
        row = next(c for c in self.campaign.candidates() if c["id"] == candidate_id)
        self.data.setdefault("measurements", []).append(self._measurement(row))
        self.save_state()
        if row["state"] == "pending_confirmation":
            first_report = row["report"]
            if self.budget_stop_reason() not in (
                "elapsed time budget exhausted",
                "cycle budget exhausted",
            ):
                if (
                    self.campaign.run_next(
                        self.evaluation_steps(candidate_id),
                        confirmation_for=candidate_id,
                        continue_after_target=bool(self.settings.target_ideas),
                    )
                    != candidate_id
                ):
                    raise RuntimeError(
                        "exclusive evaluation worker busy during target confirmation"
                    )
            row = next(c for c in self.campaign.candidates() if c["id"] == candidate_id)
            if row["report"] != first_report:
                self.data["measurements"].append(self._measurement(row))
            self.data.setdefault("confirmations", []).append(
                {
                    "candidate": candidate_id,
                    "first_report": first_report,
                    "repeat_report": row["report"],
                    "state": row["state"],
                }
            )
            self.save_state()
        return row

    def confirm_near_tie(self, parent, candidate, *, force=False):
        """Repeat in ABBA order, resuming from persisted cycle reports after a crash."""
        if self.settings.max_near_tie_repeats_per_candidate == 0:
            return
        if any(
            t["candidate"] == candidate["id"] for t in self.data.get("near_ties", [])
        ):
            return
        plan = self._pairing_plan(parent, candidate, force)
        if plan is None:
            return
        while plan["cursor"] < len(plan["schedule"]):
            if not self._advance_pairing(plan):
                return
        self._classify_pairing(plan, parent, candidate)

    def evaluate_baseline(self):
        source = Path(self.settings.baseline_source)
        if not source.is_dir() or _digest(source) != self.settings.baseline_sha256:
            raise ValueError("saved baseline source is absent or has changed")
        if str(source.resolve()).startswith(str(self.campaign.root.resolve())):
            raise ValueError("baseline source must be outside new campaign root")
        _require_own_kernel(source, self.campaign.config.operator)
        cid = self.campaign.submit(source)
        self.data["baseline"] = {
            "candidate": cid,
            "source": str(source.resolve()),
            "sha256": self.settings.baseline_sha256,
            "source_campaign": self.settings.source_campaign,
            "measurement": "fresh full evaluation",
            "measurement_protocol": self._measurement_protocol(),
            "hardware": {
                "soc": self.campaign.config.soc,
                "device": self.campaign.config.device,
                "cann": self.campaign.config.cann_version,
            },
            "metadata": {
                "bench_commit": self.campaign.config.bench_commit,
                "task_hashes": self.campaign.config.task_hashes,
                "ascend910b4_fallback": "910b2",
            },
        }
        self.save_state()
        self.evaluate_candidate(cid)
        return cid

    def best_candidate(self):
        states = (
            ("succeeded",)
            if self.settings.proposal_axes
            else ("succeeded", "pending_confirmation")
        )
        rows = _ranked_candidates(self, states)
        return max(rows, key=lambda c: (c["score"], -c["seq"])) if rows else None

    def is_provisional(self, candidate_id):
        comparison = next(
            (
                t["classification"]
                for t in self.data.get("near_ties", [])
                if t["candidate"] == candidate_id
            ),
            None,
        )
        if comparison is not None:
            return comparison != "confirmed_gain"
        branch = next(
            (
                b
                for b in self.data.get("branches", [])
                if b.get("candidate") == candidate_id
            ),
            None,
        )
        if branch is None:
            return False
        rows = {c["id"]: c for c in self.campaign.candidates()}
        parent, child = rows.get(branch.get("parent")), rows.get(candidate_id)
        return bool(
            parent
            and child
            and parent["score"] is not None
            and child["score"] is not None
            and classify_close(
                [parent["score"]], [child["score"]], self.settings.near_tie_points
            )
            == "unconfirmed_near_tie"
        )

    def retain_candidates(self):
        rows = {c["id"]: c for c in self.campaign.candidates()}
        eligible = sorted(
            (_successful_branches(self, rows)),
            key=lambda b: rows[b["candidate"]]["score"],
            reverse=True,
        )
        retained = {b["candidate"] for b in eligible[: self.settings.pool_size]}
        comparisons = {
            t["candidate"]: t["classification"] for t in self.data.get("near_ties", [])
        }
        for branch in self.data["branches"]:
            if branch.get("candidate") not in rows:
                continue
            row = rows[branch["candidate"]]
            branch.update(
                {
                    "build_and_evaluation": {
                        "state": row["state"],
                        "score": row["score"],
                        "report": row["report"],
                        "error": row["error"],
                        "cycles": row["cycles"],
                    },
                    "decision": "rejected: confirmed regression in paired full evaluations"
                    if comparisons.get(row["id"]) == "confirmed_regression"
                    else "provisional: paired score ranges overlap"
                    if comparisons.get(row["id"]) == "unresolved_variation"
                    else "provisional near tie; not a confirmed gain"
                    if self.is_provisional(row["id"])
                    else "retained by official score"
                    if row["id"] in retained
                    else (
                        "rejected: incomplete or failed full evaluation"
                        if row["score"] is None
                        else "rejected: below pool cutoff"
                    ),
                }
            )
        self.save_state()

    def _pairing_plan(self, parent, candidate, force):
        plan = self.data.get("pairing_plan")
        if plan and plan.get("status") == "active":
            if plan["parent"] != parent["id"] or plan["candidate"] != candidate["id"]:
                raise ValueError("another paired comparison is unfinished")
            return plan
        else:
            p_scores = self._candidate_scores(parent["id"])
            c_scores = self._candidate_scores(candidate["id"])
            if (
                not force
                and classify_close(p_scores, c_scores, self.settings.near_tie_points)
                != "unconfirmed_near_tie"
            ):
                return None
            schedule = []
            for repeat in range(self.settings.max_near_tie_repeats_per_candidate):
                schedule.extend(
                    (candidate["id"], parent["id"])
                    if repeat % 2 == 0
                    else (parent["id"], candidate["id"])
                )
            plan = {
                "parent": parent["id"],
                "candidate": candidate["id"],
                "force": force,
                "schedule": schedule,
                "start_cycles": {
                    parent["id"]: parent["cycles"],
                    candidate["id"]: candidate["cycles"],
                },
                "cursor": 0,
                "status": "active",
            }
            self.data["pairing_plan"] = plan
            self.save_state()
        return plan

    def _advance_pairing(self, plan):
        index = plan["cursor"]
        cid = plan["schedule"][index]
        expected_cycle = plan["start_cycles"][cid] + plan["schedule"][
            : index + 1
        ].count(cid)
        current = next(c for c in self.campaign.candidates() if c["id"] == cid)
        report_path = self.campaign.root / "reports" / f"{cid}-{expected_cycle}.json"
        if current["cycles"] >= expected_cycle and report_path.exists():
            return self._record_pair_measurement(report_path, plan, current)
        if current["state"] not in ("succeeded", "pending_confirmation"):
            self._end_pairing(plan, "failed", "failed_full_case_remeasurement")
            return False
        if current["state"] == "pending_confirmation":
            self._end_pairing(
                plan, "target_pending_confirmation", "target_pending_confirmation"
            )
            return False
        if self.budget_stop_reason() in (
            "elapsed time budget exhausted",
            "cycle budget exhausted",
        ):
            self.data["status"] = "paired comparison paused by evaluation budget"
            self.save_state()
            return False
        if (
            self.campaign.run_next(
                self.evaluation_steps(cid),
                remeasure_for=cid,
                continue_after_target=bool(self.settings.target_ideas),
            )
            != cid
        ):
            raise RuntimeError(
                "exclusive evaluation worker busy during near-tie confirmation"
            )
        return True

    def _classify_pairing(self, plan, parent, candidate):
        p_scores = self._candidate_scores(parent["id"])
        c_scores = self._candidate_scores(candidate["id"])
        classification = (
            (
                "confirmed_gain"
                if min(c_scores) > max(p_scores)
                else "confirmed_regression"
                if max(c_scores) < min(p_scores)
                else "unresolved_variation"
            )
            if plan["force"] and len(p_scores) >= 3 and len(c_scores) >= 3
            else classify_close(p_scores, c_scores, self.settings.near_tie_points)
        )
        self.data.setdefault("near_ties", []).append(
            {
                "parent": parent["id"],
                "candidate": candidate["id"],
                "parent_scores": p_scores,
                "candidate_scores": c_scores,
                "parent_range": max(p_scores) - min(p_scores),
                "candidate_range": max(c_scores) - min(c_scores),
                "classification": classification,
                "forced_exploratory_pairing": plan["force"],
            }
        )
        plan["status"] = "complete"
        self.save_state()

    def _candidate_scores(self, candidate_id):
        return [
            row["official_score"]
            for row in self.data["measurements"]
            if row["candidate"] == candidate_id and row["official_score"] is not None
        ]

    def _end_pairing(self, plan, status, classification):
        self.data.setdefault("near_ties", []).append(
            {
                "parent": plan["parent"],
                "candidate": plan["candidate"],
                "classification": classification,
            }
        )
        plan["status"] = status
        self.save_state()

    def _resume_pairing(self):
        rows = {row["id"]: row for row in self.campaign.candidates()}
        plan = self.data.get("pairing_plan")
        if plan and plan.get("status") == "active":
            self.confirm_near_tie(
                rows[plan["parent"]], rows[plan["candidate"]], force=plan["force"]
            )
            self.retain_candidates()
            return
        for branch in self.data["branches"]:
            cid, pid = branch.get("candidate"), branch.get("parent")
            if _needs_manual_pairing(self, cid, rows, pid):
                self.confirm_near_tie(
                    rows[pid],
                    rows[cid],
                    force=self.settings.search_mode == "exploratory_foundation",
                )
                self.retain_candidates()

    def _measurement(self, row):
        cfg = self.campaign.config
        hardware_path = self.campaign.root / "hardware" / f"{row['id']}.json"
        hardware = (
            json.loads(hardware_path.read_text()) if hardware_path.exists() else {}
        )
        metadata_path = Path(cfg.bench_checkout) / "tasks/metadata/910b2.json"
        return {
            "candidate": row["id"],
            "source_sha256": row["sha256"],
            "report": row["report"],
            "official_score": row["score"],
            "state": row["state"],
            "hardware": {
                "soc": cfg.soc,
                "device": cfg.device,
                "cann": cfg.cann_version,
                "device_name": hardware.get("device_name"),
            },
            "metadata": {
                "bench_commit": cfg.bench_commit,
                "task_hashes": cfg.task_hashes,
                "ascend910b4_fallback": "910b2" if cfg.soc == "ascend910b" else None,
                "910b2_sha256": hashlib.sha256(metadata_path.read_bytes()).hexdigest()
                if metadata_path.exists()
                else None,
            },
        }

    def _record_pair_measurement(self, report_path, plan, current):
        try:
            score = validate_success_report(report_path, self.campaign.config)
        except ValueError:
            self._end_pairing(plan, "failed", "failed_full_case_remeasurement")
            return False
        if not any(m["report"] == str(report_path) for m in self.data["measurements"]):
            measured = self._measurement(
                {
                    **current,
                    "report": str(report_path),
                    "score": score,
                    "state": "succeeded",
                }
            )
            self.data["measurements"].append(measured)
        plan["cursor"] += 1
        self.save_state()
        return True
