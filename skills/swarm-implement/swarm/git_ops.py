"""Thin git wrappers: worktrees, commits, and diffs against a base commit."""
import subprocess
from pathlib import Path


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, errors="replace"
    ).stdout


def create_worktree(repo: Path, path: Path, branch: str | None, base: str) -> None:
    """New worktree at `path` on a fresh `branch` at `base`, or detached at `base` if branch is None."""
    if branch:
        _git(repo, "worktree", "add", "-q", "-b", branch, str(path), base)
    else:
        _git(repo, "worktree", "add", "-q", "--detach", str(path), base)


def commit_all(worktree: Path, message: str) -> str | None:
    """Stage everything and commit with the worktree's local identity. New SHA, or None if clean."""
    _git(worktree, "add", "-A")
    if not _git(worktree, "status", "--porcelain").strip():
        return None
    _git(worktree, "commit", "-q", "--no-verify", "-m", message)
    return head_sha(worktree)


def head_sha(worktree: Path) -> str:
    return _git(worktree, "rev-parse", "HEAD").strip()


def reset_hard(worktree: Path, sha: str) -> None:
    """Reset tracked files to `sha` and remove untracked (non-ignored) files."""
    _git(worktree, "reset", "-q", "--hard", sha)
    _git(worktree, "clean", "-q", "-fd")


def clean_untracked(worktree: Path) -> None:
    """Remove untracked (non-ignored) files, e.g. gate outputs left after a commit."""
    _git(worktree, "clean", "-q", "-fd")


def _intent_to_add(worktree: Path) -> None:
    # Make untracked new files visible to `git diff <base>` (committed + uncommitted + untracked).
    _git(worktree, "add", "-N", ".")


def _exclude_pathspecs(exclude: list[str] | None) -> list[str]:
    return ["--", ".", *(f":(exclude){p}" for p in exclude)] if exclude else []


def _diff_args(base: str, committed_only: bool) -> list[str]:
    # committed_only: base..HEAD, skipping `add -N`, so untracked files and gate outputs stay out.
    return ["diff", "--no-renames", base, "HEAD"] if committed_only else ["diff", "--no-renames", base]


def diff(worktree: Path, base: str, exclude: list[str] | None = None, committed_only: bool = False) -> str:
    if not committed_only:
        _intent_to_add(worktree)
    return _git(worktree, *_diff_args(base, committed_only), *_exclude_pathspecs(exclude))


def diffstat(worktree: Path, base: str, exclude: list[str] | None = None, committed_only: bool = False) -> str:
    if not committed_only:
        _intent_to_add(worktree)
    args = _diff_args(base, committed_only)
    return _git(worktree, *args[:2], "--stat", *args[2:], *_exclude_pathspecs(exclude))


def changed_files(worktree: Path, base: str) -> list[str]:
    _intent_to_add(worktree)
    out = _git(worktree, "-c", "core.quotepath=off", "diff", "--no-renames", "--name-only", base)
    return sorted(line for line in out.splitlines() if line)


def remove_worktree(repo: Path, path: Path, delete_branch: str | None = None) -> None:
    _git(repo, "worktree", "remove", "--force", str(path))
    if delete_branch:
        _git(repo, "branch", "-D", delete_branch)
