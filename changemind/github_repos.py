"""Public GitHub repository connector.

Security model (v1.0.4):
- Only https://github.com/<owner>/<repo> URLs are accepted. Other hosts,
  credentials-in-URL, ports, query strings and extra path segments are
  rejected, which closes the obvious SSRF / file:// / ext:: routes.
- Repositories are cloned with the git CLI (never shell=True), terminal
  prompts disabled, with timeouts and file-count limits.
- Code from cloned repositories is only ever READ as text by the parsers.
  It is never executed, built, or installed. Suggested Gradle test
  commands are shown to the user, not run.
- Clones use --no-checkout, then the clone's local core.hooksPath is
  pointed at os.devnull before checkout/fetch/reset, so hooks from a
  cloned repository can never run. (Passing -c core.hooksPath to
  `git clone` itself is rejected by newer Git for Windows clone
  protection, so the hardening happens immediately after cloning.)
- Private repositories are not supported in this version; they fail fast
  with a clear message. Private access needs a GitHub App (roadmap).
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .config import Settings

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{4,40}$")


class RepoError(RuntimeError):
    """User-facing repository error with an HTTP-ish status hint."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class RepoRef:
    owner: str
    repo: str

    @property
    def slug(self) -> str:
        return f"{self.owner}__{self.repo}"

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}.git"

    @property
    def html_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"


def parse_github_url(raw: str) -> RepoRef:
    """Validate a public GitHub repo URL. Raises RepoError on anything else."""
    if not raw or not isinstance(raw, str):
        raise RepoError("Repository URL is required.")
    url = raw.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise RepoError(
            "Only https://github.com/<owner>/<repo> URLs are supported. "
            "SSH, git:// and file:// URLs are rejected.")
    if parsed.hostname not in ("github.com", "www.github.com"):
        raise RepoError(
            f"Host '{parsed.hostname or ''}' is not allowed. "
            "This version connects public GitHub repositories only.")
    if parsed.username or parsed.password:
        raise RepoError("URLs with embedded credentials are rejected.")
    if parsed.port:
        raise RepoError("URLs with an explicit port are rejected.")
    if parsed.query or parsed.fragment:
        raise RepoError("Remove query parameters / fragments from the repo URL.")
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) != 2:
        raise RepoError(
            "URL must look like https://github.com/<owner>/<repo> "
            "(no /tree/... or other extra paths).")
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    for label, value in (("owner", owner), ("repository", repo)):
        if value in (".", "..") or not _NAME_RE.match(value):
            raise RepoError(f"Invalid {label} name in URL: {value!r}")
    return RepoRef(owner=owner, repo=repo)


def validate_branch(branch: str) -> str:
    if (not branch or not _BRANCH_RE.match(branch) or ".." in branch
            or branch.endswith("/") or "//" in branch or branch.endswith(".lock")):
        raise RepoError(f"Invalid branch name: {branch!r}")
    return branch


def validate_sha(sha: str) -> str:
    if not sha or not _SHA_RE.match(sha.strip()):
        raise RepoError(f"Invalid commit SHA: {sha!r}")
    return sha.strip()


def _git_env() -> dict:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"      # never hang asking for credentials
    env["GIT_ASKPASS"] = "echo"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def git_run(args: list[str], cwd: Path | None = None,
            timeout: int = 60) -> str:
    """Run git without a shell. Raises RepoError with git's message."""
    try:
        result = subprocess.run(
            ["git", *args], cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, timeout=timeout, env=_git_env())
    except FileNotFoundError as exc:
        raise RepoError("git executable not found on PATH. Install Git first.",
                        status=500) from exc
    except subprocess.TimeoutExpired as exc:
        raise RepoError(f"git {' '.join(args[:2])} timed out after {timeout}s.",
                        status=504) from exc
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        lowered = message.lower()
        if ("authentication failed" in lowered or "could not read username" in lowered
                or "repository not found" in lowered or "not found" in lowered
                and "remote" in lowered):
            raise RepoError(
                "Repository not found or not public. This version supports "
                "public GitHub repositories only; private repos need the "
                "GitHub App integration (roadmap).", status=404)
        raise RepoError(message or f"git {' '.join(args)} failed.", status=502)
    return result.stdout


