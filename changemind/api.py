"""ChangeMind AI v1.0.4 backend — FastAPI.

Run:  uvicorn changemind.api:app --reload --port 8000
Then open http://127.0.0.1:8000/ for the dashboard.

Real GitHub repositories (public, or private through a configured
GitHub App) are cloned depth-limited and analyzed with real commit
data; uploaded Android projects are analyzed the same way. Code is
only read as text; it is never executed. See README.md and
docs/github-app-setup.md for the security model.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import tempfile
import threading
from pathlib import Path
from datetime import datetime, timezone

from . import __version__
from .analyzer import analyze_project
from .config import ROOT, Settings, load_settings
from .db import Database
from .errors import (ANALYSIS_FAILED_MESSAGE, GENERIC_FAILED_MESSAGE,
                     PREPARE_FAILED_MESSAGE, sanitize_user_message,
                     user_message_for_exception)
from .github_repos import (RepoError, RepoRef, checkout_branch, clone_or_update,
                           commit_changed_files, commit_diff, current_branch,
                           default_branch, file_tree_stats, git_run, head_sha,
                           list_branches, ls_remote_head, parse_github_url,
                           recent_commits, remove_cached_clone,
                           validate_branch, validate_sha)
from .github_app import (GitHubAppClient, GitHubAppConfig, GitHubAppError,
                         build_pr_comment, parse_webhook_event,
                         verify_webhook_signature)
from .history import GitError
from .pdf_report import build_pdf_report, report_filename
from .semantic import semantic_backend_status
from .uploads import (UploadError, clear_session_uploads,
                      remove_upload_files, store_files_upload,
                      store_zip_upload, upload_payload)
from .watch import WatchManager

try:
    from fastapi import (Depends, FastAPI, File, Form, Header, HTTPException,
                         Query, Request, UploadFile)
    from fastapi.exceptions import RequestValidationError
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import (FileResponse, JSONResponse, Response,
                                   StreamingResponse)
    from pydantic import BaseModel, Field
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "FastAPI is not installed. From the project folder run: "
        "py -m pip install -r requirements.txt "
        "(the CLI works without it: python -m changemind --help)"
    ) from exc

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("changemind.api")

FRONTEND = ROOT / "frontend" / "index.html"

_settings: Settings | None = None
_db: Database | None = None
_watch: WatchManager | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def get_db() -> Database:
    global _db
    if _db is None:
        _db = Database(get_settings().db_path)
    return _db


def _semantic_kwargs() -> dict:
    settings = get_settings()
    return {"semantic_backend": settings.semantic_backend,
            "semantic_model": settings.semantic_model or None,
            "embedding_cache_dir": settings.embedding_cache_dir}


def _github_app_config() -> GitHubAppConfig | None:
    return GitHubAppConfig.from_env()


def _github_app_status() -> dict:
    config = _github_app_config()
    return {
        "configured": config is not None,
        "webhook_configured": bool(config and config.webhook_secret),
        "pr_comments": bool(config and config.pr_comments_enabled),
        "setup_doc": "docs/github-app-setup.md",
    }


def _installation_token(owner: str, repo: str) -> str:
    """Short-lived GitHub App token, or a professional setup error."""
    config = _github_app_config()
    if config is None:
        raise RepoError(
            "Private repositories need a GitHub App. Follow "
            "docs/github-app-setup.md to configure one, then try again.",
            status=501, kind="github_app_not_configured")
    try:
        return GitHubAppClient(config).token_for_repo(owner, repo)
    except GitHubAppError as exc:
        raise RepoError(exc.user_message, status=502,
                        detail=exc.detail, kind="github_app") from exc


def _token_if_private(repo: dict) -> str | None:
    if repo.get("is_private"):
        return _installation_token(repo["owner"], repo["repo"])
    return None


def _ls_remote(url: str, branch: str) -> str | None:
    settings = get_settings()
    try:
        return ls_remote_head(url, branch, settings)
    except RepoError:
        config = _github_app_config()
        if config is None:
            raise
        ref = parse_github_url(url)
        token = _installation_token(ref.owner, ref.repo)
        return ls_remote_head(url, branch, settings, access_token=token)


def _watch_on_new_commit(repo: dict, new_sha: str) -> int:
    """Fetch the watched branch and auto-analyze its new head commit."""
    settings = get_settings()
    ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
    branch = repo.get("watch_branch") or repo.get("current_branch") or "main"
    path = clone_or_update(ref, settings, branch=branch,
                           cached_path=Path(repo["local_path"]),
                           access_token=_token_if_private(repo))
    if str(path) != repo["local_path"]:
        get_db().update_repo_state(repo["id"], local_path=str(path))
    result = _analyze_repo_commit(repo["id"], path, new_sha, branch,
                                  weights=None, top=50, trigger="watch")
    return result["analysis_id"]


def get_watch() -> WatchManager:
    global _watch
    if _watch is None:
        settings = get_settings()
        _watch = WatchManager(
            get_db(),
            ls_remote_fn=_ls_remote,
            on_new_commit=_watch_on_new_commit)
    return _watch


def reset_state_for_tests(data_dir: Path) -> None:
    """Point settings/DB/watch at an isolated data dir (tests only)."""
    global _settings, _db, _watch
    if _watch is not None:
        _watch.stop()
    _settings = Settings(data_dir=Path(data_dir))
    _settings.ensure_dirs()
    _db = Database(_settings.db_path)
    _watch = None


app = FastAPI(title="ChangeMind AI", version=__version__,
              description="Hybrid semantic + structural change impact "
                          "analysis for Android apps, with real-time "
                          "public GitHub repository monitoring.")
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"http://(127\.0\.0\.1|localhost)(:\d+)?",
    allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
def _startup() -> None:
    get_settings()
    get_db()
    get_watch().start()
    log.info("ChangeMind AI v%s ready; data dir %s",
             __version__, get_settings().data_dir)


@app.exception_handler(RepoError)
async def _repo_error_handler(_request, exc: RepoError):
    if exc.detail:
        log.warning("repository error (%s): %s", exc.kind, exc.detail)
    message = sanitize_user_message(exc.user_message,
                                    PREPARE_FAILED_MESSAGE)
    return JSONResponse(status_code=exc.status,
                        content={"detail": message, "error": message})


@app.exception_handler(GitHubAppError)
async def _github_app_error_handler(_request, exc: GitHubAppError):
    log.warning("github app error: %s", exc.detail or exc)
    message = sanitize_user_message(exc.user_message,
                                    GENERIC_FAILED_MESSAGE)
    return JSONResponse(status_code=502,
                        content={"detail": message, "error": message})


@app.exception_handler(UploadError)
async def _upload_error_handler(_request, exc: UploadError):
    message = sanitize_user_message(exc.user_message,
                                    GENERIC_FAILED_MESSAGE)
    return JSONResponse(status_code=exc.status,
                        content={"detail": message, "error": message})


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(_request, exc: RequestValidationError):
    log.warning("request validation failed: %s", exc.errors())
    message = "Please check the information you entered and try again."
    return JSONResponse(status_code=422,
                        content={"detail": message, "error": message})


@app.exception_handler(Exception)
async def _unhandled_error_handler(_request, exc: Exception):
    # Full diagnostics go to the server log only; clients always get
    # clean, professional copy with no paths or internal details.
    log.exception("unhandled API error")
    return JSONResponse(
        status_code=500,
        content={"detail": GENERIC_FAILED_MESSAGE,
                 "error": GENERIC_FAILED_MESSAGE})


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------
class ConnectRequest(BaseModel):
    url: str = Field(..., examples=["https://github.com/owner/repository"])
    branch: str | None = None
    private: bool = False


class UploadAnalyzeRequest(BaseModel):
    changed_files: list[str] = Field(default_factory=list)
    weights: dict[str, float] | None = None
    top: int = 50


class BranchRequest(BaseModel):
    branch: str


class AnalyzeRepoRequest(BaseModel):
    commit_sha: str | None = None       # None = latest commit on branch
    branch: str | None = None
    changed_files: list[str] | None = None  # custom list overrides commit
    weights: dict[str, float] | None = None
    top: int = 50


class AnalyzeLocalRequest(BaseModel):
    project_path: str
    changed_files: list[str] = Field(default_factory=list)
    weights: dict[str, float] | None = None
    top: int = 50
    diff_range: str | None = None
    commit: str | None = None


class WatchRequest(BaseModel):
    enabled: bool
    branch: str | None = None
    interval_s: int | None = None


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
# History is private per browser session: the dashboard generates a
# random session id per tab (sessionStorage) and sends it on every API
# call. All repo/history/watch reads and writes are scoped to it, so
# another person opening the dashboard sees a fresh, empty workspace.
# This is session privacy, not account authentication.
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_SESSION_MESSAGE = ("Your browser session could not be verified. "
                    "Please refresh the page and try again.")


def _valid_session(value: str | None) -> str:
    if not value or not _SESSION_RE.match(value):
        raise HTTPException(status_code=400, detail=_SESSION_MESSAGE)
    return value


def require_session(
        x_changemind_session: str | None = Header(None)) -> str:
    return _valid_session(x_changemind_session)


def _repo_or_404(repo_id: int, session_id: str | None = None) -> dict:
    repo = get_db().get_repo(repo_id, session_id=session_id)
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found.")
    return repo


def _commit_info(path: Path, sha: str) -> dict:
    settings = get_settings()
    fmt = "%H%x1f%h%x1f%an%x1f%ad%x1f%s"
    out = git_run(["-C", str(path), "log", "-1", f"--pretty=format:{fmt}",
                   "--date=iso-strict", sha],
                  timeout=settings.git_timeout_s).strip()
    parts = out.split("\x1f")
    if len(parts) == 5:
        return {"sha": parts[0], "short_sha": parts[1], "author": parts[2],
                "date": parts[3], "message": parts[4]}
    return {"sha": sha, "short_sha": sha[:8], "author": "", "date": "",
            "message": ""}


def _repo_payload(repo: dict, include_commits: bool = True) -> dict:
    settings = get_settings()
    path = Path(repo["local_path"])
    payload = {key: value for key, value in repo.items()
               if key not in ("local_path", "session_id")}
    payload["full_name"] = f"{repo['owner']}/{repo['repo']}"
    payload["watch"] = get_watch().status(repo["id"])
    if path.is_dir():
        try:
            payload["branches"] = list_branches(path, settings)
            payload["stats"] = file_tree_stats(path, settings)
            if include_commits:
                payload["commits"] = recent_commits(
                    path, settings, branch=repo["current_branch"], limit=30)
        except RepoError as exc:
            log.warning("could not read connected repository %s: %s",
                        repo["id"], exc.detail or exc)
            payload["clone_error"] = sanitize_user_message(
                exc.user_message, PREPARE_FAILED_MESSAGE)
    else:
        payload["clone_error"] = (
            "This repository needs to be reconnected before it can be "
            "analyzed.")
    return payload


def _connect(url: str, branch: str | None, session_id: str,
             progress=None, private: bool = False) -> dict:
    settings = get_settings()
    if progress:
        progress("validate", "Validating repository…")
    ref = parse_github_url(url)
    token = _installation_token(ref.owner, ref.repo) if private else None
    # Reuse the on-disk clone if any session fetched it before (speed
    # only); the visible repo entry belongs to this session alone.
    cached_path = get_db().find_cached_clone_path(ref.owner, ref.repo)
    cached = Path(cached_path) if cached_path else None
    path = clone_or_update(ref, settings, branch=branch, progress=progress,
                           cached_path=cached, access_token=token)
    if progress:
        progress("metadata", "Loading repository details…")
    default = default_branch(path, settings)
    current = current_branch(path, settings)
    head = head_sha(path, settings)
    repo = get_db().upsert_repo(
        owner=ref.owner, repo=ref.repo, html_url=ref.html_url,
        clone_url=ref.clone_url, local_path=str(path),
        default_branch=default, current_branch=current, head_sha=head,
        session_id=session_id, is_private=private)
    if progress:
        progress("done", f"Connected to {ref.full_name}.")
    return _repo_payload(repo)


def _analyze_repo_commit(repo_id: int, path: Path, sha: str, branch: str,
                         weights, top: int, trigger: str,
                         progress=None) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id)
    validate_sha(sha)
    if progress:
        progress("diff", "Analyzing latest commit…"
                 if trigger == "latest" else "Analyzing selected commit…")
    changed_detail = commit_changed_files(path, settings, sha)
    diff = commit_diff(path, settings, sha)
    info = _commit_info(path, sha)
    try:
        report = analyze_project(
            path, changed_files=[c["path"] for c in changed_detail],
            weights=weights, top=top, diff_text=diff["diff"],
            progress=progress,
            max_scan_files=settings.max_scan_files,
            max_file_bytes=settings.max_file_bytes,
            # Empty-diff commits (e.g. merges with no first-parent
            # changes) return a graceful empty report instead of an
            # error. This also covers Live Watch auto-analysis.
            allow_empty_changed_files=True, **_semantic_kwargs())
    except (FileNotFoundError, ValueError, GitError) as exc:
        log.warning("analysis rejected for repo %s: %s", repo_id, exc)
        raise RepoError(
            user_message_for_exception(exc, ANALYSIS_FAILED_MESSAGE),
            status=422, detail=str(exc), kind="analysis") from exc
    except Exception as exc:
        log.exception("analysis failed for repo %s", repo_id)
        raise RepoError(ANALYSIS_FAILED_MESSAGE, status=500,
                        detail=repr(exc), kind="analysis") from exc
    report["repo"] = {"id": repo_id, "full_name": f"{repo['owner']}/{repo['repo']}",
                      "html_url": repo["html_url"], "branch": branch}
    report["commit"] = {**info, "changed_files_detail": changed_detail,
                        "diff_stat": diff["stat"], "diff": diff["diff"],
                        "diff_truncated": diff["diff_truncated"]}
    analysis_id = get_db().save_analysis(
        report, repo_id=repo_id, source="github",
        repo_full_name=f"{repo['owner']}/{repo['repo']}", branch=branch,
        commit_sha=info["sha"], commit_message=info["message"],
        trigger=trigger, session_id=repo.get("session_id"))
    report["analysis_id"] = analysis_id
    return report


def _sse(run_fn, fallback: str = GENERIC_FAILED_MESSAGE) -> StreamingResponse:
    """Run run_fn(progress) in a thread; stream progress + final result.

    Progress and error events are sanitized here as a final safeguard,
    so no internal detail can reach the client even if a caller passes
    an unpolished message.
    """
    events: queue.Queue = queue.Queue()

    def progress(stage: str, message: str) -> None:
        events.put({"type": "progress", "stage": stage,
                    "message": sanitize_user_message(message, "Working…")})

    def worker() -> None:
        try:
            result = run_fn(progress)
            events.put({"type": "result", "data": result})
        except RepoError as exc:
            if exc.detail:
                log.warning("streamed operation failed (%s): %s",
                            exc.kind, exc.detail)
            events.put({"type": "error",
                        "message": sanitize_user_message(exc.user_message,
                                                         fallback),
                        "status": exc.status})
        except HTTPException as exc:
            events.put({"type": "error",
                        "message": sanitize_user_message(exc.detail,
                                                         fallback),
                        "status": exc.status_code})
        except Exception:  # noqa: BLE001 - stream must report failures
            log.exception("streamed operation failed")
            events.put({"type": "error", "message": fallback,
                        "status": 500})
        finally:
            events.put(None)

    threading.Thread(target=worker, daemon=True).start()

    def stream():
        while True:
            event = events.get()
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


# --------------------------------------------------------------------------
# Dashboard / health / config
# --------------------------------------------------------------------------
@app.get("/")
def dashboard() -> FileResponse:
    if not FRONTEND.is_file():
        raise HTTPException(status_code=404,
                            detail="The dashboard is unavailable.")
    return FileResponse(FRONTEND, media_type="text/html")


@app.get("/health")
@app.get("/api/health")
def health(x_changemind_session: str | None = Header(None)) -> dict:
    session = (x_changemind_session
               if x_changemind_session
               and _SESSION_RE.match(x_changemind_session) else None)
    return {"status": "ok", "tool": "ChangeMind AI", "version": __version__,
            "repos_connected": (len(get_db().list_repos(session_id=session))
                                if session else 0)}


@app.get("/api/config")
def config() -> dict:
    settings = get_settings()
    return {
        "version": __version__,
        "clone_depth": settings.clone_depth,
        "max_repo_files": settings.max_repo_files,
        "max_scan_files": settings.max_scan_files,
        "watch_poll_seconds": settings.watch_poll_seconds,
        "default_weights": {"structural": 0.50, "semantic": 0.30,
                            "history": 0.20},
        "example_repo_url": "https://github.com/owner/repository",
        "security": "Repository and uploaded code is read as text and "
                    "never executed.",
        "semantic": semantic_backend_status(
            settings.semantic_backend, settings.semantic_model or None),
        "github_app": _github_app_status(),
        "uploads": {
            "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
            "max_upload_files": settings.max_upload_files,
        },
    }


@app.get("/api/evaluation")
def evaluation_results() -> dict:
    """Published benchmark results (docs/evaluation-results.json)."""
    path = ROOT / "docs" / "evaluation-results.json"
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Evaluation results are not available in this "
                   "installation.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("evaluation results file could not be read")
        raise HTTPException(
            status_code=500,
            detail="Evaluation results could not be loaded. "
                   "Please try again.") from None


# --------------------------------------------------------------------------
# Repositories
# --------------------------------------------------------------------------
@app.post("/api/repos/connect")
def connect_repo(request: ConnectRequest,
                 session: str = Depends(require_session)) -> JSONResponse:
    return JSONResponse(_connect(request.url, request.branch, session,
                                 private=request.private))


@app.get("/api/repos/connect/stream")
def connect_repo_stream(url: str = Query(...),
                        branch: str | None = Query(None),
                        private: bool = Query(False),
                        session: str = Query(...)):
    # EventSource cannot set headers, so the session id rides as a
    # query parameter on streamed endpoints (validated the same way).
    session = _valid_session(session)
    return _sse(lambda progress: _connect(url, branch, session,
                                          progress=progress,
                                          private=private),
                fallback=PREPARE_FAILED_MESSAGE)


@app.get("/api/repos")
def list_repos(session: str = Depends(require_session)) -> dict:
    return {"repos": [_repo_payload(r, include_commits=False)
                      for r in get_db().list_repos(session_id=session)]}


@app.get("/api/repos/{repo_id}")
def repo_detail(repo_id: int,
                session: str = Depends(require_session)) -> dict:
    return _repo_payload(_repo_or_404(repo_id, session))


@app.delete("/api/repos/{repo_id}")
def delete_repo(repo_id: int, delete_clone: bool = Query(False),
                session: str = Depends(require_session)) -> dict:
    repo = _repo_or_404(repo_id, session)
    clone_deleted = False
    # Only remove the cached clone when no other session uses it.
    if delete_clone and get_db().count_repos_with_path(
            repo["local_path"]) <= 1:
        clone_deleted = remove_cached_clone(Path(repo["local_path"]),
                                            get_settings())
        if not clone_deleted:
            log.warning("could not remove cached copy for repo %s",
                        repo_id)
    get_db().delete_repo(repo_id, session_id=session)
    return {"deleted": True, "repo_id": repo_id,
            "clone_deleted": clone_deleted}


@app.post("/api/repos/{repo_id}/refresh")
def refresh_repo(repo_id: int,
                 session: str = Depends(require_session)) -> dict:
    repo = _repo_or_404(repo_id, session)
    return _connect(repo["html_url"], repo["current_branch"], session,
                    private=bool(repo.get("is_private")))


@app.post("/api/repos/{repo_id}/branch")
def switch_branch(repo_id: int, request: BranchRequest,
                  session: str = Depends(require_session)) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id, session)
    branch = validate_branch(request.branch)
    ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
    path = clone_or_update(ref, settings, branch=branch,
                           cached_path=Path(repo["local_path"]),
                           access_token=_token_if_private(repo))
    updated = get_db().update_repo_state(
        repo_id, current_branch=branch, local_path=str(path),
        head_sha=head_sha(path, settings),
        last_seen_sha=head_sha(path, settings))
    return _repo_payload(updated)


def _existing_clone_path(repo: dict) -> Path:
    path = Path(repo["local_path"])
    if not (path / ".git").is_dir():
        raise RepoError(
            "This repository needs to be reconnected before its "
            "commits can be loaded.", status=409, kind="cache")
    return path


@app.get("/api/repos/{repo_id}/commits")
def repo_commits(repo_id: int, branch: str | None = Query(None),
                 limit: int = Query(30),
                 session: str = Depends(require_session)) -> dict:
    repo = _repo_or_404(repo_id, session)
    path = _existing_clone_path(repo)
    use_branch = validate_branch(branch) if branch else repo["current_branch"]
    return {"branch": use_branch,
            "commits": recent_commits(path, get_settings(),
                                      branch=use_branch, limit=limit)}


@app.get("/api/repos/{repo_id}/commits/{sha}")
def repo_commit_detail(repo_id: int, sha: str,
                       session: str = Depends(require_session)) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id, session)
    path = _existing_clone_path(repo)
    validate_sha(sha)
    return {"commit": _commit_info(path, sha),
            "changed_files": commit_changed_files(path, settings, sha),
            **commit_diff(path, settings, sha)}


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------
def _prepare_repo_for_analysis(repo: dict, branch: str | None) -> tuple[Path, str]:
    settings = get_settings()
    path = Path(repo["local_path"])
    use_branch = validate_branch(branch) if branch else repo["current_branch"]
    if not (path / ".git").is_dir() or use_branch != repo["current_branch"]:
        ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
        path = clone_or_update(ref, settings, branch=use_branch,
                               cached_path=path,
                               access_token=_token_if_private(repo))
        get_db().update_repo_state(repo["id"], current_branch=use_branch,
                                   local_path=str(path),
                                   head_sha=head_sha(path, settings))
    return path, use_branch


@app.post("/api/repos/{repo_id}/analyze")
def analyze_repo(repo_id: int, request: AnalyzeRepoRequest,
                 session: str = Depends(require_session)) -> JSONResponse:
    repo = _repo_or_404(repo_id, session)
    path, branch = _prepare_repo_for_analysis(repo, request.branch)
    if request.changed_files is not None:
        cleaned = [str(c).strip() for c in request.changed_files
                   if str(c).strip()]
        if not cleaned:
            raise HTTPException(
                status_code=400,
                detail="Select at least one changed file for a custom "
                       "analysis, or analyze a commit instead.")
        try:
            report = analyze_project(
                path, changed_files=cleaned, weights=request.weights,
                top=request.top, max_scan_files=get_settings().max_scan_files,
                max_file_bytes=get_settings().max_file_bytes,
                **_semantic_kwargs())
        except (FileNotFoundError, ValueError, GitError) as exc:
            log.warning("analysis rejected: %s", exc)
            raise HTTPException(
                status_code=400,
                detail=user_message_for_exception(
                    exc, ANALYSIS_FAILED_MESSAGE)) from exc
        report["repo"] = {"id": repo_id,
                          "full_name": f"{repo['owner']}/{repo['repo']}",
                          "html_url": repo["html_url"], "branch": branch}
        report["commit"] = None
        report["analysis_id"] = get_db().save_analysis(
            report, repo_id=repo_id, source="github",
            repo_full_name=f"{repo['owner']}/{repo['repo']}", branch=branch,
            trigger="manual-custom", session_id=session)
        return JSONResponse(report)
    sha = request.commit_sha or head_sha(path, get_settings())
    trigger = "manual" if request.commit_sha else "latest"
    return JSONResponse(_analyze_repo_commit(
        repo_id, path, sha, branch, request.weights, request.top, trigger))


@app.get("/api/repos/{repo_id}/analyze/stream")
def analyze_repo_stream(repo_id: int,
                        commit_sha: str | None = Query(None),
                        branch: str | None = Query(None),
                        top: int = Query(50),
                        session: str = Query(...)):
    session = _valid_session(session)

    def run(progress):
        repo = _repo_or_404(repo_id, session)
        progress("prepare", "Preparing repository…")
        path, use_branch = _prepare_repo_for_analysis(repo, branch)
        sha = commit_sha or head_sha(path, get_settings())
        trigger = "manual" if commit_sha else "latest"
        return _analyze_repo_commit(repo_id, path, sha, use_branch, None,
                                    top, trigger, progress=progress)
    return _sse(run, fallback=ANALYSIS_FAILED_MESSAGE)


@app.post("/api/analyze/local")
def analyze_local(request: AnalyzeLocalRequest,
                  session: str = Depends(require_session)) -> JSONResponse:
    path = Path(request.project_path).expanduser()
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail="The selected project folder could not be found.")
    cleaned = [str(c).strip() for c in request.changed_files if str(c).strip()]
    if not cleaned and not request.diff_range and not request.commit:
        raise HTTPException(
            status_code=400,
            detail="Select at least one changed file, or choose a "
                   "commit to analyze.")
    try:
        report = analyze_project(
            path, changed_files=cleaned, weights=request.weights,
            top=request.top, diff_range=request.diff_range,
            commit=request.commit,
            max_scan_files=get_settings().max_scan_files,
            max_file_bytes=get_settings().max_file_bytes,
            **_semantic_kwargs())
    except (FileNotFoundError, ValueError, GitError) as exc:
        log.warning("analysis rejected: %s", exc)
        raise HTTPException(
            status_code=400,
            detail=user_message_for_exception(
                exc, ANALYSIS_FAILED_MESSAGE)) from exc
    report["analysis_id"] = get_db().save_analysis(
        report, source="local", repo_full_name=path.name or "Local project",
        trigger="manual", session_id=session)
    return JSONResponse(report)


@app.post("/api/analyze/zip")
async def analyze_zip(file: UploadFile = File(...),
                      changed_files: str = Form("[]"),
                      top: int = Form(50),
                      session: str = Depends(require_session)) -> JSONResponse:
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400,
                            detail="Please upload a ZIP file.")
    try:
        parsed = json.loads(changed_files)
        changed = parsed if isinstance(parsed, list) else [str(parsed)]
    except json.JSONDecodeError:
        changed = [p.strip() for p in changed_files.split(",") if p.strip()]
    changed = [str(c).strip() for c in changed if str(c).strip()]
    if not changed:
        raise HTTPException(
            status_code=400,
            detail="Select at least one changed file to analyze.")
    data = await file.read()
    if len(data) > get_settings().max_zip_bytes:
        raise HTTPException(status_code=413,
                            detail="This ZIP file is too large to analyze.")
    with tempfile.TemporaryDirectory(prefix="changemind-upload-") as tmp:
        zip_path = Path(tmp) / "project.zip"
        zip_path.write_bytes(data)
        try:
            report = analyze_project(zip_path, changed_files=[str(c) for c in changed],
                                     top=top, **_semantic_kwargs())
        except (FileNotFoundError, ValueError, GitError) as exc:
            log.warning("analysis rejected: %s", exc)
            raise HTTPException(
                status_code=400,
                detail=user_message_for_exception(
                    exc, ANALYSIS_FAILED_MESSAGE)) from exc
    report["analysis_id"] = get_db().save_analysis(
        report, source="zip",
        repo_full_name=Path(file.filename or "upload.zip").name,
        trigger="manual", session_id=session)
    return JSONResponse(report)


# Legacy v0.1 aliases
@app.post("/analyze")
def analyze_legacy(request: AnalyzeLocalRequest,
                   session: str = Depends(require_session)) -> JSONResponse:
    return analyze_local(request, session)


# --------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------
@app.get("/api/analyses")
def list_analyses(repo_id: int | None = Query(None),
                  limit: int = Query(50),
                  session: str = Depends(require_session)) -> dict:
    return {"analyses": get_db().list_analyses(
        repo_id=repo_id, limit=limit, session_id=session)}


@app.delete("/api/history")
def clear_history(session: str = Depends(require_session)) -> dict:
    """Remove this session's repos, history and watch state only."""
    removed = get_db().clear_session(session)
    removed["upload_folders_removed"] = clear_session_uploads(
        get_settings(), session)
    return {"cleared": True, **removed}


