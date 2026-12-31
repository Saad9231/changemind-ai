"""ChangeMind AI v1.0.2 backend — FastAPI.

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
import tempfile
import threading
from pathlib import Path

from . import __version__
from .analyzer import analyze_project
from .config import ROOT, Settings, load_settings
from .db import Database
from .github_repos import (RepoError, RepoRef, checkout_branch, clone_or_update,
                           commit_changed_files, commit_diff, current_branch,
                           default_branch, file_tree_stats, git_run, head_sha,
                           list_branches, ls_remote_head, parse_github_url,
                           recent_commits, repo_path, validate_branch,
                           validate_sha)
from .watch import WatchManager

try:
    from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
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
SAMPLE_PROJECT = ROOT / "sample_project" / "CampusHub"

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
    path = clone_or_update(ref, settings, branch=branch)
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
    return JSONResponse(status_code=exc.status,
                        content={"detail": str(exc), "error": str(exc)})


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------
class ConnectRequest(BaseModel):
    url: str = Field(..., examples=["https://github.com/Saad9231/agrismart"])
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
def _repo_or_404(repo_id: int) -> dict:
    repo = get_db().get_repo(repo_id)
    if not repo:
        raise HTTPException(status_code=404, detail=f"Repo {repo_id} not found")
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
    payload = dict(repo)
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
            payload["clone_error"] = str(exc)
    else:
        payload["clone_error"] = "Local clone missing; reconnect the repo."
    return payload


def _connect(url: str, branch: str | None, progress=None) -> dict:
    settings = get_settings()
    ref = parse_github_url(url)
    if progress:
        progress("validate", f"Validated public GitHub URL {ref.html_url}")
    path = clone_or_update(ref, settings, branch=branch, progress=progress)
    if progress:
        progress("metadata", "Reading branches, commits and file tree…")
    default = default_branch(path, settings)
    current = current_branch(path, settings)
    head = head_sha(path, settings)
    repo = get_db().upsert_repo(
        owner=ref.owner, repo=ref.repo, html_url=ref.html_url,
        clone_url=ref.clone_url, local_path=str(path),
        default_branch=default, current_branch=current, head_sha=head)
    if progress:
        progress("done", f"Connected {ref.full_name} @ {current} ({head[:8]})")
    return _repo_payload(repo)


def _analyze_repo_commit(repo_id: int, path: Path, sha: str, branch: str,
                         weights, top: int, trigger: str,
                         progress=None) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id)
    validate_sha(sha)
    if progress:
        progress("diff", f"Reading changed files for commit {sha[:8]}…")
    changed_detail = commit_changed_files(path, settings, sha)
    diff = commit_diff(path, settings, sha)
    info = _commit_info(path, sha)
    report = analyze_project(
        path, changed_files=[c["path"] for c in changed_detail],
        weights=weights, top=top, diff_text=diff["diff"], progress=progress,
        max_scan_files=settings.max_scan_files,
        max_file_bytes=settings.max_file_bytes,
        # Empty-diff commits (e.g. merges with no first-parent changes)
        # return a graceful empty report instead of an error. This also
        # covers Live Watch auto-analysis of such commits.
        allow_empty_changed_files=True)
    report["repo"] = {"id": repo_id, "full_name": f"{repo['owner']}/{repo['repo']}",
                      "html_url": repo["html_url"], "branch": branch}
    report["commit"] = {**info, "changed_files_detail": changed_detail,
                        "diff_stat": diff["stat"], "diff": diff["diff"],
                        "diff_truncated": diff["diff_truncated"]}
    analysis_id = get_db().save_analysis(
        report, repo_id=repo_id, source="github",
        repo_full_name=f"{repo['owner']}/{repo['repo']}", branch=branch,
        commit_sha=info["sha"], commit_message=info["message"],
        trigger=trigger)
    report["analysis_id"] = analysis_id
    return report


def _sse(run_fn) -> StreamingResponse:
    """Run run_fn(progress) in a thread; stream progress + final result."""
    events: queue.Queue = queue.Queue()

    def progress(stage: str, message: str) -> None:
        events.put({"type": "progress", "stage": stage, "message": message})

    def worker() -> None:
        try:
            result = run_fn(progress)
            events.put({"type": "result", "data": result})
        except RepoError as exc:
            events.put({"type": "error", "message": str(exc),
                        "status": exc.status})
        except Exception as exc:  # noqa: BLE001 - stream must report failures
            log.exception("SSE operation failed")
            events.put({"type": "error", "message": str(exc), "status": 500})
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
        raise HTTPException(status_code=404, detail="Dashboard not found")
    return FileResponse(FRONTEND, media_type="text/html")


@app.get("/health")
@app.get("/api/health")
def health() -> dict:
    settings = get_settings()
    return {"status": "ok", "tool": "ChangeMind AI", "version": __version__,
            "data_dir": str(settings.data_dir),
            "repos_connected": len(get_db().list_repos())}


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
        "example_repo_url": "https://github.com/Saad9231/agrismart",
        "security": "Public GitHub repos only; cloned code is read as text "
                    "and never executed.",
    }


# --------------------------------------------------------------------------
# Repositories
# --------------------------------------------------------------------------
@app.post("/api/repos/connect")
def connect_repo(request: ConnectRequest) -> JSONResponse:
    return JSONResponse(_connect(request.url, request.branch))


@app.get("/api/repos/connect/stream")
def connect_repo_stream(url: str = Query(...),
                        branch: str | None = Query(None)):
    return _sse(lambda progress: _connect(url, branch, progress=progress))


@app.get("/api/repos")
def list_repos() -> dict:
    return {"repos": [_repo_payload(r, include_commits=False)
                      for r in get_db().list_repos()]}


@app.get("/api/repos/{repo_id}")
def repo_detail(repo_id: int) -> dict:
    return _repo_payload(_repo_or_404(repo_id))


@app.delete("/api/repos/{repo_id}")
def delete_repo(repo_id: int, delete_clone: bool = Query(False)) -> dict:
    repo = _repo_or_404(repo_id)
    if delete_clone:
        import shutil
        shutil.rmtree(repo["local_path"], ignore_errors=True)
    get_db().delete_repo(repo_id)
    return {"deleted": True, "repo_id": repo_id,
            "clone_deleted": bool(delete_clone)}


@app.post("/api/repos/{repo_id}/refresh")
def refresh_repo(repo_id: int) -> dict:
    repo = _repo_or_404(repo_id)
    return _connect(repo["html_url"], repo["current_branch"])


@app.post("/api/repos/{repo_id}/branch")
def switch_branch(repo_id: int, request: BranchRequest) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id)
    branch = validate_branch(request.branch)
    ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
    path = clone_or_update(ref, settings, branch=branch)
    updated = get_db().update_repo_state(
        repo_id, current_branch=branch, head_sha=head_sha(path, settings),
        last_seen_sha=head_sha(path, settings))
    return _repo_payload(updated)


@app.get("/api/repos/{repo_id}/commits")
def repo_commits(repo_id: int, branch: str | None = Query(None),
                 limit: int = Query(30)) -> dict:
    repo = _repo_or_404(repo_id)
    path = Path(repo["local_path"])
    use_branch = validate_branch(branch) if branch else repo["current_branch"]
    return {"branch": use_branch,
            "commits": recent_commits(path, get_settings(),
                                      branch=use_branch, limit=limit)}


@app.get("/api/repos/{repo_id}/commits/{sha}")
def repo_commit_detail(repo_id: int, sha: str) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id)
    path = Path(repo["local_path"])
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
    if not (path / ".git").is_dir():
        ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
        path = clone_or_update(ref, settings, branch=use_branch)
    elif use_branch != repo["current_branch"]:
        ref = RepoRef(owner=repo["owner"], repo=repo["repo"])
        path = clone_or_update(ref, settings, branch=use_branch)
        get_db().update_repo_state(repo["id"], current_branch=use_branch,
                                   head_sha=head_sha(path, settings))
    return path, use_branch


@app.post("/api/repos/{repo_id}/analyze")
def analyze_repo(repo_id: int, request: AnalyzeRepoRequest) -> JSONResponse:
    repo = _repo_or_404(repo_id)
    path, branch = _prepare_repo_for_analysis(repo, request.branch)
    if request.changed_files is not None:
        cleaned = [str(c).strip() for c in request.changed_files
                   if str(c).strip()]
        if not cleaned:
            raise HTTPException(
                status_code=400,
                detail="changed_files must contain at least one file for "
                       "custom analysis. Omit it to analyze a commit.")
        try:
            report = analyze_project(
                path, changed_files=cleaned, weights=request.weights,
                top=request.top, max_scan_files=get_settings().max_scan_files,
                max_file_bytes=get_settings().max_file_bytes)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        report["repo"] = {"id": repo_id,
                          "full_name": f"{repo['owner']}/{repo['repo']}",
                          "html_url": repo["html_url"], "branch": branch}
        report["commit"] = None
        report["analysis_id"] = get_db().save_analysis(
            report, repo_id=repo_id, source="github",
            repo_full_name=f"{repo['owner']}/{repo['repo']}", branch=branch,
            trigger="manual-custom")
        return JSONResponse(report)
    sha = request.commit_sha or head_sha(path, get_settings())
    trigger = "manual" if request.commit_sha else "latest"
    return JSONResponse(_analyze_repo_commit(
        repo_id, path, sha, branch, request.weights, request.top, trigger))


@app.get("/api/repos/{repo_id}/analyze/stream")
def analyze_repo_stream(repo_id: int,
                        commit_sha: str | None = Query(None),
                        branch: str | None = Query(None),
                        top: int = Query(50)):
    def run(progress):
        repo = _repo_or_404(repo_id)
        progress("prepare", "Preparing local clone…")
        path, use_branch = _prepare_repo_for_analysis(repo, branch)
        sha = commit_sha or head_sha(path, get_settings())
        trigger = "manual" if commit_sha else "latest"
        return _analyze_repo_commit(repo_id, path, sha, use_branch, None,
                                    top, trigger, progress=progress)
    return _sse(run)


@app.post("/api/analyze/local")
def analyze_local(request: AnalyzeLocalRequest) -> JSONResponse:
    path = Path(request.project_path).expanduser()
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    if not path.exists():
        raise HTTPException(status_code=404,
                            detail=f"Project path not found: {request.project_path}")
    cleaned = [str(c).strip() for c in request.changed_files if str(c).strip()]
    if not cleaned and not request.diff_range and not request.commit:
        raise HTTPException(
            status_code=400,
            detail="changed_files must contain at least one file, or "
                   "provide a commit / diff_range to analyze.")
    try:
        report = analyze_project(
            path, changed_files=cleaned, weights=request.weights,
            top=request.top, diff_range=request.diff_range,
            commit=request.commit,
            max_scan_files=get_settings().max_scan_files,
            max_file_bytes=get_settings().max_file_bytes)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    report["analysis_id"] = get_db().save_analysis(
        report, source="local", repo_full_name=str(path), trigger="manual")
    return JSONResponse(report)


@app.post("/api/analyze/zip")
async def analyze_zip(file: UploadFile = File(...),
                      changed_files: str = Form("[]"),
                      top: int = Form(50)) -> JSONResponse:
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=400, detail="Upload must be a .zip file")
    try:
        parsed = json.loads(changed_files)
        changed = parsed if isinstance(parsed, list) else [str(parsed)]
    except json.JSONDecodeError:
        changed = [p.strip() for p in changed_files.split(",") if p.strip()]
    changed = [str(c).strip() for c in changed if str(c).strip()]
    if not changed:
        raise HTTPException(
            status_code=400,
            detail="changed_files is required (JSON list or comma-separated)")
    data = await file.read()
    if len(data) > get_settings().max_zip_bytes:
        raise HTTPException(status_code=413, detail="ZIP upload too large")
    with tempfile.TemporaryDirectory(prefix="changemind-upload-") as tmp:
        zip_path = Path(tmp) / "project.zip"
        zip_path.write_bytes(data)
        try:
            report = analyze_project(zip_path, changed_files=[str(c) for c in changed],
                                     top=top)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    report["analysis_id"] = get_db().save_analysis(
        report, source="zip", repo_full_name=file.filename or "upload.zip",
        trigger="manual")
    return JSONResponse(report)


@app.get("/api/sample-report")
@app.get("/sample-report")
def sample_report() -> JSONResponse:
    """Optional offline demo on the bundled sample (clearly labelled)."""
    if not SAMPLE_PROJECT.is_dir():
        raise HTTPException(status_code=404, detail="Sample project not found")
    report = analyze_project(SAMPLE_PROJECT, changed_files=["LoginActivity.java"])
    report["sample"] = True
    report["sample_note"] = ("Bundled CampusHub sample for offline demo only. "
                             "Connect a public GitHub repo for real analysis.")
    return JSONResponse(report)


# Legacy v0.1 aliases
@app.post("/analyze")
def analyze_legacy(request: AnalyzeLocalRequest) -> JSONResponse:
    return analyze_local(request)


# --------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------
@app.get("/api/analyses")
def list_analyses(repo_id: int | None = Query(None),
                  limit: int = Query(50)) -> dict:
    return {"analyses": get_db().list_analyses(repo_id=repo_id, limit=limit)}


@app.get("/api/analyses/{analysis_id}")
def get_analysis(analysis_id: int) -> dict:
    item = get_db().get_analysis(analysis_id)
    if not item:
        raise HTTPException(status_code=404,
                            detail=f"Analysis {analysis_id} not found")
    return item


@app.delete("/api/analyses/{analysis_id}")
def delete_analysis(analysis_id: int) -> dict:
    if not get_db().delete_analysis(analysis_id):
        raise HTTPException(status_code=404,
                            detail=f"Analysis {analysis_id} not found")
    return {"deleted": True, "analysis_id": analysis_id}


# --------------------------------------------------------------------------
# Live watch
# --------------------------------------------------------------------------
@app.post("/api/repos/{repo_id}/watch")
def set_watch(repo_id: int, request: WatchRequest) -> dict:
    settings = get_settings()
    repo = _repo_or_404(repo_id)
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
def watch_status(repo_id: int) -> dict:
    _repo_or_404(repo_id)
    return get_watch().status(repo_id)


@app.post("/api/repos/{repo_id}/watch/check-now")
def watch_check_now(repo_id: int) -> dict:
    repo = _repo_or_404(repo_id)
    result = get_watch().check_repo(repo)
    return {"result": result, "watch": get_watch().status(repo_id)}