def repo_path(settings: Settings, ref: RepoRef) -> Path:
    return settings.repos_dir / ref.slug


def _tracked_file_count(path: Path, settings: Settings) -> int:
    out = git_run(["-C", str(path), "ls-files"], timeout=settings.git_timeout_s)
    return len([line for line in out.splitlines() if line.strip()])


def clone_args(clone_url: str, dest: Path, settings: Settings) -> list[str]:
    """git clone arguments.

    Deliberately NO `-c core.hooksPath=...` here: newer Git for Windows
    clone protection rejects an active core.hooksPath propagated into the
    new local repository config ("fatal: active `core.hooksPath` found in
    the local repository config ... disallowed by default"). Instead we
    clone with --no-checkout (nothing is checked out, so no checkout hook
    can run) and harden the clone's local config immediately afterwards
    via _harden_hooks(), before any checkout/fetch/reset.
    """
    return ["clone", "--depth", str(settings.clone_depth),
            "--no-single-branch", "--no-tags", "--no-checkout",
            "-c", "protocol.ext.allow=never",
            clone_url, str(dest)]


def _harden_hooks(path: Path, settings: Settings) -> None:
    """Point the cached clone's hooks at the null device (idempotent).

    os.devnull is "NUL" on Windows and "/dev/null" on Unix, so hooks from
    a cloned repository can never execute during checkout/fetch/reset.
    """
    git_run(["-C", str(path), "config", "core.hooksPath", os.devnull],
            timeout=settings.git_timeout_s)


# Lock files git leaves behind when a clone/fetch/checkout is interrupted
# (or when a data folder is copied while git was mid-operation). A stale
# lock makes every later update fail with e.g. "Unable to create
# '.../.git/shallow.lock': File exists. Another git process seems to be
# running in this repository".
_STALE_LOCK_NAMES = ("shallow.lock", "index.lock", "config.lock",
                     "packed-refs.lock", "HEAD.lock")


def _is_managed_cache(dest: Path, settings: Settings) -> bool:
    """True only for a cache clone directly under settings.repos_dir.

    Lock cleanup and cache deletion are confined to these managed clones
    (disposable copies of public repos) — never user projects.
    """
    try:
        return (dest.resolve().parent == settings.repos_dir.resolve()
                and dest.name not in ("", ".", ".."))
    except OSError:
        return False


def _clear_stale_locks(dest: Path, settings: Settings) -> int:
    """Remove stale git lock files inside a managed cache clone's .git.

    Only known lock names at the top of .git plus refs/**/*.lock are
    removed, and only when dest is a managed cache clone. Returns how
    many lock files were removed.
    """
    if not _is_managed_cache(dest, settings):
        return 0
    git_dir = dest / ".git"
    if not git_dir.is_dir() or git_dir.is_symlink():
        return 0
    candidates = [git_dir / name for name in _STALE_LOCK_NAMES]
    refs_dir = git_dir / "refs"
    if refs_dir.is_dir() and not refs_dir.is_symlink():
        candidates.extend(refs_dir.rglob("*.lock"))
    removed = 0
    git_dir_abs = os.path.abspath(git_dir)
    for lock in candidates:
        # Containment check on the literal path (no symlink following):
        # the lock itself must live inside this clone's .git directory.
        if os.path.commonpath([git_dir_abs, os.path.abspath(lock)]) != git_dir_abs:
            continue
        try:
            if lock.is_symlink() or lock.is_file():
                lock.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _is_lock_error(exc: RepoError) -> bool:
    message = str(exc).lower()
    return ".lock" in message and (
        "file exists" in message or "unable to create" in message
        or "another git process" in message)


def _looks_corrupt(exc: RepoError) -> bool:
    """Cache-clone corruption worth a fresh re-clone (not network/auth)."""
    message = str(exc).lower()
    if any(s in message for s in ("could not resolve host",
                                  "unable to access", "connection",
                                  "timed out", "authentication",
                                  "not found or not public")):
        return False
    return _is_lock_error(exc) or any(
        s in message for s in ("not a git repository", "bad object",
                               "corrupt", "invalid ref", "fatal: unable",
                               "does not appear to be a git repository",
                               "not in a git directory",
                               "destination path", "already exists and is "
                               "not an empty directory",
                               "bad config", "unrecognized", "malformed"))


