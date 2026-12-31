"""Git history signals: changed files from diff/commit, co-change counts."""
from __future__ import annotations

import logging
import os
import subprocess
from collections import Counter
from pathlib import Path

from .errors import (ANALYSIS_FAILED_MESSAGE, classify_git_failure)

log = logging.getLogger("changemind.history")


class GitError(RuntimeError):
    """Clean user copy plus internal diagnostic detail (log-only)."""

    def __init__(self, message: str, detail: str = ""):
        super().__init__(message)
        self.user_message = message
        self.detail = detail


def _git(project: Path, *args: str) -> str:
    try:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo")
        result = subprocess.run(
            ["git", "-C", str(project), *args],
            capture_output=True, text=True, timeout=60, env=env)
    except FileNotFoundError as exc:
        log.error("git executable unavailable: %s", exc)
        raise GitError(
            "Git is not available on the server. Please install Git "
            "and try again.", detail=str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        log.warning("git history command timed out: %s", args)
        raise GitError(ANALYSIS_FAILED_MESSAGE,
                       detail=f"timed out: {args}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip()
        _kind, message, _status = classify_git_failure(detail)
        if _kind == "generic":
            message = ANALYSIS_FAILED_MESSAGE
        log.warning("git history command failed: %s | %s", args, detail)
        raise GitError(message, detail=detail)
    return result.stdout


def is_git_repo(project: Path) -> bool:
    try:
        return _git(project, "rev-parse", "--is-inside-work-tree").strip() == "true"
    except GitError:
        return False


def changed_files_for_diff(project: Path, diff_range: str) -> tuple[list[str], str]:
    if not is_git_repo(project):
        raise GitError("This project is not a Git repository, so "
                       "change-range analysis is unavailable.")
    names = _git(project, "diff", "--name-only", diff_range).splitlines()
    diff_text = _git(project, "diff", "--stat", diff_range)
    return [n.strip() for n in names if n.strip()], diff_text


def changed_files_for_commit(project: Path, sha: str) -> tuple[list[str], str]:
    """Changed files vs first parent; merge and root commits handled."""
    if not is_git_repo(project):
        raise GitError("This project is not a Git repository, so "
                       "commit analysis is unavailable.")
    parents = _git(project, "rev-list", "--parents", "-n", "1", sha).split()[1:]
    if parents:
        names = _git(project, "diff", "--name-only", parents[0], sha).splitlines()
        diff_text = _git(project, "diff", "--stat", parents[0], sha)
    else:
        names = _git(project, "diff-tree", "--root", "--no-commit-id",
                     "--name-only", "-r", sha).splitlines()
        diff_text = _git(project, "show", "--stat", "--format=%h %s", sha)
    return [n.strip() for n in names if n.strip()], diff_text


def cochange_counts(project: Path, changed: list[str],
                    max_commits: int = 500) -> dict[str, int]:
    """How often each file changed in the same commit as a changed file."""
    if not changed or not is_git_repo(project):
        return {}
    try:
        output = _git(project, "log", f"-{max_commits}",
                      "--pretty=format:%H", "--name-only")
    except GitError:
        return {}
    changed_set = set(changed)
    counts: Counter[str] = Counter()
    commit_files: list[str] = []

    def flush(files: list[str]) -> None:
        if changed_set.intersection(files):
            for f in files:
                if f not in changed_set:
                    counts[f] += 1

    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        if len(line) >= 7 and all(c in "0123456789abcdef" for c in line.lower()) \
                and "/" not in line and "." not in line:
            flush(commit_files)
            commit_files = []
        else:
            commit_files.append(line)
    flush(commit_files)
    return dict(counts)
