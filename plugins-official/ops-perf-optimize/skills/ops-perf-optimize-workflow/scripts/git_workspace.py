#!/usr/bin/env python3
# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Mechanical git workspace operations for the git-native optimization workflow.

Every subcommand only performs the mechanical operation it names; semantic
judgement (scopes, gates, routing) stays in the validators and the orchestrating
agents. All git invocations pin core.autocrlf=false so content and line
coordinates always match raw repository bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from cli_output import atomic_json, emit
from git_tree import (
    GIT_CONFIG_ARGS,
    GitError,
    is_git_repo,
    git_version_ok,
    rev_resolve,
    run_git,
    run_git_bytes,
    tree_sha,
)

CODE_SUFFIXES = {
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hh",
    ".hpp",
    ".cce",
    ".asc",
    ".py",
    ".sh",
    ".cmake",
    ".ini",
    ".tpp",
    ".inl",
    ".inc",
}


class WorkspaceError(ValueError):
    """Raised for invalid workspace requests or unusable git state."""


def repo_or_error(root: Path) -> Path:
    root = root.resolve()
    if not is_git_repo(root):
        raise WorkspaceError(f"not a git repository: {root}")
    return root


def git(repo: Path, *args: str) -> str:
    try:
        return run_git(repo, *args)
    except GitError as error:
        raise WorkspaceError(str(error)) from error


def git_bytes(repo: Path, *args: str) -> bytes:
    try:
        return run_git_bytes(repo, *args)
    except GitError as error:
        raise WorkspaceError(str(error)) from error


def write_json(out: Path, value: dict) -> None:
    atomic_json(Path(out).resolve(), value)
    emit(json.dumps(value, ensure_ascii=False, sort_keys=True))


def status_entries(repo: Path) -> list[dict[str, str]]:
    """Parse `git status --porcelain` into {xy, path, orig_path?} records."""
    entries = []
    for line in git(repo, "status", "--porcelain").splitlines():
        if not line.strip():
            continue
        xy, _, rest = line[:2], line[2:3], line[3:]
        if " -> " in rest:
            orig, _, path = rest.partition(" -> ")
        else:
            orig, path = "", rest
        entries.append(
            {"xy": xy.strip(), "path": path.strip(), "orig_path": orig.strip()}
        )
    return entries


def dirty_files(repo: Path) -> list[str]:
    return sorted({entry["path"] for entry in status_entries(repo)})


def untracked_files(repo: Path) -> list[str]:
    return git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0")[
        :-1
    ]


def ignored_source_files(repo: Path) -> list[str]:
    """Source-suffixed files present on disk but excluded from git tracking."""
    ignored = git(repo, "ls-files", "--others", "--ignored", "--exclude-standard")
    others = {line for line in ignored.splitlines() if line.strip()}
    return sorted(path for path in others if Path(path).suffix.lower() in CODE_SUFFIXES)


# -----------------------------------------------------------------------------------------------------------
# probe


def cmd_probe(args: argparse.Namespace) -> int:
    code_dir = Path(args.code_dir).resolve()
    version_ok, version = git_version_ok()
    if not is_git_repo(code_dir):
        write_json(
            args.out,
            {
                "code_dir": str(code_dir),
                "is_git_repo": False,
                "git_version_ok": version_ok,
                "git_version": version,
                "dirty_files": [],
                "untracked_files": [],
                "ignored_source_files": [],
                "build_entry_hints": [],
            },
        )
        return 0
    hints = sorted(
        name
        for name in ("build.sh", "CMakeLists.txt", "Makefile", "README.md", "README")
        if (code_dir / name).exists()
    )
    write_json(
        args.out,
        {
            "code_dir": str(code_dir),
            "is_git_repo": True,
            "git_version_ok": version_ok,
            "git_version": version,
            "head_commit": rev_resolve(code_dir, "HEAD"),
            "dirty_files": dirty_files(code_dir),
            "untracked_files": untracked_files(code_dir),
            "ignored_source_files": ignored_source_files(code_dir),
            "build_entry_hints": hints,
        },
    )
    return 0


# -----------------------------------------------------------------------------------------------------------
# Initialize the isolated workspace.


