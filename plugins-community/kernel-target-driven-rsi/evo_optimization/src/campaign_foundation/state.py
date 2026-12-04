# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Durable candidate queue and exclusive full-cycle worker ownership."""

from contextlib import contextmanager
from datetime import datetime, timezone

try:
    import fcntl
except ImportError:
    from ._fcntl_compat import fcntl, try_campaign_locks
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import uuid
from typing import Protocol

from .config import CampaignConfig, StandaloneConfig
from .report import validate_success_report
from .process import DirtyEnvironment, recover_process
from .agent_runner import AgentBackend, run_role
from .agent_settings import AgentSettings, DEFAULT_SETTINGS, ROLE_NAMES
from .runtime_config import RuntimeConfig


def _now():
    return datetime.now(timezone.utc).isoformat()


def _digest(root: Path) -> str:
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("symlinks are not allowed in candidate snapshots")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix().encode()
        h.update(len(relative).to_bytes(8, "big") + relative)
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
    return h.hexdigest()


class CycleSteps(Protocol):
    """Build, install, and evaluate one immutable candidate snapshot."""

    def build(self, snapshot: Path) -> None:
        """Build the candidate snapshot."""

    def install(self, snapshot: Path) -> None:
        """Install the candidate snapshot."""

    def evaluate(self, snapshot: Path, report_path: Path) -> None:
        """Evaluate the installed candidate and write its report."""


def _result_summary(result):
    entries = {}
    for key in ("status", "stop_reason", "candidate", "target_achieved"):
        if key not in result:
            continue
        entries[key] = result[key]
    return entries


def _should_complete_campaign(
    campaign, score, confirmation_for, require_confirmation, continue_after_target
):
    if not score >= campaign.config.target_score:
        return False
    return bool(
        (confirmation_for or not require_confirmation) and (not continue_after_target)
    )


