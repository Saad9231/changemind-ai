"""Live-watch: polling-based near-real-time monitoring of public repos.

Watch mode periodically checks the watched branch for a new head
commit; when one appears it updates the local copy and analyzes the
new commit automatically. Default interval 30s, configurable per repo.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from .errors import (ANALYSIS_FAILED_MESSAGE, NETWORK_MESSAGE,
                     user_message_for_exception)

log = logging.getLogger("changemind.watch")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class WatchManager:
    """Polls watched repos; calls on_new_commit(repo, new_sha) on change.

    ls_remote_fn(clone_url, branch) -> sha|None is injectable for tests.
    """

    def __init__(self, db, ls_remote_fn, on_new_commit):
        self.db = db
        self.ls_remote_fn = ls_remote_fn
        self.on_new_commit = on_new_commit
        self._status: dict[int, dict] = {}
        self._last_poll: dict[int, float] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # -- single check (also used directly by tests / manual refresh) -------
    def check_repo(self, repo: dict) -> dict:
        repo_id = repo["id"]
        branch = repo.get("watch_branch") or repo.get("current_branch") or "main"
        status = self._status.setdefault(repo_id, {})
        status.update({"watching": bool(repo.get("watch_enabled")),
                       "branch": branch})
        try:
            remote_sha = self.ls_remote_fn(repo["clone_url"], branch)
        except Exception as exc:  # a failed check must not kill the watcher
            message = user_message_for_exception(exc, NETWORK_MESSAGE)
            status.update({"last_checked_at": _now(), "error": message})
            self.db.update_repo_state(repo_id, last_checked_at=_now())
            log.warning("watch check failed for %s/%s: %s",
                        repo.get("owner"), repo.get("repo"),
                        getattr(exc, "detail", "") or exc)
            return {"repo_id": repo_id, "changed": False, "error": message}

        status.update({"last_checked_at": _now(), "latest_sha": remote_sha,
                       "error": None})
        self.db.update_repo_state(repo_id, last_checked_at=_now())
        last_seen = repo.get("last_seen_sha") or repo.get("head_sha") or ""
        if remote_sha and last_seen and remote_sha != last_seen:
            log.info("new commit on %s/%s@%s: %s",
                     repo.get("owner"), repo.get("repo"), branch, remote_sha[:8])
            try:
                analysis_id = self.on_new_commit(repo, remote_sha)
            except Exception as exc:
                message = user_message_for_exception(
                    exc, ANALYSIS_FAILED_MESSAGE)
                status.update({"error": message})
                log.exception("auto-analysis failed for repo %s", repo_id)
                return {"repo_id": repo_id, "changed": True,
                        "new_sha": remote_sha, "error": message}
            self.db.update_repo_state(repo_id, last_seen_sha=remote_sha,
                                      head_sha=remote_sha)
            status.update({"last_event_at": _now(), "last_event_sha": remote_sha,
                           "last_analysis_id": analysis_id})
            return {"repo_id": repo_id, "changed": True,
                    "new_sha": remote_sha, "analysis_id": analysis_id}
        if remote_sha and not last_seen:
            self.db.update_repo_state(repo_id, last_seen_sha=remote_sha)
        return {"repo_id": repo_id, "changed": False, "latest_sha": remote_sha}

    def status(self, repo_id: int) -> dict:
        repo = self.db.get_repo(repo_id) or {}
        base = dict(self._status.get(repo_id, {}))
        base.update({
            "repo_id": repo_id,
            "watching": bool(repo.get("watch_enabled")),
            "branch": repo.get("watch_branch"),
            "interval_s": repo.get("watch_interval_s"),
            "last_checked_at": base.get("last_checked_at")
                               or repo.get("last_checked_at"),
            "latest_sha": base.get("latest_sha") or repo.get("last_seen_sha"),
            "mode": "Checking for new commits automatically.",
        })
        return base

    # -- background loop -----------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True,
                                        name="changemind-watch")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                for repo in self.db.list_repos():
                    if not repo.get("watch_enabled"):
                        continue
                    interval = max(10, int(repo.get("watch_interval_s") or 30))
                    last = self._last_poll.get(repo["id"], 0.0)
                    if now - last >= interval:
                        self._last_poll[repo["id"]] = now
                        self.check_repo(repo)
            except Exception:
                log.exception("watch loop error")
            self._stop.wait(2.0)
