# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Production role and CANN Bench adapters behind the CycleSteps contract."""

try:
    import fcntl
except ImportError:
    from .role_prompts import role_prompt as _role_prompt
import hashlib
import json
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

from ._fcntl_compat import campaign_locks, fcntl
from .agent_runner import run_role
from .build_cache import build_packages, cache_key, restore_packages, store_packages
from .operator_identity import operator_source_dir, operator_symbol
from .preflight import make_plan
from .process import DirtyEnvironment, ProcessRunner
from .state import _digest


def _platform_ub_capacity(device_name):
    """Read the exact installed SoC platform record, never an agent estimate."""
    root = Path("/usr/local/Ascend/ascend-toolkit/latest")
    normalized = re.sub(r"[^a-z0-9]", "", device_name.casefold())
    matches = [
        path
        for path in root.glob("*-linux/data/platform_config/*.ini")
        if re.sub(r"[^a-z0-9]", "", path.stem.casefold()) == normalized
    ]
    if len(matches) != 1:
        return None
    content = matches[0].read_text(encoding="utf-8", errors="replace")
    sizes = re.findall(r"^\s*ub_size\s*=\s*(\d+)\s*$", content, re.M | re.I)
    if len(sizes) != 1 or int(sizes[0]) <= 0:
        return None
    platform_bytes = int(sizes[0])
    # Keep allocator/event and target-specific reservations outside the action plan.
    safe_bytes = (platform_bytes * 8 // 10) // 32 * 32
    return {
        "ub_capacity_bytes": safe_bytes,
        "platform_ub_bytes": platform_bytes,
        "reserve_policy": "80_percent_aligned_down_32",
        "platform_file": str(matches[0]),
        "platform_sha256": hashlib.sha256(matches[0].read_bytes()).hexdigest(),
    }


def _build_input_digest(source, *, suffixes=None):
    """Hash candidate files that can affect a build, excluding agent notes."""
    source = Path(source)
    digest = hashlib.sha256()
    notes = {"CONTRACT.md", "IMPLEMENTATION.md", "DIAGNOSIS.md", "handoff.json"}
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError("symlinks are not allowed in candidate source")
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if relative.as_posix() in notes or (
            suffixes is not None and path.suffix not in suffixes
        ):
            continue
        name = relative.as_posix().encode()
        digest.update(len(name).to_bytes(8, "big") + name)
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


class CodexAdapter:
    """Run a CRC role using the campaign's coding agent."""

    def __init__(self, campaign, executable="codex", timeout=1800):
        self.campaign, self.executable, self.timeout = campaign, executable, timeout

    def role(self, name, workspace, extra="", *, timeout_s=None):
        self.campaign.ensure_agent_settings(self.executable)
        prompt = _role_prompt(self.campaign, name, workspace, extra)
        return run_role(
            self.campaign,
            self.executable,
            f"codex_{name}",
            workspace,
            prompt,
            min(self.timeout, timeout_s) if timeout_s is not None else self.timeout,
        )


class BaselineGenerator:
    """Generate a source tree; submission snapshots it before any build."""

    def __init__(self, campaign, codex: CodexAdapter):
        self.campaign, self.codex = campaign, codex

    def generate(self):
        cfg = self.campaign.config
        self.campaign.ensure_agent_settings(self.codex.executable)
        cfg.verify_sources()
        with self.campaign.lock.open("a+b") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX)
            try:
                if self.campaign.active_process() or self.campaign.is_complete():
                    raise RuntimeError(
                        "campaign is complete or requires explicit process recovery"
                    )
                workspace = self.campaign.root / "generation" / "baseline"
                if workspace.exists():
                    raise RuntimeError(
                        "baseline generation already exists; inspect it before retrying"
                    )
                source = self.campaign.agent_settings.scaffold(cfg)
                shutil.copytree(
                    source,
                    workspace,
                    ignore=shutil.ignore_patterns(
                        "build", "dist", "*.so", "__pycache__"
                    ),
                )
                self.codex.role("contract", workspace)
                if not (workspace / "CONTRACT.md").is_file():
                    raise RuntimeError("contract role did not write CONTRACT.md")
                self._implement_initial_plan(workspace)
                try:
                    _validate_generated_source(workspace, source, cfg.operator)
                except ValueError as exc:
                    self.codex.role(
                        "implement",
                        workspace,
                        f"Generated source validation failed for {cfg.operator}: {exc}. "
                        "Implement the configured operator in this workspace, correcting missing files "
                        "or replacing unchanged sample operator code as needed. "
                        "The harness will validate again before submission.",
                    )
                    _validate_generated_source(workspace, source, cfg.operator)
                return self.campaign.submit(workspace)
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def repair_build_failure(self, failed):
        """Make one new candidate from a failed generated baseline and its diagnosis."""
        if not failed["error"] or not failed["error"].startswith("build "):
            raise ValueError("automatic baseline repair requires a build failure")
        diagnosis = self.campaign.root / "diagnosis" / failed["id"] / "DIAGNOSIS.md"
        snapshot = Path(failed["snapshot"])
        if _digest(snapshot) != failed["sha256"]:
            raise ValueError("failed baseline snapshot changed")
        workspace = self.campaign.root / "generation" / "repair" / failed["id"]
        if workspace.exists():
            raise RuntimeError(f"baseline repair workspace already exists: {workspace}")
        shutil.copytree(snapshot, workspace)
        evidence = (
            f"Use the diagnosis at {diagnosis} and the captured build logs."
            if diagnosis.is_file()
            else f"The diagnosis role did not produce a file. Use this build failure and its logs: {failed['error']}."
        )
        self.codex.role(
            "implement",
            workspace,
            f"Repair the failed baseline build in this source copy. The original candidate is immutable. "
            f"{evidence} "
            "Change only the source needed to fix the build; preserve the operator contract. "
            "The harness will submit and evaluate this copy after your edits.",
        )
        _require_own_kernel(workspace, self.campaign.config.operator)
        if _build_input_digest(workspace) == _build_input_digest(snapshot):
            raise RuntimeError("baseline repair left build inputs unchanged")
        return self.campaign.submit(workspace)

    def _implement_initial_plan(self, workspace):
        from .initial_plan import plan_initial_operator

        plan, plan_sha256 = plan_initial_operator(self.campaign, workspace)
        plan_extra = (
            f"\n\nInitial operator architecture plan generated by deterministic cost model:\n"
            f"File: {workspace / 'initial_operator_plan.json'} (SHA256: {plan_sha256})\n"
            f"Selected algorithm: {plan['chosen_plan']['algorithm']}\n"
            f"Host tiling tile size: {plan['chosen_plan']['host_tiling']['tile_size']}\n"
            f"Kernel buffering: {plan['chosen_plan']['kernel_dataflow']['buffering']} "
            f"(inQueue: {plan['chosen_plan']['kernel_dataflow']['in_queue_depth']}, "
            f"outQueue: {plan['chosen_plan']['kernel_dataflow']['out_queue_depth']})\n"
            f"Tail handling strategy: {plan['chosen_plan']['tail_strategy']}\n"
            "Implement the operator source adhering strictly to this architectural plan."
        )
        self.codex.role("implement", workspace, plan_extra)