def _rmtree_force_writable(func, path, _exc) -> None:
    """shutil.rmtree error handler: make read-only files deletable.

    Git pack files under .git are read-only, and on Windows deleting
    them fails with PermissionError — which is how a leftover cache
    folder used to survive cleanup and then break the next clone with
    "destination path ... already exists and is not an empty
    directory". chmod the entry (and its parent) writable and retry.
    Symlinks are unlinked, never chmodded through to their target.
    """
    if os.path.islink(path):
        os.unlink(path)
        return
    for target in (path, os.path.dirname(path)):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        except OSError:
            pass
    func(path)


def _remove_cache_tree(dest: Path, settings: Settings) -> bool:
    """Completely remove a managed cache clone. True if it is gone.

    Confined to cache clones directly under settings.repos_dir (a
    symlink dest pointing elsewhere is refused, so its target is never
    deleted). Handles read-only .git files and verifies removal
    instead of silently ignoring errors.
    """
    if not os.path.lexists(dest):
        return True
    if dest.is_symlink():
        # Unlink the link itself only; never follow it. (A symlinked
        # cache dest is not a managed cache, so _is_managed_cache
        # would refuse it — but removing a link that sits directly in
        # the repos dir is safe; its target is never touched.)
        try:
            if dest.parent.resolve() != settings.repos_dir.resolve():
                return False
        except OSError:
            return False
        try:
            dest.unlink()
        except OSError:
            return False
        return not os.path.lexists(dest)
    if not _is_managed_cache(dest, settings):
        return False
    for attempt in range(3):
        try:
            if dest.is_dir():
                if sys.version_info >= (3, 12):
                    shutil.rmtree(dest, onexc=_rmtree_force_writable)
                else:  # onerror gets (func, path, exc_info)
                    shutil.rmtree(
                        dest,
                        onerror=lambda f, p, e: _rmtree_force_writable(f, p, e))
            else:
                try:
                    os.chmod(dest, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass
                dest.unlink()
        except OSError:
            pass
        if not os.path.lexists(dest):
            return True
        if attempt < 2:
            time.sleep(0.2)  # transient Windows file lock; retry
    return not os.path.lexists(dest)


def _prepare_fresh_dest(dest: Path, settings: Settings, report) -> Path:
    """Return a path `git clone` can actually clone into.

    A leftover non-empty cache folder (junk without .git, corrupt
    .git, read-only pack files from an interrupted/copied clone) is
    removed first. If it still cannot be removed (e.g. a file is held
    open on Windows), fall back to a fresh unique sibling cache dir
    instead of failing the connection.
    """
    if not os.path.lexists(dest):
        return dest
    if _remove_cache_tree(dest, settings):
        return dest
    for suffix in range(2, 100):
        candidate = dest.with_name(f"{dest.name}__{suffix}")
        if not os.path.lexists(candidate):
            report("clone", f"Could not clear leftover cache folder "
                            f"{dest.name}; cloning into {candidate.name} "
                            "instead…")
            return candidate
        if _remove_cache_tree(candidate, settings):
            return candidate
    candidate = dest.with_name(f"{dest.name}__{int(time.time())}")
    report("clone", f"Could not clear leftover cache folder {dest.name}; "
                    f"cloning into {candidate.name} instead…")
    return candidate


def _fresh_clone(ref: RepoRef, settings: Settings, dest: Path,
                 branch: str | None, report) -> Path:
    """Clone fresh, clearing any leftover cache folder first.

    Returns the path actually cloned into — normally dest, but a
    unique sibling if a leftover folder could not be removed.
    """
    dest = _prepare_fresh_dest(dest, settings, report)
    report("clone", f"Cloning public repo {ref.full_name} "
                    f"(depth {settings.clone_depth})…")
    try:
        git_run(clone_args(ref.clone_url, dest, settings),
                timeout=settings.clone_timeout_s)
        # Before ANY checkout: disable hooks in the new clone, then
        # check out the requested/default branch (origin/HEAD exists
        # even with --no-checkout).
        _harden_hooks(dest, settings)
        target = branch or default_branch(dest, settings)
        checkout_branch(dest, target, settings)
    except RepoError:
        _remove_cache_tree(dest, settings)
        raise
    return dest


def _update_cached(ref: RepoRef, settings: Settings, dest: Path,
                   branch: str | None) -> None:
    _clear_stale_locks(dest, settings)
    _harden_hooks(dest, settings)
    git_run(["-C", str(dest), "fetch", "--depth", str(settings.clone_depth),
             "--no-tags", "origin",
             "+refs/heads/*:refs/remotes/origin/*"],
            timeout=settings.clone_timeout_s)
    target = branch or default_branch(dest, settings)
    checkout_branch(dest, target, settings)


def clone_or_update(ref: RepoRef, settings: Settings,
                    branch: str | None = None, progress=None) -> Path:
    """Clone (depth-limited) or fetch+reset an existing cached clone."""
    def report(stage: str, message: str) -> None:
        if progress:
            progress(stage, message)

    settings.ensure_dirs()
    dest = repo_path(settings, ref)
    if branch:
        validate_branch(branch)

    if (dest / ".git").is_dir() and _is_managed_cache(dest, settings):
        report("fetch", f"Updating cached clone of {ref.full_name}…")
        try:
            _update_cached(ref, settings, dest, branch)
        except RepoError as exc:
            if _is_lock_error(exc):
                # A lock appeared/was missed (e.g. refs lock created by
                # the fetch itself): clean stale locks and retry once.
                _clear_stale_locks(dest, settings)
                try:
                    _update_cached(ref, settings, dest, branch)
                    exc = None
                except RepoError as retry_exc:
                    exc = retry_exc
            if exc is not None:
                if not _looks_corrupt(exc):
                    raise exc
                # The cache is only a disposable copy of a public repo:
                # if it is corrupt/unusable, drop it and clone fresh.
                report("clone", "Cached clone was unusable "
                                f"({exc}); re-cloning {ref.full_name} fresh…")
                dest = _fresh_clone(ref, settings, dest, branch, report)
    else:
        dest = _fresh_clone(ref, settings, dest, branch, report)

    report("verify", "Checking repository size and file tree…")
    count = _tracked_file_count(dest, settings)
    if count > settings.max_repo_files:
        raise RepoError(
            f"Repository has {count} tracked files, above the "
            f"{settings.max_repo_files} limit for this version. "
            "Try a smaller Android project repo.", status=413)
    report("ready", f"{ref.full_name} ready ({count} tracked files).")
    return dest


def default_branch(path: Path, settings: Settings) -> str:
    try:
        out = git_run(["-C", str(path), "symbolic-ref", "--short",
                       "refs/remotes/origin/HEAD"],
                      timeout=settings.git_timeout_s).strip()
        if out.startswith("origin/"):
            return out[len("origin/"):]
    except RepoError:
        pass
    branches = list_branches(path, settings)
    for preferred in ("main", "master"):
        if preferred in branches:
            return preferred
    return branches[0] if branches else "main"


def list_branches(path: Path, settings: Settings) -> list[str]:
    out = git_run(["-C", str(path), "branch", "-r",
                   "--format=%(refname:short)"], timeout=settings.git_timeout_s)
    branches = []
    for line in out.splitlines():
        name = line.strip()
        if name.startswith("origin/") and name != "origin/HEAD":
            branches.append(name[len("origin/"):])
    return sorted(set(branches))


def current_branch(path: Path, settings: Settings) -> str:
    try:
        return git_run(["-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"],
                       timeout=settings.git_timeout_s).strip()
    except RepoError:
        return default_branch(path, settings)


def checkout_branch(path: Path, branch: str, settings: Settings) -> None:
    """Reset the cached clone to origin/<branch> (cache is disposable)."""
    validate_branch(branch)
    _clear_stale_locks(path, settings)
    _harden_hooks(path, settings)
    git_run(["-C", str(path), "checkout", "-B", branch, f"origin/{branch}"],
            timeout=settings.git_timeout_s)
    git_run(["-C", str(path), "reset", "--hard", f"origin/{branch}"],
            timeout=settings.git_timeout_s)


def head_sha(path: Path, settings: Settings, ref: str = "HEAD") -> str:
    return git_run(["-C", str(path), "rev-parse", ref],
                   timeout=settings.git_timeout_s).strip()


def ls_remote_head(clone_url: str, branch: str, settings: Settings) -> str | None:
    """Remote branch head SHA without fetching (watch-mode polling)."""
    validate_branch(branch)
    out = git_run(["ls-remote", clone_url, f"refs/heads/{branch}"],
                  timeout=settings.git_timeout_s)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == f"refs/heads/{branch}":
            return parts[0]
    return None


def recent_commits(path: Path, settings: Settings, branch: str | None = None,
                   limit: int = 30) -> list[dict]:
    ref = branch or "HEAD"
    if branch:
        validate_branch(branch)
        ref = f"origin/{branch}"
    fmt = "%H%x1f%h%x1f%an%x1f%ad%x1f%s"
    out = git_run(["-C", str(path), "log", ref, f"-{max(1, min(limit, 200))}",
                   f"--pretty=format:{fmt}", "--date=iso-strict"],
                  timeout=settings.git_timeout_s)
    commits = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f")
        if len(parts) == 5:
            commits.append({"sha": parts[0], "short_sha": parts[1],
                            "author": parts[2], "date": parts[3],
                            "message": parts[4]})
    return commits


def commit_parents(path: Path, settings: Settings, sha: str) -> list[str]:
    validate_sha(sha)
    out = git_run(["-C", str(path), "rev-list", "--parents", "-n", "1", sha],
                  timeout=settings.git_timeout_s).strip()
    parts = out.split()
    return parts[1:] if len(parts) > 1 else []


def commit_changed_files(path: Path, settings: Settings,
                         sha: str) -> list[dict]:
    """Changed files of a commit vs its first parent (root commit handled)."""
    validate_sha(sha)
    parents = commit_parents(path, settings, sha)
    if parents:
        out = git_run(["-C", str(path), "diff", "--name-status",
                       parents[0], sha], timeout=settings.git_timeout_s)
    else:
        out = git_run(["-C", str(path), "diff-tree", "--root",
                       "--no-commit-id", "--name-status", "-r", sha],
                      timeout=settings.git_timeout_s)
    changed = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0].strip()
        file_path = parts[-1].strip()
        changed.append({"path": file_path, "status": status})
    return changed


