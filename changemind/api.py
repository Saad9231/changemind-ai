"""ChangeMind AI v1.0.4 backend — FastAPI.

Run:  uvicorn changemind.api:app --reload --port 8000
Then open http://127.0.0.1:8000/ for the dashboard.

Real public GitHub repositories are cloned (depth-limited) and analyzed
with real commit data. Code from cloned repos is only read as text; it is
never executed. See README.md for the security model.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import tempfile
import threading
from pathlib import Path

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
from .history import GitError
from .watch import WatchManager

try:
    from fastapi import (Depends, FastAPI, File, Form, Header, HTTPException,
                         Query, UploadFile)
    from fastapi.exceptions import RequestValidationError
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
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


def _watch_on_new_commit(repo: dict, new_sha: str) -> int:
    """Fetch the watched branch and auto-analyze its new head commit."""
    settings = get_settings()
    ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
    branch = repo.get("watch_branch") or repo.get("current_branch") or "main"
    path = clone_or_update(ref, settings, branch=branch,
                           cached_path=Path(repo["local_path"]))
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
            ls_remote_fn=lambda url, branch: ls_remote_head(url, branch, settings),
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
             progress=None) -> dict:
    settings = get_settings()
    if progress:
        progress("validate", "Validating repository…")
    ref = parse_github_url(url)
    # Reuse the on-disk clone if any session fetched it before (speed
    # only); the visible repo entry belongs to this session alone.
    cached_path = get_db().find_cached_clone_path(ref.owner, ref.repo)
    cached = Path(cached_path) if cached_path else None
    path = clone_or_update(ref, settings, branch=branch, progress=progress,
                           cached_path=cached)
    if progress:
        progress("metadata", "Loading repository details…")
    default = default_branch(path, settings)
    current = current_branch(path, settings)
    head = head_sha(path, settings)
    repo = get_db().upsert_repo(
        owner=ref.owner, repo=ref.repo, html_url=ref.html_url,
        clone_url=ref.clone_url, local_path=str(path),
        default_branch=default, current_branch=current, head_sha=head,
        session_id=session_id)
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
            allow_empty_changed_files=True)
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
        "security": "Public GitHub repos only; cloned code is read as text "
                    "and never executed.",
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
    return JSONResponse(_connect(request.url, request.branch, session))


@app.get("/api/repos/connect/stream")
def connect_repo_stream(url: str = Query(...),
                        branch: str | None = Query(None),
                        session: str = Query(...)):
    # EventSource cannot set headers, so the session id rides as a
    # query parameter on streamed endpoints (validated the same way).
    session = _valid_session(session)
    return _sse(lambda progress: _connect(url, branch, session,
                                          progress=progress),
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
    return _connect(repo["html_url"], repo["current_branch"], session)


@app.post("/api/repos/{repo_id}/branch")
def switch_branch(repo_id: int, request: BranchRequest,
                  session: str = Depends(require_session)) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id, session)
    branch = validate_branch(request.branch)
    ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
    path = clone_or_update(ref, settings, branch=branch,
                           cached_path=Path(repo["local_path"]))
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
                               cached_path=path)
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
                max_file_bytes=get_settings().max_file_bytes)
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
            max_file_bytes=get_settings().max_file_bytes)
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
                                     top=top)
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