@app.get("/api/analyses/{analysis_id}")
def get_analysis(analysis_id: int,
                 session: str = Depends(require_session)) -> dict:
    item = get_db().get_analysis(analysis_id, session_id=session)
    if not item:
        raise HTTPException(status_code=404,
                            detail="Analysis not found.")
    return item


@app.delete("/api/analyses/{analysis_id}")
def delete_analysis(analysis_id: int,
                    session: str = Depends(require_session)) -> dict:
    if not get_db().delete_analysis(analysis_id, session_id=session):
        raise HTTPException(status_code=404,
                            detail="Analysis not found.")
    return {"deleted": True, "analysis_id": analysis_id}



# --------------------------------------------------------------------------
# Uploaded projects
# --------------------------------------------------------------------------
@app.post("/api/uploads")
async def create_upload(files: list[UploadFile] = File(...),
                        paths: str = Form("[]"),
                        name: str = Form(""),
                        session: str = Depends(require_session)) -> dict:
    """Store an uploaded ZIP or loose files for this session only.

    Uploaded code is read as text and never executed. The response
    lists detected Android source files so the user can pick which
    file(s) changed before analyzing.
    """
    settings = get_settings()
    if not files:
        raise HTTPException(status_code=400,
                            detail="Please choose a file to upload.")
    try:
        parsed_paths = json.loads(paths)
        if not isinstance(parsed_paths, list):
            parsed_paths = []
    except json.JSONDecodeError:
        parsed_paths = []
    contents: list[tuple[str, bytes]] = []
    total = 0
    for index, upload in enumerate(files):
        data = await upload.read()
        total += len(data)
        if total > settings.max_upload_bytes:
            raise UploadError(
                f"This upload is too large. Please upload under "
                f"{settings.max_upload_bytes // (1024 * 1024)} MB in total.",
                status=413)
        rel = (str(parsed_paths[index])
               if index < len(parsed_paths) and parsed_paths[index]
               else (upload.filename or f"file-{index}"))
        contents.append((rel, data))
    if len(contents) == 1 and contents[0][0].lower().endswith(".zip"):
        stored = store_zip_upload(settings, session,
                                  Path(contents[0][0]).name,
                                  contents[0][1])
    else:
        stored = store_files_upload(
            settings, session,
            name or Path(contents[0][0]).parts[0], contents)
    row = get_db().save_upload(
        session_id=session, name=stored["name"],
        local_path=stored["local_path"], file_count=stored["file_count"],
        source_file_count=stored["source_file_count"],
        total_bytes=stored["total_bytes"])
    payload = upload_payload(row, include_files=True)
    payload["source_files"] = stored["source_files"]
    return payload