def commit_diff(path: Path, settings: Settings, sha: str,
                max_chars: int = 60_000) -> dict:
    validate_sha(sha)
    parents = commit_parents(path, settings, sha)
    if parents:
        stat = git_run(["-C", str(path), "diff", "--stat", parents[0], sha],
                       timeout=settings.git_timeout_s)
        diff = git_run(["-C", str(path), "diff", parents[0], sha],
                       timeout=settings.git_timeout_s)
    else:
        stat = git_run(["-C", str(path), "show", "--stat", "--format=", sha],
                       timeout=settings.git_timeout_s)
        diff = git_run(["-C", str(path), "show", "--format=", sha],
                       timeout=settings.git_timeout_s)
    truncated = len(diff) > max_chars
    return {"stat": stat.strip(), "diff": diff[:max_chars],
            "diff_truncated": truncated}


def file_tree_stats(path: Path, settings: Settings) -> dict:
    out = git_run(["-C", str(path), "ls-files"], timeout=settings.git_timeout_s)
    files = [line.strip() for line in out.splitlines() if line.strip()]
    by_ext: dict[str, int] = {}
    for f in files:
        ext = Path(f).suffix.lower() or "(none)"
        by_ext[ext] = by_ext.get(ext, 0) + 1
    tests = [f for f in files
             if ("/test/" in f or "/androidTest/" in f)
             and f.endswith((".java", ".kt"))]
    return {
        "tracked_files": len(files),
        "java_files": by_ext.get(".java", 0),
        "kotlin_files": by_ext.get(".kt", 0),
        "xml_files": by_ext.get(".xml", 0),
        "test_files": len(tests),
        "by_extension": dict(sorted(by_ext.items(), key=lambda kv: -kv[1])[:12]),
    }