def _select_cycle_candidate(remeasure_for, conn, confirmation_for):
    if remeasure_for:
        row = conn.execute(
            "SELECT * FROM candidates WHERE id=? AND state='succeeded'",
            (remeasure_for,),
        ).fetchone()
    elif confirmation_for:
        row = conn.execute(
            "SELECT * FROM candidates WHERE id=? AND state='pending_confirmation'",
            (confirmation_for,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM candidates WHERE state='queued' ORDER BY seq LIMIT 1"
        ).fetchone()
    return row


def _verify_runtime_config(runtime_config, conn):
    runtime_signature = json.dumps(runtime_config.__dict__, sort_keys=True)
    old_runtime = conn.execute(
        "SELECT value FROM meta WHERE key='runtime_config'"
    ).fetchone()
    if (
        old_runtime
        and RuntimeConfig(**json.loads(old_runtime[0])).__dict__
        != runtime_config.__dict__
    ):
        raise ValueError(
            "runtime config differs from persistent state; use a new campaign root"
        )
    conn.execute(
        "INSERT OR IGNORE INTO meta VALUES('runtime_config', ?)",
        (runtime_signature,),
    )


class Campaign:
    def __init__(
        self,
        root: Path,
        config: CampaignConfig | StandaloneConfig,
        agent_settings_path=None,
        runtime_config: RuntimeConfig | None = None,
        *,
        agent_backend: AgentBackend | None = None,
    ):
        # Build/install commands execute from work subdirectories; keep every
        # package and report path absolute even when the caller supplies a
        # relative campaign root.
        self.root = Path(root).resolve()
        self.config = config
        self.runtime_config = runtime_config
        self.agent_backend = agent_backend
        self._settings_verified = False
        self._pin_runtime_settings(runtime_config, agent_settings_path)
        settings_snapshot = self._pin_agent_settings(
            config, agent_settings_path, runtime_config
        )
        (self.root / "snapshots").mkdir(exist_ok=True)
        (self.root / "reports").mkdir(exist_ok=True)
        (self.root / "commands").mkdir(exist_ok=True)
        self.db = self.root / "state.sqlite3"
        self.lock = self.root / "cycle.lock"
        tmp_dir = Path("/tmp") if Path("/tmp").is_dir() else Path(tempfile.gettempdir())
        self.host_lock = tmp_dir / "campaign_foundation-cannbench.lock"
        self.host_marker = tmp_dir / "campaign_foundation-cannbench.json"
        self._initialize_database(config, runtime_config, settings_snapshot)
        self.write_status()

    @staticmethod
    def _event(conn, candidate_id, kind, detail):
        conn.execute(
            "INSERT INTO events(at,candidate_id,kind,detail) VALUES(?,?,?,?)",
            (_now(), candidate_id, kind, detail),
        )

    def write_status(self):
        """Publish a readable status snapshot in the campaign working directory."""
        path = self.root / "status.json"
        with (self.root / "status.lock").open("a+b") as status_lock:
            fcntl.flock(status_lock, fcntl.LOCK_EX)
            try:
                status = {
                    "campaign_id": self.config.campaign_id,
                    "operator": self.config.operator,
                    "target_result": (
                        self.agent_settings.target_result(self.config)
                        if self.agent_settings
                        else {
                            "metric": "official_score",
                            "minimum": self.config.target_score,
                            "require_all_open_cases": True,
                        }
                    ),
                    "agent_settings": "ready" if self.agent_settings else "pending",
                    "complete": self.is_complete(),
                    "active_process": self.active_process(),
                    "candidates": self.candidates(),
                }
                publication = self.root / "optimization-result.json"
                if publication.is_file():
                    result = json.loads(publication.read_text(encoding="utf-8"))
                    status["optimization"] = _result_summary(result)
                    status["complete"] = (
                        result.get("status") == "succeeded" or status["complete"]
                    )
                temporary = self.root / f".status.{uuid.uuid4().hex}.tmp"
                temporary.write_text(
                    json.dumps(status, indent=2, sort_keys=True), encoding="utf-8"
                )
                temporary.replace(path)
            finally:
                fcntl.flock(status_lock, fcntl.LOCK_UN)
        return path

    def ensure_agent_settings(self, executable="codex", generator=None):
        """Have a setup agent create and validate the per-run role map once."""
        if self.runtime_config is None:
            return self.agent_settings
        if self._settings_verified:
            return self.agent_settings
        self.config.verify_sources()
        reference_root = Path(self.runtime_config.code_reference_directory).resolve(
            strict=True
        )
        if not reference_root.is_dir():
            raise ValueError("code_reference_directory must be a directory")
        ideas = (Path(__file__).resolve().parents[3] / "ideas").resolve(strict=True)
        if not ideas.is_dir():
            raise ValueError("universal ideas directory is unavailable")
        settings_path = self.root / "agent_settings.json"
        task = (
            Path(self.config.bench_checkout) / "tasks" / self.config.rel_path
        ).resolve()
        with (self.root / "agent_settings.lock").open("a+b") as settings_lock:
            fcntl.flock(settings_lock, fcntl.LOCK_EX)
            try:
                pending = None
                if not settings_path.exists():
                    pending = self._generate_settings_file(
                        task, reference_root, ideas, generator, executable
                    )
                generated = AgentSettings.load(pending or settings_path)
                self._validate_generated_settings(
                    generated, ideas, reference_root, task
                )
                if pending:
                    pending.replace(settings_path)
                self._pin_generated_settings_hash(settings_path)
                self.write_status()
                return self.agent_settings
            finally:
                fcntl.flock(settings_lock, fcntl.LOCK_UN)

    def submit(self, source: Path) -> str:
        source = Path(source)
        if not source.is_dir():
            raise ValueError("candidate source must be a directory")
        if (
            source.resolve() == self.root.resolve()
            or source.resolve() in self.root.resolve().parents
        ):
            raise ValueError("candidate source cannot contain campaign state")
        candidate_id = uuid.uuid4().hex
        target = self.root / "snapshots" / candidate_id
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            seq = conn.execute("SELECT COUNT(*) FROM candidates").fetchone()[0] + 1
            if seq > self.config.max_candidates:
                conn.execute("ROLLBACK")
                raise RuntimeError("candidate budget exhausted")
            try:
                _digest(source)
                shutil.copytree(source, target)
                digest = _digest(target)
                conn.execute(
                    "INSERT INTO candidates(id,seq,snapshot,sha256,state,stage,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (
                        candidate_id,
                        seq,
                        str(target),
                        digest,
                        "queued",
                        "queued",
                        _now(),
                    ),
                )
                self._event(conn, candidate_id, "decision", "submitted")
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                shutil.rmtree(target, ignore_errors=True)
                raise
        self.write_status()
        return candidate_id

    def retry(self, candidate_id: str) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT state FROM candidates WHERE id=?", (candidate_id,)
            ).fetchone()
            if not row or row["state"] not in ("failed", "interrupted"):
                conn.execute("ROLLBACK")
                raise ValueError("candidate is not retryable")
            conn.execute(
                "UPDATE candidates SET state='queued',stage='queued',error=NULL WHERE id=?",
                (candidate_id,),
            )
            self._event(conn, candidate_id, "decision", "retry queued")
            conn.execute("COMMIT")
        self.write_status()

    def candidates(self):
        with self._connect() as conn:
            return [
                dict(row)
                for row in conn.execute("SELECT * FROM candidates ORDER BY seq")
            ]

    def events(self):
        with self._connect() as conn:
            return [
                dict(row) for row in conn.execute("SELECT * FROM events ORDER BY id")
            ]

    def active_process(self):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT identity FROM active_process WHERE singleton=1"
            ).fetchone()
            return json.loads(row[0]) if row else None

    def recover_process(self, *, confirm_external_children_stopped=False):
        """Explicit recovery after worker death and operator inspection."""
        if not confirm_external_children_stopped:
            raise DirtyEnvironment(
                "confirm escaped children are stopped before explicit recovery"
            )
        with (
            self.host_lock.open("a+b") as host_file,
            self.lock.open("a+b") as lock_file,
        ):
            fcntl.flock(host_file, fcntl.LOCK_EX)
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                result = recover_process(self)
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    self._recover(conn)
                    self._event(
                        conn, None, "recovery", "explicit process recovery completed"
                    )
                    conn.execute("COMMIT")
                self.write_status()
                return result
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
                fcntl.flock(host_file, fcntl.LOCK_UN)

    def is_complete(self):
        with self._connect() as conn:
            return (
                conn.execute("SELECT value FROM meta WHERE key='complete'").fetchone()
                is not None
            )

    def restore_install(self, candidate_id: str, steps: CycleSteps) -> bool:
        """Install a previously passing snapshot without changing its score or cycle count."""
        with try_campaign_locks(self) as acquired:
            if not acquired:
                return False
            if self.host_marker.exists() or self.active_process():
                raise DirtyEnvironment(
                    "active process requires explicit recovery before restore"
                )
            self.config.verify_sources()
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM candidates WHERE id=? AND state='succeeded'",
                    (candidate_id,),
                ).fetchone()
            if row is None or not row["report"]:
                raise ValueError(
                    "restore requires a passing candidate with an official report"
                )
            snapshot = Path(row["snapshot"])
            if _digest(snapshot) != row["sha256"]:
                raise ValueError("candidate snapshot changed")
            score = validate_success_report(Path(row["report"]), self.config)
            if abs(score - row["score"]) > 1e-9:
                raise ValueError("saved report score differs from campaign state")
            try:
                steps.build(snapshot)
                steps.install(snapshot)
            except Exception as exc:
                with self._connect() as conn:
                    self._event(conn, candidate_id, "restore", f"failed: {exc}")
                raise
            with self._connect() as conn:
                self._event(
                    conn,
                    candidate_id,
                    "restore",
                    f"installed passing snapshot sha256={row['sha256']}; official score unchanged",
                )
            return True

    def run_next(
        self,
        steps: CycleSteps,
        *,
        require_confirmation=True,
        confirmation_for=None,
        remeasure_for=None,
        continue_after_target=False,
        after_success=None,
    ) -> str | None:
        """Run one queued candidate; return its ID, or None if busy/empty.

        flock is held from recovery and dequeue through the final result commit.
        A crashed worker releases it; the next worker marks its run interrupted.
        after_success runs with the passing candidate still installed and both locks held.
        """
        acquired = False
        try:
            with try_campaign_locks(self) as acquired:
                if not acquired:
                    return None
                self._check_host_state()
                if self.is_complete():
                    return None
                self.config.verify_sources()
                row, runnable = self._reserve_cycle(confirmation_for, remeasure_for)
                if row is None:
                    return None
                candidate_id = row["id"]
                if not runnable:
                    return candidate_id
                return self._execute_reserved_cycle(
                    row,
                    steps,
                    require_confirmation,
                    remeasure_for,
                    confirmation_for,
                    continue_after_target,
                    after_success,
                )
        finally:
            if acquired:
                self.write_status()

    def finish_target_search(self, candidate_id):
        """Publish a confirmed search winner after its requested ideas are tried."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM candidates WHERE id=? AND state='succeeded'",
                (candidate_id,),
            ).fetchone()
            if (
                row is None
                or row["score"] < self.config.target_score
                or not row["report"]
            ):
                raise ValueError("target winner must have a passing full evaluation")
            score = validate_success_report(Path(row["report"]), self.config)
            if abs(score - row["score"]) > 1e-9:
                raise ValueError("target winner report differs from campaign state")
            conn.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('complete',?)",
                (candidate_id,),
            )
            self._event(
                conn,
                candidate_id,
                "decision",
                f"idea goal completed; best official score={score}",
            )
        self.write_status()

    def record_event(self, candidate_id, kind, detail):
        with self._connect() as conn:
            self._event(conn, candidate_id, kind, detail)

    def register_process(self, identity):
        if not identity["stage"].startswith("codex_"):
            if self.host_marker.exists():
                raise DirtyEnvironment(
                    "host installation marker requires explicit recovery"
                )
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO active_process(singleton,identity) VALUES(1,?)",
                (json.dumps(identity),),
            )
            self._event(
                conn,
                identity["candidate_id"],
                "process",
                f"started {identity['stage']} pid={identity['pid']} pgid={identity['pgid']}",
            )
        if not identity["stage"].startswith("codex_"):
            self.host_marker.write_text(
                json.dumps({**identity, "campaign_root": str(self.root.resolve())})
            )
        self.write_status()

    def clear_process(self, run_id):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT identity FROM active_process WHERE singleton=1"
            ).fetchone()
            identity = json.loads(row[0]) if row else None
            if not identity or identity["run_id"] != run_id:
                raise DirtyEnvironment("active process marker changed")
        if not identity["stage"].startswith("codex_") and self.host_marker.exists():
            marker = json.loads(self.host_marker.read_text())
            if marker["run_id"] != run_id or marker["campaign_root"] != str(
                self.root.resolve()
            ):
                raise DirtyEnvironment("host process marker changed")
            self.host_marker.unlink()
        with self._connect() as conn:
            conn.execute("DELETE FROM active_process WHERE singleton=1")
            self._event(conn, None, "process", f"stopped {run_id}")
        self.write_status()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
        finally:
            conn.close()

    def _recover(self, conn):
        rows = conn.execute(
            "SELECT id FROM candidates WHERE state='running'"
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE candidates SET state='interrupted',stage='interrupted',"
                "error='worker exited during cycle' WHERE id=?",
                (row["id"],),
            )
            self._event(conn, row["id"], "result", "interrupted after worker exit")

    def _stage(self, candidate_id: str, stage: str):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE candidates SET stage=? WHERE id=?", (stage, candidate_id)
            )
            self._event(conn, candidate_id, "decision", f"stage {stage}")
            conn.execute("COMMIT")
        self.write_status()

    def _reserve_cycle(self, confirmation_for, remeasure_for):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._recover(conn)
            if (
                self.runtime_config
                and conn.execute(
                    "SELECT COALESCE(SUM(cycles),0) FROM candidates"
                ).fetchone()[0]
                >= self.config.max_cycles
            ):
                conn.execute("COMMIT")
                return None, False
            if confirmation_for and remeasure_for:
                raise ValueError("choose one confirmation mode")
            row = _select_cycle_candidate(remeasure_for, conn, confirmation_for)
            if row is None:
                conn.execute("COMMIT")
                return None, False
            candidate_id = row["id"]
            if row["cycles"] >= self.config.max_cycles:
                conn.execute(
                    (
                        "UPDATE candidates SET state='failed',stage='budget',error='cycle "
                        "budget exhausted' WHERE id=?"
                    ),
                    (candidate_id,),
                )
                self._event(conn, candidate_id, "result", "cycle budget exhausted")
                conn.execute("COMMIT")
                return row, False
            conn.execute(
                "UPDATE candidates SET state='running',stage='build',cycles=cycles+1 WHERE id=?",
                (candidate_id,),
            )
            self._event(
                conn,
                candidate_id,
                "decision",
                "remeasurement started" if remeasure_for else "cycle started",
            )
            conn.execute("COMMIT")
        return row, True

    def _pin_runtime_settings(self, runtime_config, agent_settings_path):
        if runtime_config and agent_settings_path:
            raise ValueError(
                "runtime config generates agent settings; do not supply --agent-settings"
            )
        self.root.mkdir(parents=True, exist_ok=True)
        if runtime_config is None and (self.root / "runtime_config.json").exists():
            raise ValueError(
                "this working directory requires its pinned runtime config"
            )
        if runtime_config:
            runtime_snapshot = self.root / "runtime_config.json"
            runtime_data = runtime_config.__dict__
            if runtime_snapshot.exists():
                saved_runtime = RuntimeConfig(
                    **json.loads(runtime_snapshot.read_text(encoding="utf-8"))
                )
                if saved_runtime.__dict__ != runtime_data:
                    raise ValueError(
                        "runtime config differs from pinned working directory"
                    )
            else:
                runtime_snapshot.write_text(
                    json.dumps(runtime_data, indent=2), encoding="utf-8"
                )

    def _pin_agent_settings(self, config, agent_settings_path, runtime_config):
        settings_snapshot = self.root / "agent_settings.json"
        standalone = isinstance(config, StandaloneConfig)
        default_settings = (
            DEFAULT_SETTINGS.with_name("standalone.agent_settings.json")
            if standalone
            else DEFAULT_SETTINGS
        )
        settings_source = agent_settings_path or (
            settings_snapshot
            if settings_snapshot.exists()
            else None
            if runtime_config
            else default_settings
        )
        self.agent_settings = (
            AgentSettings.load(settings_source, require_scaffold=not standalone)
            if settings_source
            else None
        )
        with (self.root / "agent_settings.lock").open("a+b") as settings_lock:
            fcntl.flock(settings_lock, fcntl.LOCK_EX)
            try:
                self._publish_pinned_settings(settings_snapshot)
            finally:
                fcntl.flock(settings_lock, fcntl.LOCK_UN)

        return settings_snapshot

    def _initialize_database(self, config, runtime_config, settings_snapshot):
        signature = json.dumps(config.__dict__, sort_keys=True)
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS candidates(
                    id TEXT PRIMARY KEY, seq INTEGER UNIQUE NOT NULL,
                    snapshot TEXT NOT NULL, sha256 TEXT NOT NULL,
                    state TEXT NOT NULL, stage TEXT NOT NULL,
                    cycles INTEGER NOT NULL DEFAULT 0, score REAL,
                    report TEXT, error TEXT, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL,
                    candidate_id TEXT, kind TEXT NOT NULL, detail TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS active_process(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), identity TEXT NOT NULL);
            """)
            old = conn.execute("SELECT value FROM meta WHERE key='config'").fetchone()
            if old and old[0] != signature:
                raise ValueError(
                    (
                        "campaign config differs from persistent state; "
                        "stage 1 databases require a new campaign root "
                        "(no in-place migration)"
                    )
                )
            conn.execute("INSERT OR IGNORE INTO meta VALUES('config', ?)", (signature,))
            if runtime_config:
                _verify_runtime_config(runtime_config, conn)
            if runtime_config and settings_snapshot.exists():
                pinned = conn.execute(
                    "SELECT value FROM meta WHERE key='agent_settings_sha256'"
                ).fetchone()
                actual = hashlib.sha256(settings_snapshot.read_bytes()).hexdigest()
                if pinned and pinned[0] != actual:
                    raise ValueError(
                        "generated agent settings changed after publication"
                    )

    def _generate_settings_file(
        self, task, reference_root, ideas, generator, executable
    ):
        pending = self.root / f".agent_settings.{uuid.uuid4().hex}.json"
        roles = ", ".join(ROLE_NAMES)
        prompt = (
            f"Inspect the operator task at {task}, the skill directory "
            f"{self.runtime_config.skills_directory}, and code references at {reference_root}. "
            f"Write exactly one JSON object to {pending}. Do not build or evaluate. "
            "Use keys target_result, baseline_scaffold, ideas_directory, roles. "
            'target_result must contain metric="official_score", '
            'threshold_source="campaign_config.target_score", '
            "require_all_open_cases=true, and a concise description of the desired result. "
            f"The target score is {self.config.target_score} and the full cycle limit is "
            f"{self.config.max_cycles}. Set baseline_scaffold to "
            f"{json.dumps(self.runtime_config.baseline_scaffold)} "
            f'and ideas_directory to "{ideas}". Provide exactly these role keys: {roles}. '
            "For each role provide skills and code_references arrays. Select only relevant "
            f"SKILL.md paths from this allowed list: {json.dumps(self.config.selected_skills)}. "
            "Skill paths are relative to the skill directory. Code references must use "
            "absolute: paths to concrete files inside the configured code reference directory "
            "or task: paths "
            "inside the operator task directory. Each role must include at least one concrete "
            "file from the code reference directory. Assign references and skills according to "
            "the role: contract analyzes semantics, implement writes baseline code, diagnose "
            "examines failures, performance analyzes timing, hypothesis proposes changes, "
            "candidate implements them, diagnosis reviews failures, architecture plans "
            "structural changes, and foundation regenerates the computational path. "
            "Write valid JSON only; do not modify other files."
        )
        if generator is not None:
            generator(prompt, pending)
        else:
            run_role(self, executable, "codex_settings", self.root, prompt, 1800)
        return pending

    def _validate_generated_settings(self, generated, ideas, reference_root, task):
        if set(generated.data["roles"]) != set(ROLE_NAMES):
            raise ValueError("generated agent settings must cover every role")
        if Path(generated.data.get("ideas_directory", "")).resolve() != ideas:
            raise ValueError("generated agent settings have the wrong ideas directory")
        expected_scaffold = AgentSettings.resolve_reference(
            self.runtime_config.baseline_scaffold, self.config
        )
        if generated.scaffold(self.config).resolve() != Path(expected_scaffold):
            raise ValueError(
                "generated scaffold differs from configured baseline scaffold"
            )
        if not generated.scaffold(self.config).is_dir():
            raise ValueError("generated scaffold must be a directory")
        allowed = (reference_root, task)
        for role in ROLE_NAMES:
            resources = generated.resources(role, self.config)
            framework_files = []
            for ref in resources["code_references"]:
                path = Path(ref).resolve()
                if not any(path == root or root in path.parents for root in allowed):
                    raise ValueError(
                        f"{role} code reference is outside configured directories"
                    )
                if reference_root in path.parents and path.is_file():
                    framework_files.append(path)
            if not framework_files:
                raise ValueError(f"{role} requires a concrete framework code reference")

    def _pin_generated_settings_hash(self, settings_path):
        digest = hashlib.sha256(settings_path.read_bytes()).hexdigest()
        with self._connect() as conn:
            pinned = conn.execute(
                "SELECT value FROM meta WHERE key='agent_settings_sha256'"
            ).fetchone()
            if pinned and pinned[0] != digest:
                raise ValueError("generated agent settings changed after publication")
            conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('agent_settings_sha256',?)",
                (digest,),
            )
        self.agent_settings = AgentSettings.load(settings_path)
        self._settings_verified = True

    def _execute_cycle(self, snapshot, row, steps, candidate_id, report):
        if _digest(snapshot) != row["sha256"]:
            raise ValueError("candidate snapshot changed")
        steps.build(snapshot)
        self._stage(candidate_id, "installation")
        steps.install(snapshot)
        self._stage(candidate_id, "evaluation")
        report.unlink(missing_ok=True)
        steps.evaluate(snapshot, report)
        score = validate_success_report(report, self.config)
        if _digest(snapshot) != row["sha256"]:
            raise ValueError("candidate snapshot changed during cycle")
        return score

    def _record_failed_cycle(self, steps, snapshot, candidate_id, report, exc):
        if hasattr(steps, "diagnose") and not self.active_process():
            try:
                steps.diagnose(snapshot, str(exc))
            except Exception as diagnosis_exc:
                with self._connect() as conn:
                    self._event(
                        conn,
                        candidate_id,
                        "diagnosis",
                        f"failed: {diagnosis_exc}",
                    )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                (
                    "UPDATE candidates SET state='failed',stage='failed',score=NULL,error=?,report=? "
                    "WHERE id=?"
                ),
                (
                    str(exc),
                    str(report) if report.exists() else None,
                    candidate_id,
                ),
            )
            self._event(conn, candidate_id, "result", f"failed: {exc}")
            conn.execute("COMMIT")

    def _record_successful_cycle(
        self,
        require_confirmation,
        remeasure_for,
        confirmation_for,
        score,
        report,
        candidate_id,
        continue_after_target,
    ):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            result_state = (
                "pending_confirmation"
                if require_confirmation
                and not (remeasure_for or confirmation_for)
                and score >= self.config.target_score
                else "succeeded"
            )
            conn.execute(
                "UPDATE candidates SET state=?,stage=?,score=?,report=? WHERE id=?",
                (
                    result_state,
                    "confirmation"
                    if result_state == "pending_confirmation"
                    else "complete",
                    score,
                    str(report),
                    candidate_id,
                ),
            )
            self._event(conn, candidate_id, "result", f"succeeded: score={score}")
            conn.execute(
                "INSERT OR IGNORE INTO meta(key,value) VALUES('baseline',?)",
                (candidate_id,),
            )
            if _should_complete_campaign(
                self,
                score,
                confirmation_for,
                require_confirmation,
                continue_after_target,
            ):
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key,value) VALUES('complete',?)",
                    (candidate_id,),
                )
                self._event(
                    conn,
                    candidate_id,
                    "decision",
                    f"target_score reached: {score} >= {self.config.target_score}",
                )
            conn.execute("COMMIT")
        return result_state

    def _publish_pinned_settings(self, settings_snapshot):
        if settings_snapshot.exists():
            if (
                json.loads(settings_snapshot.read_text(encoding="utf-8"))
                != self.agent_settings.data
            ):
                raise ValueError(
                    "agent settings differ from pinned working directory; use a new campaign root"
                )
        elif self.agent_settings is not None:
            temporary = self.root / f".agent_settings.{uuid.uuid4().hex}.tmp"
            temporary.write_text(
                json.dumps(self.agent_settings.data, indent=2), encoding="utf-8"
            )
            temporary.replace(settings_snapshot)

    def _check_host_state(self):
        if self.host_marker.exists():
            raise DirtyEnvironment(
                "host installation marker requires explicit recovery by owning campaign"
            )
        if self.active_process():
            raise DirtyEnvironment(
                "previous process tree is unconfirmed; run explicit recover-process before another cycle"
            )

    def _execute_reserved_cycle(
        self,
        row,
        steps,
        require_confirmation,
        remeasure_for,
        confirmation_for,
        continue_after_target,
        after_success,
    ):
        candidate_id = row["id"]
        snapshot = Path(row["snapshot"])
        report = self.root / "reports" / f"{candidate_id}-{row['cycles'] + 1}.json"
        try:
            score = self._execute_cycle(snapshot, row, steps, candidate_id, report)
        except Exception as exc:
            self._record_failed_cycle(steps, snapshot, candidate_id, report, exc)
        else:
            result_state = self._record_successful_cycle(
                require_confirmation,
                remeasure_for,
                confirmation_for,
                score,
                report,
                candidate_id,
                continue_after_target,
            )
            if result_state == "succeeded" and after_success is not None:
                after_success(candidate_id)
        return candidate_id