@app.get("/api/uploads")
def list_uploads(session: str = Depends(require_session)) -> dict:
    return {"uploads": [upload_payload(u)
                        for u in get_db().list_uploads(session)]}


def _upload_or_404(upload_id: int, session: str) -> dict:
    upload = get_db().get_upload(upload_id, session_id=session)
    if not upload:
        raise HTTPException(status_code=404, detail="Upload not found.")
    return upload


@app.get("/api/uploads/{upload_id}")
def upload_detail(upload_id: int,
                  session: str = Depends(require_session)) -> dict:
    return upload_payload(_upload_or_404(upload_id, session),
                          include_files=True)


@app.delete("/api/uploads/{upload_id}")
def delete_upload(upload_id: int,
                  session: str = Depends(require_session)) -> dict:
    upload = _upload_or_404(upload_id, session)
    get_db().delete_upload(upload_id, session)
    remove_upload_files(get_settings(), session, upload["local_path"])
    return {"deleted": True, "upload_id": upload_id}


@app.post("/api/uploads/{upload_id}/analyze")
def analyze_upload(upload_id: int, request: UploadAnalyzeRequest,
                   session: str = Depends(require_session)) -> JSONResponse:
    upload = _upload_or_404(upload_id, session)
    cleaned = [str(c).strip() for c in request.changed_files
               if str(c).strip()]
    if not cleaned:
        raise HTTPException(
            status_code=400,
            detail="Select at least one changed file to analyze.")
    root = Path(upload["local_path"])
    if not root.is_dir():
        raise HTTPException(
            status_code=410,
            detail="This upload is no longer available. "
                   "Please upload the project again.")
    settings = get_settings()
    try:
        report = analyze_project(
            root, changed_files=cleaned, weights=request.weights,
            top=request.top, max_scan_files=settings.max_scan_files,
            max_file_bytes=settings.max_file_bytes,
            **_semantic_kwargs())
    except (FileNotFoundError, ValueError, GitError) as exc:
        log.warning("upload analysis rejected: %s", exc)
        raise HTTPException(
            status_code=400,
            detail=user_message_for_exception(
                exc, ANALYSIS_FAILED_MESSAGE)) from exc
    report["project"] = upload["name"]
    report["upload"] = {"id": upload_id, "name": upload["name"]}
    report["repo"] = None
    report["commit"] = None
    report["analysis_id"] = get_db().save_analysis(
        report, source="upload",
        repo_full_name=f"Upload · {upload['name']}",
        trigger="manual", session_id=session)
    return JSONResponse(report)


