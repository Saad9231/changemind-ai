"""Runtime configuration for ChangeMind AI v1.0.

Everything is overridable through environment variables (see .env.example).
Defaults are chosen so `uvicorn changemind.api:app` works with zero setup.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass
class Settings:
    data_dir: Path
    clone_depth: int = 200          # enough history for co-change scoring
    clone_timeout_s: int = 240
    git_timeout_s: int = 60
    max_repo_files: int = 30000     # tracked files in a cloned repo
    max_scan_files: int = 8000      # .java/.kt/.xml files actually parsed
    max_file_bytes: int = 512_000   # skip parsing files larger than this
    max_zip_bytes: int = 200 * 1024 * 1024
    watch_poll_seconds: int = 30
    watch_min_poll_seconds: int = 10
    # Semantic backend: "tfidf" (default, light) or "codebert" (optional
    # sentence-transformers install; falls back to TF-IDF if unavailable).
    semantic_backend: str = "tfidf"
    semantic_model: str = ""
    # Upload limits (ZIP or loose files from the dashboard).
    max_upload_bytes: int = 100 * 1024 * 1024
    max_upload_files: int = 5000
    max_upload_total_bytes: int = 500 * 1024 * 1024

    @property
    def repos_dir(self) -> Path:
        return self.data_dir / "repos"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "changemind.db"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def embedding_cache_dir(self) -> Path:
        return self.data_dir / "embedding-cache"

    def ensure_dirs(self) -> None:
        self.repos_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    data_dir = Path(os.environ.get("CHANGEMIND_DATA_DIR") or (ROOT / "data"))
    if not data_dir.is_absolute():
        data_dir = (ROOT / data_dir).resolve()
    settings = Settings(
        data_dir=data_dir,
        clone_depth=_int_env("CHANGEMIND_CLONE_DEPTH", 200),
        clone_timeout_s=_int_env("CHANGEMIND_CLONE_TIMEOUT", 240),
        max_repo_files=_int_env("CHANGEMIND_MAX_REPO_FILES", 30000),
        max_scan_files=_int_env("CHANGEMIND_MAX_SCAN_FILES", 8000),
        max_file_bytes=_int_env("CHANGEMIND_MAX_FILE_BYTES", 512_000),
        watch_poll_seconds=max(10, _int_env("CHANGEMIND_WATCH_POLL_SECONDS", 30)),
        semantic_backend=(os.environ.get("CHANGEMIND_SEMANTIC") or "tfidf").strip().lower(),
        semantic_model=(os.environ.get("CHANGEMIND_CODEBERT_MODEL") or "").strip(),
        max_upload_bytes=_int_env("CHANGEMIND_MAX_UPLOAD_BYTES", 100 * 1024 * 1024),
        max_upload_files=_int_env("CHANGEMIND_MAX_UPLOAD_FILES", 5000),
    )
    settings.ensure_dirs()
    return settings
