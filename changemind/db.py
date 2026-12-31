"""SQLite persistence: connected repos, analysis history, watch settings.

Plain sqlite3 layer, create-if-not-exists schema, no ORM. One short-lived
connection per operation keeps it safe with FastAPI's threadpool.

Privacy: every repo/analysis row belongs to a browser session
(``session_id``). API reads always pass the caller's session, so one
user never sees another user's connected repos or history. Rows from
before session support have ``session_id`` NULL ("legacy") and are not
shown to any session. Unscoped calls (``session_id=None``) are for
internal use only (live-watch loop, tests); the API never makes them.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

_REPOS_TABLE = """
CREATE TABLE {name} (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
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
    UNIQUE(session_id, owner, repo)
)
"""

_SCHEMA = (
    _REPOS_TABLE.format(name="IF NOT EXISTS repos") + """;
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT,
    repo_id INTEGER REFERENCES repos(id) ON DELETE SET NULL,
    source TEXT NOT NULL,               -- github | local | zip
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
""")

_LOCK = threading.Lock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
        return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Add session scoping to databases created before it existed.

        Legacy rows keep session_id NULL and stay hidden from every
        session. The old UNIQUE(owner, repo) constraint would also stop
        two sessions connecting the same public repo, so the repos
        table is rebuilt with UNIQUE(session_id, owner, repo), keeping
        row ids (analyses.repo_id references stay valid).
        """
        if "session_id" not in self._columns(conn, "analyses"):
            conn.execute("ALTER TABLE analyses ADD COLUMN session_id TEXT")
        if "session_id" not in self._columns(conn, "repos"):
            conn.execute("ALTER TABLE repos ADD COLUMN session_id TEXT")
        legacy_unique = False
        for index in conn.execute("PRAGMA index_list(repos)"):
            if not index[2]:  # not unique
                continue
            cols = [r[2] for r in
                    conn.execute(f"PRAGMA index_info({index[1]})")]
            if cols == ["owner", "repo"]:
                legacy_unique = True
        if legacy_unique:
            columns = ", ".join(self._columns(conn, "repos"))
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                conn.execute("ALTER TABLE repos RENAME TO repos_legacy")
                conn.execute(_REPOS_TABLE.format(name="repos"))
                conn.execute(
                    f"INSERT INTO repos ({columns}) "
                    f"SELECT {columns} FROM repos_legacy")
                conn.execute("DROP TABLE repos_legacy")
            finally:
                conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(
            "CREATE INDEX IF NOT EXISTS idx_analyses_session "
            "ON analyses(session_id, id DESC);"
            "CREATE INDEX IF NOT EXISTS idx_repos_session "
            "ON repos(session_id, id DESC);")
        conn.commit()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    # -- repos -------------------------------------------------------------
    def upsert_repo(self, owner: str, repo: str, html_url: str, clone_url: str,
                    local_path: str, default_branch: str, current_branch: str,
                    head_sha: str, session_id: str | None = None) -> dict:
        now = _now()
        with _LOCK, self._connect() as conn:
            conn.execute(
                """INSERT INTO repos (session_id, owner, repo, html_url,
                       clone_url, local_path, default_branch, current_branch,
                       head_sha, watch_branch, last_seen_sha, created_at,
                       updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id, owner, repo) DO UPDATE SET
                       html_url=excluded.html_url, clone_url=excluded.clone_url,
                       local_path=excluded.local_path,
                       default_branch=excluded.default_branch,
                       current_branch=excluded.current_branch,
                       head_sha=excluded.head_sha, updated_at=excluded.updated_at""",
                (session_id, owner, repo, html_url, clone_url, local_path,
                 default_branch, current_branch, head_sha, current_branch,
                 head_sha, now, now))
            conn.commit()
        return self.get_repo_by_name(owner, repo, session_id=session_id)

    def get_repo(self, repo_id: int,
                 session_id: str | None = None) -> dict | None:
        query = "SELECT * FROM repos WHERE id = ?"
        params: list = [repo_id]
        if session_id is not None:
            query += " AND session_id = ?"
            params.append(session_id)
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        return dict(row) if row else None

    def get_repo_by_name(self, owner: str, repo: str,
                         session_id: str | None = None) -> dict | None:
        query = "SELECT * FROM repos WHERE owner = ? AND repo = ?"
        params: list = [owner, repo]
        if session_id is not None:
            query += " AND session_id = ?"
            params.append(session_id)
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        return dict(row) if row else None

    def find_cached_clone_path(self, owner: str, repo: str) -> str | None:
        """Internal only: reuse an on-disk clone another session fetched.

        The cached files are shared for speed, but the repo entry and
        its history are never shown across sessions.
        """
        with self._connect() as conn:
            row = conn.execute(
                "SELECT local_path FROM repos WHERE owner = ? AND repo = ?"
                " ORDER BY updated_at DESC LIMIT 1",
                (owner, repo)).fetchone()
        return row[0] if row else None

    def list_repos(self, session_id: str | None = None) -> list[dict]:
        """Session-scoped list; unscoped (None) is internal watch use."""
        query = "SELECT * FROM repos"
        params: list = []
        if session_id is not None:
            query += " WHERE session_id = ?"
            params.append(session_id)
        query += " ORDER BY updated_at DESC"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def count_repos_with_path(self, local_path: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM repos WHERE local_path = ?",
                (local_path,)).fetchone()
        return int(row[0])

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

    def delete_repo(self, repo_id: int,
                    session_id: str | None = None) -> bool:
        query = "DELETE FROM repos WHERE id = ?"
        params: list = [repo_id]
        if session_id is not None:
            query += " AND session_id = ?"
            params.append(session_id)
        with _LOCK, self._connect() as conn:
            cursor = conn.execute(query, params)
            conn.commit()
            return cursor.rowcount > 0

    # -- analyses ----------------------------------------------------------
    def save_analysis(self, report: dict, repo_id: int | None = None,
                      source: str = "github", repo_full_name: str = "",
                      branch: str = "", commit_sha: str = "",
                      commit_message: str = "", trigger: str = "manual",
                      session_id: str | None = None) -> int:
        summary = report.get("summary", {})
        with _LOCK, self._connect() as conn:
            cursor = conn.execute(
                """INSERT INTO analyses (session_id, repo_id, source,
                       repo_full_name, branch, commit_sha, commit_message,
                       trigger, summary_json, report_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, repo_id, source, repo_full_name, branch,
                 commit_sha, commit_message, trigger, json.dumps(summary),
                 json.dumps(report), _now()))
            conn.commit()
            return int(cursor.lastrowid)

    def list_analyses(self, repo_id: int | None = None,
                      limit: int = 50,
                      session_id: str | None = None) -> list[dict]:
        query = ("SELECT id, repo_id, source, repo_full_name, branch, commit_sha,"
                 " commit_message, trigger, summary_json, created_at"
                 " FROM analyses")
        clauses: list[str] = []
        params: list = []
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if repo_id is not None:
            clauses.append("repo_id = ?")
            params.append(repo_id)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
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

    def get_analysis(self, analysis_id: int,
                     session_id: str | None = None) -> dict | None:
        query = "SELECT * FROM analyses WHERE id = ?"
        params: list = [analysis_id]
        if session_id is not None:
            query += " AND session_id = ?"
            params.append(session_id)
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        if not row:
            return None
        item = dict(row)
        item.pop("session_id", None)
        item["summary"] = json.loads(item.pop("summary_json") or "{}")
        item["report"] = json.loads(item.pop("report_json") or "{}")
        return item

    def delete_analysis(self, analysis_id: int,
                        session_id: str | None = None) -> bool:
        query = "DELETE FROM analyses WHERE id = ?"
        params: list = [analysis_id]
        if session_id is not None:
            query += " AND session_id = ?"
            params.append(session_id)
        with _LOCK, self._connect() as conn:
            cursor = conn.execute(query, params)
            conn.commit()
            return cursor.rowcount > 0

    def clear_session(self, session_id: str) -> dict:
        """Delete one session's visible repos, history and watch state.

        Cached clones stay on disk (another session may be using the
        same public repo); only this session's records are removed.
        """
        with _LOCK, self._connect() as conn:
            analyses = conn.execute(
                "DELETE FROM analyses WHERE session_id = ?",
                (session_id,)).rowcount
            repos = conn.execute(
                "DELETE FROM repos WHERE session_id = ?",
                (session_id,)).rowcount
            conn.commit()
        return {"repos_removed": repos, "analyses_removed": analyses}