# --------------------------------------------------------------------------
# PDF report
# --------------------------------------------------------------------------
@app.get("/api/analyses/{analysis_id}/report.pdf")
def analysis_pdf_report(analysis_id: int,
                        session: str = Depends(require_session)) -> Response:
    item = get_db().get_analysis(analysis_id, session_id=session)
    if not item:
        raise HTTPException(status_code=404, detail="Analysis not found.")
    report = dict(item.get("report") or {})
    report.setdefault("analysis_id", analysis_id)
    if item.get("source") == "upload":
        report["source"] = "Uploaded project"
    elif item.get("repo_full_name") and not report.get("repo"):
        report["repo"] = {"full_name": item["repo_full_name"],
                          "branch": item.get("branch") or ""}
    evaluation = None
    eval_path = ROOT / "docs" / "evaluation-results.json"
    if eval_path.is_file():
        try:
            evaluation = json.loads(eval_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            evaluation = None
    try:
        pdf = build_pdf_report(
            report, evaluation=evaluation,
            generated_at=datetime.now(timezone.utc).strftime(
                "%d %B %Y, %H:%M UTC"))
    except Exception:
        log.exception("PDF report generation failed")
        raise HTTPException(
            status_code=500,
            detail="The PDF report could not be generated. "
                   "Please try again.") from None
    filename = report_filename(report)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{filename}"'})


# --------------------------------------------------------------------------
# GitHub App webhooks (push / pull request instant analysis)
# --------------------------------------------------------------------------
def _process_webhook_event(event: dict, payload: dict) -> dict:
    """Analyze the head commit for every session entry of this repo.

    Analyses are saved under each repo entry's own session, preserving
    session privacy. PR comments are posted only when enabled in the
    GitHub App configuration.
    """
    settings = get_settings()
    owner, repo_name = event["owner"], event["repo"]
    entries = get_db().find_repos_by_full_name(owner, repo_name)
    if not entries:
        return {"analyzed": 0,
                "message": "Repository is not connected in any session."}
    config = _github_app_config()
    token = None
    if config is not None:
        try:
            token = GitHubAppClient(config).token_for_repo(owner, repo_name)
        except GitHubAppError as exc:
            log.warning("webhook token failed: %s", exc.detail or exc)
            token = None
    ref = RepoRef(owner=owner, repo=repo_name)
    branch = event.get("branch") or "main"
    analyzed = 0
    last_report = None
    for entry in entries:
        try:
            path = clone_or_update(
                ref, settings, branch=branch,
                cached_path=Path(entry["local_path"]),
                access_token=token if entry.get("is_private") else None)
            if str(path) != entry["local_path"]:
                get_db().update_repo_state(entry["id"],
                                           local_path=str(path))
            last_report = _analyze_repo_commit(
                entry["id"], path, event["head_sha"], branch,
                weights=None, top=50, trigger="webhook")
            analyzed += 1
        except Exception:
            log.exception("webhook analysis failed for repo entry %s",
                          entry["id"])
    commented = False
    if (config is not None and config.pr_comments_enabled
            and event.get("pr_number") and last_report is not None
            and token):
        try:
            GitHubAppClient(config).post_pr_comment(
                owner, repo_name, int(event["pr_number"]),
                build_pr_comment(last_report), token=token)
            commented = True
        except GitHubAppError as exc:
            log.warning("PR comment failed: %s", exc.detail or exc)
    return {"analyzed": analyzed, "pr_comment_posted": commented}


@app.post("/api/github/webhook")
async def github_webhook(request: Request) -> JSONResponse:
    config = _github_app_config()
    if config is None or not config.webhook_secret:
        return JSONResponse(
            status_code=503,
            content={"detail": "GitHub App webhooks are not configured "
                               "on this server. See "
                               "docs/github-app-setup.md."})
    body = await request.body()
    signature = request.headers.get("x-hub-signature-256")
    if not verify_webhook_signature(config.webhook_secret, body, signature):
        log.warning("webhook signature verification failed")
        return JSONResponse(status_code=401,
                            content={"detail": "Invalid webhook signature."})
    event_name = request.headers.get("x-github-event", "")
    delivery_id = request.headers.get("x-github-delivery", "")
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JSONResponse(status_code=400,
                            content={"detail": "Invalid webhook payload."})
    event = parse_webhook_event(event_name, payload)
    repo_name = ""
    if isinstance(payload.get("repository"), dict):
        repo_name = str(payload["repository"].get("full_name") or "")
    if not get_db().record_webhook_delivery(delivery_id, event_name,
                                            repo_name):
        return JSONResponse({"status": "duplicate",
                             "message": "Delivery already processed."})
    if event_name == "ping":
        return JSONResponse({"status": "ok", "message": "pong"})
    if event is None:
        return JSONResponse({"status": "ignored",
                             "message": "Event does not need analysis."})
    # Acknowledge fast (GitHub times out webhooks quickly); analysis
    # runs in the background and lands in each session's history.
    threading.Thread(target=_process_webhook_event,
                     args=(event, payload), daemon=True).start()
    return JSONResponse(status_code=202,
                        content={"status": "accepted",
                                 "message": "Analysis started."})


# --------------------------------------------------------------------------
# Live watch
# --------------------------------------------------------------------------
@app.post("/api/repos/{repo_id}/watch")
def set_watch(repo_id: int, request: WatchRequest,
              session: str = Depends(require_session)) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id, session)
    branch = (validate_branch(request.branch) if request.branch
              else repo.get("watch_branch") or repo["current_branch"])
    interval = request.interval_s or settings.watch_poll_seconds
    interval = max(settings.watch_min_poll_seconds, min(int(interval), 3600))
    updated = get_db().update_repo_state(
        repo_id, watch_enabled=1 if request.enabled else 0,
        watch_branch=branch, watch_interval_s=interval,
        last_seen_sha=repo.get("last_seen_sha") or repo.get("head_sha") or "")
    get_watch().start()
    return {"repo": _repo_payload(updated, include_commits=False),
            "watch": get_watch().status(repo_id)}


@app.get("/api/repos/{repo_id}/watch")
def watch_status(repo_id: int,
                 session: str = Depends(require_session)) -> dict:
    _repo_or_404(repo_id, session)
    return get_watch().status(repo_id)


@app.post("/api/repos/{repo_id}/watch/check-now")
def watch_check_now(repo_id: int,
                    session: str = Depends(require_session)) -> dict:
    repo = _repo_or_404(repo_id, session)
    result = get_watch().check_repo(repo)
    return {"result": result, "watch": get_watch().status(repo_id)}
