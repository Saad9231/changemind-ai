"""SQLite persistence: connected repos, analysis history, watch settings.

Plain sqlite3 layer, create-if-not-exists schema, no ORM. One short-lived
connection per operation keeps it safe with FastAPI's threadpool.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner TEXT NOT NULL,
    repo TEXT NOT NULL,
    html_url TEXT NOT NULL,
    clone_url TEXT NOT NULL,
    local_path TEXT NOT NULL,
    default_branch TEXT NOT NULL DEFAULT 'main',
    current_branch TEXT NOT NULL DEFAULT 'main',
    head_sha TEXT NOT NULL DEFAULT '',
    watch_enabled INTEGER NOT NULL DEFAULT 0,
    watch_branch TEXT NOT NULL DEFAULT 'main',
    watch_interval_s INTEGER NOT NULL DEFAULT 30,
    last_checked_at TEXT,
    last_seen_sha TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(owner, repo)
);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id INTEGER REFERENCES repos(id) ON DELETE SET NULL,
    source TEXT NOT NULL,               -- github | local | zip | sample
    repo_full_name TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    commit_message TEXT NOT NULL DEFAULT '',
    trigger TEXT NOT NULL DEFAULT 'manual',  -- manual | watch | latest
    summary_json TEXT NOT NULL DEFAULT '{}',
    report_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analyses_repo ON analyses(repo_id, id DESC);
"""

_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    # -- repos -------------------------------------------------------------
    def upsert_repo(self, owner: str, repo: str, html_url: str, clone_url: str,
                    local_path: str, default_branch: str, current_branch: str,
                    head_sha: str) -> dict:
        now = _now()
        with _LOCK, self._connect() as conn:
            conn.execute(
                """INSERT INTO repos (owner, repo, html_url, clone_url, local_path,
                       default_branch, current_branch, head_sha, watch_branch,
                       last_seen_sha, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(owner, repo) DO UPDATE SET
                       html_url=excluded.html_url, clone_url=excluded.clone_url,
                       local_path=excluded.local_path,
                       default_branch=excluded.default_branch,
                       current_branch=excluded.current_branch,
                       head_sha=excluded.head_sha, updated_at=excluded.updated_at""",
                (owner, repo, html_url, clone_url, local_path, default_branch,
                 current_branch, head_sha, current_branch, head_sha, now, now))
            conn.commit()
        return self.get_repo_by_name(owner, repo)

    def get_repo(self, repo_id: int) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM repos WHERE id = ?",
                               (repo_id,)).fetchone()
        return dict(row) if row else None

    def get_repo_by_name(self, owner: str, repo: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM repos WHERE owner = ? AND repo = ?",
                (owner, repo)).fetchone()
        return dict(row) if row else None

    def list_repos(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM repos ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def update_repo_state(self, repo_id: int, **fields) -> dict | None:
        allowed = {"current_branch", "head_sha", "watch_enabled", "watch_branch",
                   "watch_interval_s", "last_checked_at", "last_seen_sha",
                   "default_branch", "local_path"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_repo(repo_id)
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{k} = ?" for k in updates)
        with _LOCK, self._connect() as conn:
            conn.execute(f"UPDATE repos SET {assignments} WHERE id = ?",
                         (*updates.values(), repo_id))
            conn.commit()
        return self.get_repo(repo_id)

    def delete_repo(self, repo_id: int) -> bool:
        with _LOCK, self._connect() as conn:
            cursor = conn.execute("DELETE FROM repos WHERE id = ?", (repo_id,))
            conn.commit()
            return cursor.rowcount > 0

    # -- analyses ----------------------------------------------------------
    def save_analysis(self, report: dict, repo_id: int | None = None,
                      source: str = "github", repo_full_name: str = "",
                      branch: str = "", commit_sha: str = "",
                      commit_message: str = "", trigger: str = "manual") -> int:
        summary = report.get("summary", {})
        with _LOCK, self._connect() as conn:
            cursor = conn.execute(
                """INSERT INTO analyses (repo_id, source, repo_full_name, branch,
                       commit_sha, commit_message, trigger, summary_json,
                       report_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (repo_id, source, repo_full_name, branch, commit_sha,
                 commit_message, trigger, json.dumps(summary),
                 json.dumps(report), _now()))
            conn.commit()
            return int(cursor.lastrowid)

    def list_analyses(self, repo_id: int | None = None,
                      limit: int = 50) -> list[dict]:
        query = ("SELECT id, repo_id, source, repo_full_name, branch, commit_sha,"
                 " commit_message, trigger, summary_json, created_at"
                 " FROM analyses")
        params: list = []
        if repo_id is not None:
            query += " WHERE repo_id = ?"
            params.append(repo_id)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["summary"] = json.loads(item.pop("summary_json") or "{}")
            result.append(item)
        return result

    def get_analysis(self, analysis_id: int) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM analyses WHERE id = ?",
                               (analysis_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["summary"] = json.loads(item.pop("summary_json") or "{}")
        item["report"] = json.loads(item.pop("report_json") or "{}")
        return item

    def delete_analysis(self, analysis_id: int) -> bool:
        with _LOCK, self._connect() as conn:
            cursor = conn.execute("DELETE FROM analyses WHERE id = ?",
                                  (analysis_id,))
            conn.commit()
            return cursor.rowcount > 0