def _initialize(code_dir: Path) -> str:
    if (code_dir / ".git").exists():
        raise WorkspaceError(f"already a git repository: {code_dir}")
    if not code_dir.is_dir():
        raise WorkspaceError(f"code dir not found: {code_dir}")
    git(code_dir, "init")
    # Repo-local identity only; global git config is never touched.
    git(code_dir, "config", "user.name", "ops-perf-optimize")
    git(code_dir, "config", "user.email", "ops-perf-optimize@workflow")
    git(code_dir, "add", "-A")
    git(code_dir, "commit", "-m", "perf-opt: initial baseline")
    return rev_resolve(code_dir, "HEAD")


# -----------------------------------------------------------------------------------------------------------
# prepare-baseline


def discard_with_backup(source: Path, run: Path) -> dict:
    """Save both patch layers and restore only the explicitly selected directory."""
    if run == source or source.is_relative_to(run / "dirty-backup"):
        raise WorkspaceError("discard backup must be separate from the source")
    scope = ["--", "."]
    if run.is_relative_to(source):
        scope.append(":(exclude,literal)" + str(run.relative_to(source)))
    if git(source, "ls-files", "--unmerged", *scope):
        raise WorkspaceError("cannot discard an unresolved merge")
    backup = run / "dirty-backup"
    backup.mkdir(parents=True, exist_ok=False)
    tracked = git(source, "diff", "--name-only", "-z", "HEAD", *scope).split("\0")[:-1]
    untracked = [
        p for p in untracked_files(source) if not (source / p).is_relative_to(run)
    ]
    patches = {}
    for key, args in (("audit", ["HEAD"]), ("staged", ["--cached"]), ("unstaged", [])):
        path = backup / f"{key}.patch"
        path.write_bytes(
            git_bytes(source, "diff", "--binary", "--no-renames", *args, *scope)
        )
        patches[f"{key}_patch"] = str(path)
    copies = backup / "untracked"
    for name in untracked:
        path = source / name
        if not path.is_symlink() and not path.is_file():
            raise WorkspaceError(f"cannot safely discard {path}")
        target = copies / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)
    for name in untracked:
        (source / name).unlink()
    git(source, "restore", "--source=HEAD", "--staged", "--worktree", *scope)
    return {
        **patches,
        "untracked_backup_dir": str(copies),
        "discarded_tracked": tracked,
        "discarded_untracked": untracked,
    }


