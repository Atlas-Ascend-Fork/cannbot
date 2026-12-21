# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Tests for the mechanical git workspace operations used by the run workflow."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "ops-perf-optimize-workflow"
    / "scripts"
    / "git_workspace.py"
)
sys.path.insert(0, str(SCRIPT.parent))
from prepare_case_sets import _baseline_inputs

SPEC = importlib.util.spec_from_file_location("git_workspace", SCRIPT)
assert SPEC and SPEC.loader
WORKSPACE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WORKSPACE)


def write(root: Path, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ("git", "-C", str(repo), *args),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "tester")
    git(root, "config", "user.email", "tester@example.com")
    write(root, "op_kernel/kernel.cpp", "int main() { return 0; }\n")
    write(root, "op_host/tiling.cpp", "void Tiling() {}\n")
    write(root, ".gitignore", "build/\nignored_src.cpp\n")
    commit_all(root, "baseline")
    return root


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
    )


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def test_probe_reports_non_git_directory(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    out = tmp_path / "probe.json"
    result = run_cli("probe", "--code-dir", str(plain), "--out", str(out))
    assert result.returncode == 0, result.stderr
    report = load(out)
    assert report["is_git_repo"] is False


def test_probe_reports_dirty_untracked_and_ignored_sources(
    repo: Path, tmp_path: Path
) -> None:
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")  # dirty tracked
    write(repo, "op_kernel/new_file.cpp", "void New() {}\n")  # untracked
    write(repo, "ignored_src.cpp", "void Ignored() {}\n")  # ignored source file
    out = tmp_path / "probe.json"
    result = run_cli("probe", "--code-dir", str(repo), "--out", str(out))
    assert result.returncode == 0, result.stderr
    report = load(out)
    assert report["is_git_repo"] is True
    assert "op_kernel/kernel.cpp" in report["dirty_files"]
    assert "op_kernel/new_file.cpp" in report["untracked_files"]
    assert "ignored_src.cpp" in report["ignored_source_files"]


def test_prepare_baseline_defaults_to_head_and_keeps_user_dirty_state(
    repo: Path, tmp_path: Path
) -> None:
    """Baseline anchors to the committed state; dirty changes stay in the user worktree."""
    dirty_content = "int main() { return 42; }\n"
    write(repo, "op_kernel/kernel.cpp", dirty_content)
    write(repo, "op_kernel/untracked.cpp", "void Extra() {}\n")
    head_before = git(repo, "rev-parse", "HEAD").strip()
    status_before = git(repo, "status", "--porcelain")
    out = tmp_path / "baseline.json"
    result = run_cli(
        "prepare-baseline",
        "--repo",
        str(repo),
        "--run-dir",
        str(tmp_path / "run"),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    # No --option: defaults to (b) HEAD baseline.
    assert report["option"] == "b"
    assert report["baseline_commit"] == head_before
    assert report["baseline_tree_sha"] == git(repo, "rev-parse", "HEAD^{tree}").strip()
    assert report["user_worktree_untouched"] is True
    assert git(repo, "rev-parse", "HEAD").strip() == head_before
    assert git(repo, "status", "--porcelain") == status_before
    assert (repo / "op_kernel/kernel.cpp").read_text() == dirty_content
    # The baseline tree never contains the dirty/untracked content.
    blob = subprocess.run(
        ("git", "-C", str(repo), "show", f"{head_before}:op_kernel/kernel.cpp"),
        capture_output=True,
        text=True,
    )
    assert blob.stdout != dirty_content


def test_prepare_baseline_option_b_warns_on_closure_intersection(
    repo: Path, tmp_path: Path
) -> None:
    write(repo, "op_kernel/kernel.cpp", "int main() { return 7; }\n")
    write(repo, "notes.txt", "unrelated dirty file\n")
    closure = tmp_path / "closure.json"
    closure.write_text(
        json.dumps(["op_kernel/kernel.cpp", "op_host/tiling.cpp"]), encoding="utf-8"
    )
    out = tmp_path / "baseline.json"
    result = run_cli(
        "prepare-baseline",
        "--repo",
        str(repo),
        "--option",
        "b",
        "--run-dir",
        str(tmp_path / "run"),
        "--closure-files",
        str(closure),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["baseline_commit"] == git(repo, "rev-parse", "HEAD").strip()
    assert report["closure_warning"] == ["op_kernel/kernel.cpp"]
    # Dirty state still present in the user worktree.
    assert (repo / "op_kernel/kernel.cpp").read_text() == "int main() { return 7; }\n"


def test_prepare_baseline_option_d_discards_with_audit_patch(
    repo: Path, tmp_path: Path
) -> None:
    write(repo, "op_kernel/kernel.cpp", "int main() { return 9; }\n")
    write(repo, "op_kernel/untracked.cpp", "void Extra() {}\n")
    run_dir = tmp_path / "run"
    out = tmp_path / "baseline.json"
    result = run_cli(
        "prepare-baseline",
        "--repo",
        str(repo),
        "--option",
        "d",
        "--run-dir",
        str(run_dir),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["baseline_commit"] == git(repo, "rev-parse", "HEAD").strip()
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / "op_kernel/kernel.cpp").read_text() == "int main() { return 0; }\n"
    assert Path(report["audit_patch"]).is_file()
    assert Path(report["untracked_backup_dir"], "op_kernel/untracked.cpp").is_file()
    assert not (repo / "op_kernel/untracked.cpp").exists()


def test_prepare_and_remove_roundtrip(repo: Path, tmp_path: Path) -> None:
    head = git(repo, "rev-parse", "HEAD").strip()
    worktree = tmp_path / "worktree"
    out = tmp_path / "worktree.json"
    cmd = ["prepare", "--code-dir", str(repo), "--run-dir", str(tmp_path)]
    report = json.loads(run_cli(*cmd).stdout)
    assert report["head_commit"] == head
    assert report["verified_tree_sha"] == git(repo, "rev-parse", "HEAD^{tree}").strip()
    assert json.loads(run_cli(*cmd).stdout) == report
    # Dirty worktree refuses removal without --force.
    write(worktree, "op_kernel/kernel.cpp", "int main() { return 3; }\n")
    result = run_cli("worktree-remove", "--path", str(worktree), "--out", str(out))
    assert result.returncode == 2
    assert "uncommitted changes" in result.stdout
    result = run_cli(
        "worktree-remove", "--path", str(worktree), "--force", "--out", str(out)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not worktree.exists()


def default_branch(repo: Path) -> str:
    return git(repo, "symbolic-ref", "--short", "HEAD").strip()


@pytest.mark.parametrize("with_list", [True, False])
def test_merge_check_fast_forward_evidence(
    repo: Path, tmp_path: Path, with_list
) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    smoke = tmp_path / "smoke.json"
    smoke.write_text(json.dumps({"result": "PASS"}), encoding="utf-8")
    accepted = tmp_path / "accepted.so"
    accepted.write_bytes(b"same")
    rebuilt = tmp_path / "rebuilt.so"
    rebuilt.write_bytes(b"same")
    out = tmp_path / "merge.json"
    reuse = tmp_path / "reuse.json"
    reuse.write_text(
        json.dumps(
            [
                {
                    "identity": candidate,
                    "kind": "performance-full",
                    "soc": "Test",
                    "source": "final.performance",
                }
            ]
            if with_list
            else []
        )
    )
    result = run_cli(
        "merge-check",
        "--reuse-json",
        str(reuse),
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--baseline-rev",
        base,
        "--smoke-report",
        str(smoke),
        "--rebuild-artifact",
        str(rebuilt),
        "--accepted-artifact",
        str(accepted),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["decision"] == "fast_forward"
    assert report["tree_identity"]["equal"] is True
    assert report["blob_identity"]["files_checked"] == 1
    assert report["blob_identity"]["mismatches"] == []
    if not with_list:
        assert report["evidence_reuse_eligible"] is False
        assert report["missing_evidence"] == ["reuse-json (nonempty evidence list)"]
        return
    assert report["missing_evidence"] == []
    assert report["evidence_reuse_eligible"] is True


def test_merge_check_ff_without_evidence_is_not_reusable(
    repo: Path, tmp_path: Path
) -> None:
    """Reusing fast-forward evidence requires both regression and rebuild receipts."""
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--baseline-rev",
        base,
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["decision"] == "fast_forward"
    assert report["evidence_reuse_eligible"] is False
    assert set(report["missing_evidence"]) == {
        "reuse-json (nonempty evidence list)",
        "smoke-report (regression verification)",
        "rebuild-artifact/accepted-artifact (build reproducibility)",
    }


def test_merge_check_rejects_forged_merged_rev(repo: Path, tmp_path: Path) -> None:
    """Regression: --merged-rev must match the actual target branch head."""
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--baseline-rev",
        base,
        "--merged-rev",
        base,
        "--out",
        str(out),
    )
    assert result.returncode == 2
    assert "does not match the current target branch head" in result.stdout


def test_merge_check_non_ff_forces_full_reverification(
    repo: Path, tmp_path: Path
) -> None:
    branch = default_branch(repo)
    write(repo, "op_host/tiling.cpp", "void Tiling() { concurrent; }\n")
    commit_all(repo, "concurrent user change")
    user_head = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "checkout", "-q", "-b", "perf-opt/work", user_head)
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    git(repo, "checkout", "-q", branch)
    git(repo, "merge", "--no-ff", "-m", "merge optimized", candidate)
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        branch,
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["decision"] == "merge"
    assert report["evidence_reuse_eligible"] is False
    assert report["evidence_reuse"] == []


def test_merge_check_fast_forward_requires_explicit_baseline(
    repo: Path, tmp_path: Path
) -> None:
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--out",
        str(out),
    )
    # Without --baseline-rev the blob check would compare the candidate against
    # itself (merge-base degenerates after a fast-forward merge): refuse.
    assert result.returncode == 2
    assert "requires --baseline-rev" in result.stdout


def test_merge_check_smoke_failure_disqualifies_reuse(
    repo: Path, tmp_path: Path
) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    failing = tmp_path / "smoke-fail.json"
    failing.write_text(json.dumps({"status": "fail", "failed": 40}), encoding="utf-8")
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--baseline-rev",
        base,
        "--smoke-report",
        str(failing),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["decision"] == "fast_forward"
    assert report["smoke"]["pass"] is False
    assert report["evidence_reuse_eligible"] is False


def test_merge_check_smoke_must_be_a_json_pass_object(
    repo: Path, tmp_path: Path
) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    plain = tmp_path / "smoke.txt"
    plain.write_text("all cases passed (prose)", encoding="utf-8")
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--baseline-rev",
        base,
        "--smoke-report",
        str(plain),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["smoke"]["pass"] is False
    assert "not a JSON object" in report["smoke"]["reason"]
    assert report["evidence_reuse_eligible"] is False


def test_merge_check_rebuild_artifact_mismatch_disqualifies_reuse(
    repo: Path, tmp_path: Path
) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    write(repo, "op_kernel/kernel.cpp", "int main() { return 1; }\n")
    candidate = commit_all(repo, "optimized")
    accepted = tmp_path / "accepted.so"
    accepted.write_bytes(b"accepted-bytes")
    rebuilt = tmp_path / "rebuilt.so"
    rebuilt.write_bytes(b"different-bytes")
    out = tmp_path / "merge.json"
    result = run_cli(
        "merge-check",
        "--repo",
        str(repo),
        "--candidate-rev",
        candidate,
        "--target-branch",
        default_branch(repo),
        "--baseline-rev",
        base,
        "--rebuild-artifact",
        str(rebuilt),
        "--accepted-artifact",
        str(accepted),
        "--out",
        str(out),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = load(out)
    assert report["decision"] == "fast_forward"
    assert report["rebuild"]["matches_accepted"] is False
    assert report["evidence_reuse_eligible"] is False


def test_prepare_excludes_build_artifacts_from_status(
    repo: Path, tmp_path: Path
) -> None:
    """Build products must stay out of attempt commits and the delivered diff."""
    result = run_cli("prepare", "--code-dir", str(repo), "--run-dir", str(tmp_path))
    assert result.returncode == 0, result.stdout + result.stderr
    wt = Path(json.loads(result.stdout)["path"])
    (wt / "libop.so").write_bytes(b"build product")
    (wt / "kernel_meta").mkdir()
    (wt / "kernel_meta/meta.json").write_text("{}", encoding="utf-8")
    status = git(wt, "status", "--porcelain")
    assert "libop.so" not in status and "kernel_meta" not in status
    # `git add -A` keeps them out of the index and of any attempt commit.
    git(wt, "add", "-A")
    staged = git(wt, "diff", "--cached", "--name-only")
    assert "libop.so" not in staged and "kernel_meta/meta.json" not in staged
    # The user's own worktree / main repository excludes are untouched.
    main_exclude = (
        Path(git(repo, "rev-parse", "--path-format=absolute", "--git-dir").strip())
        / "info"
        / "exclude"
    )
    assert (
        not main_exclude.exists()
        or "ops-perf-optimize" not in main_exclude.read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("isolated", [True, False])
def test_prepare_non_git_preserves_original_and_reuses_copy(
    tmp_path: Path, isolated: bool
) -> None:
    from validate_execution_identity import _anchor_worktree_check

    src = tmp_path / "standalone"
    write(src, "main.cpp", "void baseline() {}\n")
    run = tmp_path / "run"
    command = ["prepare", "--code-dir", str(src), "--run-dir", str(run)]
    if isolated:
        command.append("--isolated")
    result = run_cli(*command)
    assert result.returncode == 0, result.stdout + result.stderr
    info = json.loads(result.stdout)
    where = src if isolated else run / "source"
    assert Path(info["path"]) == where == Path(info["repo"]) == Path(info["code_dir"])
    assert (src / ".git").exists() is isolated
    assert not (run / "worktree").exists()
    assert _baseline_inputs(src, run)["code"]["sha256"] == info["baseline_tree_sha"]
    anchor = {"tree_sha": info["baseline_tree_sha"]}
    _anchor_worktree_check(where, anchor)
    write(where, "main.cpp", "void test_variant() {}\n")
    with pytest.raises(ValueError, match="uncommitted"):
        _anchor_worktree_check(where, anchor)
    assert json.loads(run_cli(*command).stdout) == info
    assert "test_variant" in (where / "main.cpp").read_text()
    if not isolated:
        assert "baseline" in (src / "main.cpp").read_text()


def test_prepare_git_protects_index_and_only_accepts_clean_isolated_copy(
    repo, tmp_path
):
    child = tmp_path / "run"
    cmd = ["prepare", "--code-dir", str(repo), "--run-dir", str(child)]
    write(repo, "op_kernel/kernel.cpp", "staged\n")
    git(repo, "add", "--", "op_kernel/kernel.cpp")
    write(repo, "op_kernel/kernel.cpp", "unstaged\n")
    before = git(repo, "diff", "--cached"), git(repo, "diff")
    assert run_cli(*cmd, "--isolated").returncode == 2
    info = json.loads(run_cli(*cmd).stdout)
    assert Path(info["path"]) == child / "worktree"
    code = _baseline_inputs(repo, child)["code"]
    assert code["sha256"] == git(repo, "rev-parse", "HEAD^{tree}").strip()
    assert "return 0" in Path(info["path"], "op_kernel/kernel.cpp").read_text()
    assert before == (git(repo, "diff", "--cached"), git(repo, "diff"))
    assert json.loads(run_cli(*cmd).stdout) == info


def test_git_source_search_survives_checkout_removal_and_recheck(repo, tmp_path):
    from test_search_policy import Run
    import search_policy as search

    root = tmp_path / "isolated-run"
    root.mkdir()
    info = json.loads(
        run_cli("prepare", "--code-dir", str(repo), "--run-dir", str(root)).stdout
    )
    # Build the synthetic contract and start its state after freezing the prepared repo.
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    run = Run(fixture)
    from baseline_fixture import freeze_baseline, baseline_artifacts

    cases = Path(load(run.manifest)["collections"]["performance_full"]["path"])
    run.manifest = freeze_baseline(root, repo, cases)
    manifest = load(run.manifest)
    run.state = root / "workflow-state.json"
    run.cli("start", "--manifest", run.manifest)
    artifacts = [
        arg for path in baseline_artifacts(run.manifest) for arg in ("--artifact", path)
    ]
    run.cli("mark", "--stage", "phase.baseline", "--status", "complete", *artifacts)
    run.evidence = Path(info["path"]) / "op_kernel/kernel.cpp"
    contract = run.plan(1, register=False)
    document = load(contract)
    document["search"]["parent"] = {
        "commit": info["baseline_commit"],
        "tree": info["baseline_tree_sha"],
    }
    contract.write_text(json.dumps(document))
    mark = (
        "mark",
        "--stage",
        "round1.analysis",
        "--status",
        "complete",
        "--artifact",
        contract,
    )
    run.cli(*mark)
    run.cli(
        "mark",
        "--stage",
        "review.done",
        "--status",
        "complete",
        "--artifact",
        run.evidence,
    )
    write(Path(info["path"]), "op_kernel/kernel.cpp", "new code\n")
    search.validate_contract(document, manifest)
    git(Path(info["path"]), "restore", "op_kernel/kernel.cpp")
    git(repo, "worktree", "remove", info["path"])
    assert run.cli("verify")["status"] == "valid"
    run.cli(*mark)
    state = load(run.state)
    assert state["safe_restore_point"] == "review.done"
    (stable,) = (root / "source-evidence").rglob("kernel.cpp")
    assert stable.read_text() == (repo / "op_kernel/kernel.cpp").read_text()
    stable.write_text("corrupt")
    assert run.cli("verify", ok=False)["status"] == "invalid"


def test_prepare_scoped_dirty_recovery(repo, tmp_path):
    source = repo / "op_kernel"
    write(source, "kernel.cpp", "staged\n")
    git(repo, "add", "op_kernel/kernel.cpp")
    write(source, "kernel.cpp", "unstaged\n")
    write(source, "new.cpp", "new\n")
    write(repo, "outside.txt", "untouched\n")
    run = tmp_path / "scoped-run"
    cmd = ["prepare", "--code-dir", str(source), "--run-dir", str(run)]
    assert run_cli(*cmd, "--dirty-policy", "c").returncode == 2
    before = git(repo, "diff", "--cached"), git(repo, "diff")
    report = json.loads(run_cli(*cmd, "--dirty-policy", "d").stdout)
    assert git(source, "status", "--porcelain", "--", ".") == ""
    assert (repo / "outside.txt").read_text() == "untouched\n"
    git(repo, "apply", "--index", report["staged_patch"])
    git(repo, "apply", report["unstaged_patch"])
    assert before == (git(repo, "diff", "--cached"), git(repo, "diff"))
    assert Path(report["untracked_backup_dir"], "new.cpp").read_text() == "new\n"