def _require_own_kernel(source, operator):
    op = operator_symbol(operator)
    op_root = operator_source_dir(source, operator)
    if not op_root.is_dir():
        raise ValueError(f"candidate lacks its own {op} kernel")
    kernel = [
        p
        for p in op_root.glob("op_kernel/**/*")
        if p.is_file() and p.suffix in (".cpp", ".h", ".asc")
    ]
    if not kernel or not any("kernel" in p.name or p.suffix == ".asc" for p in kernel):
        raise ValueError("candidate lacks device kernel source")
    registered = [(op_root / part).exists() for part in ("op_host", "op_api")]
    plugin = any((op_root / "op_plugin").rglob("*.cpp"))
    if (
        all(registered)
        and plugin
        and all(any((op_root / part).rglob("*.cpp")) for part in ("op_host", "op_api"))
    ):
        return "aclnn"
    if (
        not any(registered)
        and plugin
        and all(
            (source / path).is_file()
            for path in ("build.sh", "setup.py", "cann_bench/__init__.py")
        )
    ):
        return "direct-launch"
    raise ValueError(
        "candidate lacks a complete direct-launch wheel or ACLNN host, API, and plugin source"
    )


def _validate_generated_source(
    workspace, scaffold, operator, *, preserve_layout=False, dsl="ascend-c"
):
    if operator is None:
        from .realization import source_hashes

        baseline = source_hashes(scaffold, None, dsl=dsl)
        if source_hashes(workspace, None, dsl=dsl) == baseline:
            raise ValueError("standalone candidate has unchanged computational source")
        return
    kind = _require_own_kernel(workspace, operator)
    original = operator_source_dir(scaffold, operator)
    source_suffixes = {".cpp", ".cc", ".c", ".h", ".hpp", ".asc", ".cuh"}
    if original.is_dir():
        if preserve_layout and kind != _require_own_kernel(scaffold, operator):
            raise ValueError("candidate changed the baseline's build layout")
        generated_code = _build_input_digest(
            operator_source_dir(workspace, operator), suffixes=source_suffixes
        )
        scaffold_code = _build_input_digest(original, suffixes=source_suffixes)
        if generated_code == scaffold_code:
            raise ValueError(
                f"generated {operator} operator source is unchanged from scaffold"
            )