def cmd_prepare_baseline(args: argparse.Namespace) -> int:
    repo = repo_or_error(Path(args.repo))
    run_dir = Path(args.run_dir).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    dirty = dirty_files(repo)
    head = rev_resolve(repo, "HEAD")

    if args.option == "b":
        closure: list[str] = []
        if args.closure_files:
            closure_path = Path(args.closure_files).resolve()
            try:
                loaded = json.loads(closure_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise WorkspaceError(f"cannot read closure files: {error}") from error
            if not isinstance(loaded, list) or not all(
                isinstance(item, str) for item in loaded
            ):
                raise WorkspaceError("closure files must be a JSON array of paths")
            closure = loaded
        warning = sorted(set(dirty) & set(closure))
        write_json(
            args.out,
            {
                "option": "b",
                "baseline_commit": head,
                "baseline_tree_sha": tree_sha(repo, head),
                "dirty_files": dirty,
                "closure_warning": warning,
                "user_worktree_untouched": True,
            },
        )
        return 0

    if args.option == "d":
        backup = discard_with_backup(repo, run_dir)
        write_json(
            args.out,
            {
                "option": "d",
                "baseline_commit": head,
                "baseline_tree_sha": tree_sha(repo, head),
                **backup,
                "user_worktree_untouched": False,
            },
        )
        return 0

    raise WorkspaceError(f"unknown baseline option: {args.option}")


# -----------------------------------------------------------------------------------------------------------
# worktree add/remove


def cmd_prepare(args: argparse.Namespace) -> int:
    """Resolve the workspace once, keeping the original project outside scratch cleanup."""
    source = Path(args.code_dir).resolve()
    run = Path(args.run_dir).resolve()
    out = run / "baseline/baseline.json"
    if not source.is_dir() or run == source:
        raise WorkspaceError("expected distinct source and run directories")
    if out.exists():
        info = json.loads(out.read_text(encoding="utf-8"))
        if info.get("original_dir") != str(source) or not Path(info["path"]).is_dir():
            raise WorkspaceError(
                "a different or unavailable workspace is registered for this run"
            )
        emit(json.dumps(info, ensure_ascii=False))
        return 0

    # A test copy can itself live in an ignored subdirectory of a larger Git repository.
    repo = None
    if is_git_repo(source):
        root = Path(git(source, "rev-parse", "--show-toplevel").strip()).resolve()
        if root == source or git(source, "ls-files", "--", "."):
            repo = root
    if args.isolated and repo is not None and repo != source:
        raise WorkspaceError(
            "an isolated copy cannot be a tracked subdirectory of another repository"
        )
    if repo is None:
        if args.isolated:
            repo = source
        else:
            repo = run / "source"

            # Exclude this run even if requested inside the input project.
            def ignore(root, names):
                excluded = {".git", ".cache", "__pycache__", "build", "build_out"}
                if Path(root) == run.parent:
                    excluded.add(run.name)
                return excluded.intersection(names)

            shutil.copytree(source, repo, symlinks=True, ignore=ignore)
        _initialize(repo)
        kind = "isolated" if args.isolated else "copy"
    else:
        kind = "isolated" if args.isolated else "worktree"

    head = rev_resolve(repo, "HEAD")
    dirty = dirty_files(repo)
    backup = {}
    if dirty and args.dirty_policy == "c":
        raise WorkspaceError("dirty project, stopped by dirty_policy=c")
    if dirty and args.dirty_policy == "d":
        backup = discard_with_backup(source, run)
        dirty = dirty_files(repo)
    if dirty and kind == "isolated":
        raise WorkspaceError(
            "isolated Git copy has local changes; use a clean copy or omit --isolated"
        )
    info = {
        "original_dir": str(source),
        "repo": str(repo),
        "workspace_kind": kind,
        "baseline_commit": head,
        "baseline_tree_sha": tree_sha(repo, head),
        "dirty_files": dirty,
        "path": str(repo),
    }
    info.update(backup)
    namespace = f"perf-opt/{hashlib.sha256(str(run).encode()).hexdigest()[:16]}"
    if kind == "worktree":
        branch = args.branch or f"{namespace}/work"
        info.update(_add_worktree(repo, run / "worktree", head, branch))
        namespace = branch.removesuffix("/work")
    info["final_tag"] = f"{namespace}/final"
    relative = source.relative_to(repo) if kind == "worktree" else Path(".")
    info["code_dir"] = str(Path(info["path"]) / relative)
    write_json(out, info)
    return 0


def _add_worktree(repo: Path, path: Path, rev: str, branch: str) -> dict:
    from_rev = rev_resolve(repo, rev)
    existing = git(repo, "worktree", "list", "--porcelain")
    registered = {
        line.split(" ", 1)[1].strip()
        for line in existing.splitlines()
        if line.startswith("worktree ")
    }
    if str(path) in registered:
        current_branch = git(path, "rev-parse", "--abbrev-ref", "HEAD").strip()
        head = rev_resolve(path, "HEAD")
        if current_branch != branch or head != from_rev:
            raise WorkspaceError(
                f"worktree already exists with different identity: {path} ({current_branch}@{head[:12]})"
            )
    else:
        git(repo, "worktree", "add", "-b", branch, str(path), from_rev)
    _ensure_artifact_excludes(path)
    head = rev_resolve(path, "HEAD")
    verified = tree_sha(path, "HEAD")
    expected = tree_sha(repo, from_rev)
    if verified != expected:
        raise WorkspaceError(f"worktree tree hash mismatch: {verified} != {expected}")
    return {
        "path": str(path),
        "branch": branch,
        "created_from": from_rev,
        "head_commit": head,
        "verified_tree_sha": verified,
    }


# Build products must never ride `git add -A` into attempt commits. Git reads
# excludes for every worktree from the COMMON info/exclude, which would also
# hide products in the user's own worktree; instead the run worktree gets a
# private `core.excludesFile` (per-worktree config) that points at a file beside
# the worktree in the run directory. Tracked files are unaffected (exclude is
# untracked-only), the user's git status stays visible, and a scheme that
# genuinely declares such a file in scope can still `git add -f` it.
ARTIFACT_EXCLUDE_MARKER = "# ops-perf-optimize: build artifact excludes"
ARTIFACT_EXCLUDE_PATTERNS = (
    ARTIFACT_EXCLUDE_MARKER,
    "*.o",
    "*.so",
    "*.so.*",
    "*.a",
    "*.pyc",
    "__pycache__/",
    "kernel_meta/",
    "golden_cache/",
    ".cache/",
    "build/",
    "build_out/",
    "dist/",
)


def _ensure_artifact_excludes(worktree: Path) -> Path:
    repo = Path(
        git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    ).parent
    probe = subprocess.run(
        (
            "git",
            *GIT_CONFIG_ARGS,
            "-C",
            str(repo),
            "config",
            "--get",
            "extensions.worktreeConfig",
        ),
        capture_output=True,
    )
    if probe.returncode != 0 or probe.stdout.strip() != b"true":
        git(repo, "config", "extensions.worktreeConfig", "true")
    exclude = worktree.parent / "worktree.exclude"
    current = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if ARTIFACT_EXCLUDE_MARKER not in current:
        with exclude.open("a", encoding="utf-8") as stream:
            if current and not current.endswith("\n"):
                stream.write("\n")
            stream.write("\n".join(ARTIFACT_EXCLUDE_PATTERNS) + "\n")
    git(worktree, "config", "--worktree", "core.excludesFile", str(exclude))
    return exclude


def cmd_worktree_remove(args: argparse.Namespace) -> int:
    path = Path(args.path).resolve()
    if not is_git_repo(path):
        raise WorkspaceError(f"not a git worktree: {path}")
    common_dir = Path(
        git(path, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    )
    repo = common_dir.parent
    dirty = dirty_files(path)
    if dirty and not args.force:
        raise WorkspaceError(
            f"worktree has uncommitted changes (use --force after saving them): {dirty}"
        )
    remove_args = ["worktree", "remove"]
    if args.force:
        remove_args.append("--force")
    remove_args.append(str(path))
    git(repo, *remove_args)
    write_json(args.out, {"removed": str(path), "had_uncommitted_changes": bool(dirty)})
    return 0


# -----------------------------------------------------------------------------------------------------------
# merge-check


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_reuse_list(loaded, candidate):
    if not isinstance(loaded, list):
        raise WorkspaceError("reuse list must be a JSON array")
    for entry in loaded:
        if (
            not isinstance(entry, dict)
            or not all(
                isinstance(entry.get(k), str) and entry[k].strip()
                for k in ("kind", "soc", "source")
            )
            or entry.get("identity") != candidate
        ):
            raise WorkspaceError(
                "reuse needs kind, soc, source and candidate commit identity"
            )


def verify_reuse(gate, targets):
    """Recheck the fast-forward claims before accepting reused measurements."""
    if not gate.get("evidence_reuse_eligible"):
        return
    commits = gate["ff_check"]
    candidate = commits["candidate"]
    trees = gate["tree_identity"]
    build = gate["rebuild"]
    reuse = gate.get("evidence_reuse")
    validate_reuse_list(reuse, candidate)
    if gate["decision"] != "fast_forward" or not (
        commits["merged"] == commits["target_head"] == candidate
    ):
        raise WorkspaceError("invalid fast-forward evidence reuse")
    if (
        not trees["equal"]
        or trees["merged_tree"] != trees["candidate_tree"]
        or gate["blob_identity"]["mismatches"]
    ):
        raise WorkspaceError("invalid fast-forward evidence reuse")
    if (
        not build
        or not build["matches_accepted"]
        or build["rebuild_sha256"] != build["accepted_sha256"]
    ):
        raise WorkspaceError("invalid fast-forward evidence reuse")
    if (
        not gate.get("smoke")
        or not reuse
        or any(entry["soc"] not in targets for entry in reuse)
    ):
        raise WorkspaceError("invalid fast-forward evidence reuse")
    smoke = gate["smoke"]
    path = Path(smoke["path"])
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        smoke["sha256"] != _sha256_file(path)
        or not isinstance(payload, dict)
        or str(payload.get("result", payload.get("status", ""))).strip().upper()
        != "PASS"
    ):
        raise WorkspaceError("stale or failed smoke evidence")


def cmd_merge_check(args: argparse.Namespace) -> int:
    repo = repo_or_error(Path(args.repo))
    candidate = rev_resolve(repo, args.candidate_rev)
    target_head = rev_resolve(repo, args.target_branch)
    merged = rev_resolve(repo, args.merged_rev) if args.merged_rev else target_head
    if args.merged_rev and merged != target_head:
        raise WorkspaceError(
            f"--merged-rev {merged[:12]} does not match the current target branch "
            f"head {target_head[:12]}; merge first, then produce the equivalence evidence"
        )
    if args.baseline_rev:
        baseline = rev_resolve(repo, args.baseline_rev)
    else:
        base_output = git(repo, "merge-base", merged, candidate).strip()
        baseline = base_output or None

    ff = merged == candidate
    if ff and not args.baseline_rev:
        raise WorkspaceError(
            "fast-forward evidence requires --baseline-rev (the pre-merge target head or "
            "the workspace baseline commit); without it the blob-identity check compares "
            "the candidate against itself and proves nothing"
        )
    candidate_tree = tree_sha(repo, candidate)
    merged_tree = tree_sha(repo, merged)
    tree_equal = ff and merged_tree == candidate_tree

    blob_identity = {"files_checked": 0, "mismatches": []}
    if baseline and ff:
        # Both refs already resolve to the same commit and tree, including
        # deleted entries. Count the paths in one diff.
        changed = git_bytes(
            repo, "diff", "--no-renames", "--name-only", "-z", baseline, candidate
        )
        blob_identity["files_checked"] = changed.count(b"\0")

    rebuild = None
    if args.rebuild_artifact and args.accepted_artifact:
        rebuild = {
            "rebuild_sha256": _sha256_file(Path(args.rebuild_artifact).resolve()),
            "accepted_sha256": _sha256_file(Path(args.accepted_artifact).resolve()),
        }
        rebuild["matches_accepted"] = (
            rebuild["rebuild_sha256"] == rebuild["accepted_sha256"]
        )
    elif bool(args.rebuild_artifact) != bool(args.accepted_artifact):
        raise WorkspaceError(
            "merge-check needs both --rebuild-artifact and --accepted-artifact"
        )

    smoke = None
    if args.smoke_report:
        smoke_path = Path(args.smoke_report).resolve()
        if not smoke_path.is_file():
            raise WorkspaceError(f"smoke report does not exist: {smoke_path}")
        smoke = {"path": str(smoke_path), "sha256": _sha256_file(smoke_path)}
        try:
            payload = json.loads(smoke_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            smoke.update(
                {
                    "pass": False,
                    "status": None,
                    "reason": f"smoke report is not a JSON object: {error}",
                }
            )
        else:
            if not isinstance(payload, dict):
                smoke.update(
                    {
                        "pass": False,
                        "status": None,
                        "reason": "smoke report is not a JSON object",
                    }
                )
            else:
                status = (
                    str(payload.get("result", payload.get("status", "")))
                    .strip()
                    .upper()
                )
                smoke["pass"] = status == "PASS"
                smoke["status"] = status or None
                if not smoke["pass"]:
                    smoke["reason"] = (
                        f"smoke report status is {status or 'missing'}; PASS required"
                    )

    reuse: list = []
    if args.reuse_json:
        reuse_path = Path(args.reuse_json).resolve()
        try:
            loaded = json.loads(reuse_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise WorkspaceError(f"cannot read reuse list: {error}") from error
        validate_reuse_list(loaded, candidate)
        reuse = loaded
    if not ff:
        reuse = []

    decision = "fast_forward" if ff else "merge"
    eligible = ff and tree_equal and not blob_identity["mismatches"]
    missing_evidence = []
    if ff and not reuse:
        missing_evidence.append("reuse-json (nonempty evidence list)")
    if ff and smoke is None:
        missing_evidence.append("smoke-report (regression verification)")
    if ff and rebuild is None:
        missing_evidence.append(
            "rebuild-artifact/accepted-artifact (build reproducibility)"
        )
    if rebuild is not None:
        eligible = eligible and rebuild["matches_accepted"]
    if smoke is not None:
        eligible = eligible and smoke["pass"]
    # Fast-forward reuse is evidence-carrying only: without the regression and
    # rebuild receipts the fast path would re-measure nothing and prove nothing.
    if missing_evidence:
        eligible = False

    write_json(
        args.out,
        {
            "schema_version": 1,
            "decision": decision,
            "evidence_reuse_eligible": eligible,
            "ff_check": {
                "target_head": target_head,
                "candidate": candidate,
                "merged": merged,
            },
            "tree_identity": {
                "merged_tree": merged_tree,
                "candidate_tree": candidate_tree,
                "equal": tree_equal,
            },
            "blob_identity": blob_identity,
            "missing_evidence": missing_evidence,
            "baseline_for_diff": baseline,
            "rebuild": rebuild,
            "smoke": smoke,
            "evidence_reuse": reuse,
        },
    )
    return 0


# -----------------------------------------------------------------------------------------------------------
# CLI


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    sub = result.add_subparsers(dest="command", required=True)

    workspace = sub.add_parser(
        "prepare", help="open a single workspace and record baseline/baseline.json"
    )
    workspace.add_argument("--code-dir", required=True)
    workspace.add_argument("--run-dir", required=True)
    workspace.add_argument(
        "--isolated",
        action="store_true",
        help="reuse a caller-owned, disposable test copy",
    )
    workspace.add_argument(
        "--branch", help="optional work branch for a normal Git project"
    )
    workspace.add_argument("--dirty-policy", choices=["b", "c", "d"], default="b")
    workspace.set_defaults(func=cmd_prepare)

    probe = sub.add_parser(
        "probe", help="probe a code directory for git workspace readiness"
    )
    probe.add_argument("--code-dir", required=True)
    probe.add_argument("--out", required=True)
    probe.set_defaults(func=cmd_probe)

    prepare = sub.add_parser(
        "prepare-baseline",
        help="materialize the baseline commit per dirty-state policy",
    )
    prepare.add_argument("--repo", required=True)
    prepare.add_argument(
        "--option",
        choices=["b", "d"],
        default="b",
        help="b: HEAD baseline (dirty changes stay in the user worktree, default); "
        "d: save an audit patch then discard",
    )
    prepare.add_argument("--run-dir", required=True)
    prepare.add_argument(
        "--closure-files",
        help="JSON array of operator closure paths (option b warning)",
    )
    prepare.add_argument("--out", required=True)
    prepare.set_defaults(func=cmd_prepare_baseline)

    remove = sub.add_parser(
        "worktree-remove",
        help="remove the run worktree (refuses dirty without --force)",
    )
    remove.add_argument("--path", required=True)
    remove.add_argument("--force", action="store_true")
    remove.add_argument("--out", required=True)
    remove.set_defaults(func=cmd_worktree_remove)

    merge = sub.add_parser("merge-check", help="produce merge-equivalence evidence")
    merge.add_argument("--repo", required=True)
    merge.add_argument("--candidate-rev", required=True)
    merge.add_argument("--target-branch", required=True)
    merge.add_argument(
        "--merged-rev",
        help="target branch head after merge (default: current target head)",
    )
    merge.add_argument(
        "--baseline-rev",
        required=False,
        help="pre-merge target head or workspace baseline commit; required for "
        "fast-forward evidence (default: merge-base, which degenerates "
        "to the candidate itself after a fast-forward merge)",
    )
    merge.add_argument(
        "--rebuild-artifact", help="rebuilt artifact in the original project context"
    )
    merge.add_argument(
        "--accepted-artifact", help="accepted artifact from final verification"
    )
    merge.add_argument(
        "--smoke-report",
        help="regression smoke report path (JSON object with result/status = PASS)",
    )
    merge.add_argument(
        "--reuse-json",
        help="JSON array of evidence-reuse entries (fast-forward path only)",
    )
    merge.add_argument("--out", required=True)
    merge.set_defaults(func=cmd_merge_check)

    return result


def main() -> int:
    args = parser().parse_args()
    try:
        return args.func(args)
    except (WorkspaceError, GitError, ValueError, OSError, KeyError) as error:
        emit(json.dumps({"status": "error", "error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