def _final_reports(found):
    items = []
    for path in found:
        if json.loads(path.read_text(encoding="utf-8")).get("result_stage") != "final":
            continue
        items.append(path)
    return items


def _matches_preflight_result(result, plan, actual, expected):
    if (
        result.get("source_sha256") != plan["source_sha256"]
        or result.get("extension_sha256") != plan["extension_sha256"]
    ):
        return False
    return (
        actual == expected
        and result.get("passed") is True
        and all((case.get("passed") is True for case in result["cases"]))
    )


class CannBenchSteps:
    def __init__(
        self,
        campaign,
        candidate_id,
        *,
        bench_executable=None,
        python=sys.executable,
        build_timeout=3600,
        install_timeout=600,
        eval_timeout=7200,
        runtime_preflight=True,
        codex_executable="codex",
    ):
        self.campaign, self.candidate_id = campaign, candidate_id
        self.bench_executable = bench_executable or str(
            Path(campaign.config.bench_checkout) / "scripts/run_evaluation.sh"
        )
        self.python = python
        self.timeouts = (build_timeout, install_timeout, eval_timeout)
        self.runtime_preflight = runtime_preflight
        self.codex_executable = codex_executable
        self.runner = ProcessRunner(campaign, candidate_id)
        self.work = campaign.root / "work" / candidate_id
        self.deadline = None
        self.auto_diagnose = True
        self.preflight_max_elements = 0
        self.preflight_max_cases = 6

    def precheck(self, source):
        """Compile and smoke-test a mutable proposal before it consumes a candidate ID."""
        with campaign_locks(self.campaign):
            if self.campaign.host_marker.exists() or self.campaign.active_process():
                raise DirtyEnvironment("another campaign process requires recovery")
            pinned = _digest(source)
            pending_cache = self._build(source, pinned)
            self.install(source)
            if (
                self.preflight_max_elements
                and _require_own_kernel(source, self.campaign.config.operator)
                == "aclnn"
            ):
                self.verify_acl_nn_accuracy(source)
            if _digest(source) != pinned:
                raise ValueError("proposal source changed during precheck")
            if pending_cache:
                store_packages(*pending_cache)

    def build(self, snapshot):
        pending_cache = self._build(snapshot, _digest(snapshot))
        if pending_cache:
            store_packages(*pending_cache)

    def install(self, snapshot):
        dist = self.work / "dist"
        wheel_only = (
            _require_own_kernel(snapshot, self.campaign.config.operator)
            == "direct-launch"
        )
        *run_packages, wheel = build_packages(dist, wheel_only=wheel_only)
        for run_pkg in run_packages:
            self.runner.run(
                "install_run",
                [str(run_pkg), "--quiet"],
                self.work,
                self._timeout(self.timeouts[1]),
            )
        self.runner.run(
            "install_wheel",
            [
                self.python,
                "-m",
                "pip",
                "install",
                "--force-reinstall",
                "--no-deps",
                str(wheel),
            ],
            self.work,
            self._timeout(self.timeouts[1]),
        )

    def evaluate(self, snapshot, report_path):
        if (
            self.preflight_max_elements
            and _require_own_kernel(snapshot, self.campaign.config.operator) == "aclnn"
        ):
            self.verify_acl_nn_accuracy(snapshot)
        reports = self.campaign.root / "bench_reports" / self.candidate_id
        if reports.exists():
            shutil.rmtree(reports)
        reports.mkdir(parents=True)
        cfg = self.campaign.config
        cmd = [
            self.bench_executable,
            "--task-dir",
            f"tasks/{cfg.rel_path}",
            "--operator",
            cfg.operator,
            "--device-id",
            cfg.device,
            "--reports-dir",
            str(reports),
            "--eval-seed",
            "0",
        ]
        if (
            self.campaign.runtime_config
            and not self.campaign.runtime_config.perf_batch_cases
        ):
            cmd.append("--no-perf-batch-cases")
        self.runner.run(
            "evaluation", cmd, Path(cfg.bench_checkout), self._timeout(self.timeouts[2])
        )
        found = sorted(reports.glob("*.json"))
        if len(found) == 1:
            selected = found[0]
        else:
            finals = _final_reports(found)
            if len(finals) != 1:
                raise RuntimeError(
                    f"expected exactly one final CANN Bench JSON report, found {len(finals)} among {len(found)}"
                )
            selected = finals[0]
            if (
                json.loads(selected.read_text(encoding="utf-8")).get(
                    "contains_performance"
                )
                is not True
            ):
                raise RuntimeError("final CANN Bench report has no performance results")
        shutil.copy2(selected, report_path)

    def diagnose(self, snapshot, reason):
        # Diagnostic role is read-only for source; keep its output outside snapshot.
        if not self.auto_diagnose:
            return
        if self.deadline is not None and self.deadline <= time.time():
            return
        contract = Path(snapshot) / "CONTRACT.md"
        if not contract.is_file():
            return
        workspace = self.campaign.root / "diagnosis" / self.candidate_id
        workspace.mkdir(parents=True, exist_ok=True)
        shutil.copy2(contract, workspace / "CONTRACT.md")
        CodexAdapter(self.campaign, self.codex_executable).role(
            "diagnose",
            workspace,
            f"Failure: {reason}. Logs: {self.campaign.root}/commands. Candidate: {snapshot}.",
            timeout_s=self.deadline - time.time()
            if self.deadline is not None
            else None,
        )

    def verify_acl_nn_accuracy(self, snapshot):
        """Direct installed ACLNN accuracy smoke before the official full suite."""
        cfg = self.campaign.config
        folder = self.campaign.root / "preflight" / self.candidate_id
        folder.mkdir(parents=True, exist_ok=True)
        plan_path, result_path = folder / "plan.json", folder / "result.json"
        plan = make_plan(
            cfg,
            _digest(snapshot),
            self.preflight_max_elements,
            self.preflight_max_cases,
        )
        if plan["status"] == "skipped":
            plan_path.write_text(json.dumps(plan, indent=2, allow_nan=False))
            result_path.write_text(
                json.dumps(
                    {
                        "status": "skipped",
                        "reason": plan["reason"],
                        "unsupported_case_ids": plan["unsupported_case_ids"],
                        "source_sha256": plan["source_sha256"],
                    },
                    indent=2,
                )
            )
            return
        self._pin_wheel_extension(plan)
        plan_path.write_text(json.dumps(plan, indent=2, allow_nan=False))
        result_path.unlink(missing_ok=True)
        cmd = [
            self.python,
            str(Path(__file__).with_name("preflight.py")),
            "--plan",
            str(plan_path),
            "--result",
            str(result_path),
            "--bench-root",
            cfg.bench_checkout,
            "--device-id",
            cfg.device,
        ]
        self.runner.run("aclnn_preflight", cmd, self.campaign.root, self._timeout(900))
        if not result_path.is_file():
            raise RuntimeError("ACLNN preflight did not write a result")
        result = json.loads(result_path.read_text())
        expected = [case["case_id"] for case in plan["cases"]]
        actual = [case.get("case_id") for case in result.get("cases", [])]
        if not _matches_preflight_result(result, plan, actual, expected):
            raise RuntimeError(
                "ACLNN preflight failed or returned an incomplete case set"
            )

    def _timeout(self, configured):
        if self.deadline is None:
            return configured
        remaining = self.deadline - time.time()
        if remaining <= 0:
            raise TimeoutError("search elapsed time budget exhausted")
        return min(configured, remaining)

    def _build(self, snapshot, source_sha256):
        wheel_only = (
            _require_own_kernel(snapshot, self.campaign.config.operator)
            == "direct-launch"
        )
        if self.runtime_preflight:
            self._verify_runtime()
        if self.work.exists():
            shutil.rmtree(self.work)
        shutil.copytree(snapshot, self.work)
        (self.work / "SOURCE_SHA256").write_text(source_sha256)
        cfg = self.campaign.config
        command = ["bash", "build.sh", f"--soc={cfg.soc}"]
        key = cache_key(source_sha256, cfg.soc, cfg.cann_version, self.python, command)
        entry = self.campaign.root / "build_cache" / key
        dist = self.work / "dist"
        if restore_packages(entry, dist, wheel_only=wheel_only):
            return None
        self.runner.run("build", command, self.work, self._timeout(self.timeouts[0]))
        try:
            return entry, build_packages(dist, wheel_only=wheel_only)
        except ValueError as exc:
            raise RuntimeError(
                f"build did not produce the required packages: {exc}"
            ) from exc

    def _verify_runtime(self):
        cfg = self.campaign.config
        info = Path(
            "/usr/local/Ascend/ascend-toolkit/latest/compiler/version.info"
        ).read_text()
        if f"Version={cfg.cann_version}" not in info.splitlines():
            raise ValueError(
                "installed CANN compiler version differs from campaign pin"
            )
        cmd = [
            self.python,
            "-c",
            'import torch, torch_npu; print(torch.npu.get_device_name(int(__import__("sys").argv[1])))',
            cfg.device,
        ]
        log = self.runner.run(
            "device_identity", cmd, self.campaign.root, self._timeout(60)
        )
        name = (log / "stdout.log").read_text().strip()
        hardware_dir = self.campaign.root / "hardware"
        hardware_dir.mkdir(exist_ok=True)
        (hardware_dir / f"{self.candidate_id}.json").write_text(
            json.dumps(
                {
                    "device_name": name,
                    "soc": cfg.soc,
                    "device_id": cfg.device,
                    "cann_version": cfg.cann_version,
                    "platform_ub": _platform_ub_capacity(name),
                }
            )
        )
        prefixes = {
            "ascend910b": "Ascend910B",
            "ascend910_93": "Ascend910_93",
            "ascend950": "Ascend950",
        }
        if cfg.soc not in prefixes or not name.startswith(prefixes[cfg.soc]):
            raise ValueError(f"device SoC {name!r} does not match {cfg.soc}")

    def _pin_wheel_extension(self, plan):
        wheels = list((self.work / "dist").glob("*.whl"))
        if len(wheels) != 1:
            raise RuntimeError(
                "ACLNN preflight requires exactly one built candidate wheel"
            )
        with zipfile.ZipFile(wheels[0]) as archive:
            extensions = [
                name
                for name in archive.namelist()
                if name.startswith("cann_bench/_C") and name.endswith(".so")
            ]
            if len(extensions) != 1:
                raise RuntimeError(
                    "candidate wheel must contain one cann_bench/_C extension"
                )
            plan["extension_sha256"] = hashlib.sha256(
                archive.read(extensions[0])
            ).hexdigest()
