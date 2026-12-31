"""User-uploaded Android projects (ZIP or loose files).

Uploads are stored per browser session under ``data/uploads/`` and are
only ever read as text by the parsers — uploaded code, Gradle builds
and tests are never executed. Safety rules:

- Size and file-count limits (configurable, see Settings).
- ZIP entries are checked for path traversal (zip-slip), absolute
  paths, drive letters and symlink entries before anything is written.
- Loose-file relative paths get the same traversal checks.
- Only files under the session's own upload folder are ever read back,
  and clearing history removes the session's uploads from disk.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import uuid
import zipfile
from pathlib import Path

from .analyzer import SCAN_SUFFIXES, SKIP_DIRS
from .config import Settings

log = logging.getLogger("changemind.uploads")

_UNSAFE_MESSAGE = ("This upload contains an unsafe file path and "
                   "cannot be processed.")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class UploadError(RuntimeError):
    """Upload problem with clean, professional user copy."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.user_message = message
        self.status = status


def _session_folder(settings: Settings, session_id: str) -> Path:
    # Hash the session id so the raw id never appears in a path.
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]
    return settings.uploads_dir / digest


def _safe_relative_path(raw: str) -> Path:
    """Validate an upload-relative path; raise UploadError if unsafe."""
    cleaned = (raw or "").replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or _DRIVE_RE.match(cleaned):
        raise UploadError(_UNSAFE_MESSAGE)
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise UploadError(_UNSAFE_MESSAGE)
    if any("\x00" in p for p in parts):
        raise UploadError(_UNSAFE_MESSAGE)
    return Path(*parts)


def _write_file(root: Path, relative: Path, data: bytes) -> None:
    target = (root / relative)
    # Final containment check on the resolved path.
    resolved_root = root.resolve()
    resolved_target = (resolved_root / relative).resolve()
    if resolved_root != resolved_target and \
            resolved_root not in resolved_target.parents:
        raise UploadError(_UNSAFE_MESSAGE)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        target.unlink()
    target.write_bytes(data)


def _project_root(folder: Path) -> Path:
    """Unwrap a single top-level folder (typical ZIP-of-project layout)."""
    entries = [p for p in folder.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink():
        return entries[0]
    return folder


def list_source_files(root: Path) -> list[str]:
    """Java/Kotlin/XML files the analyzer would scan, relative paths."""
    found: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in SCAN_SUFFIXES:
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        found.append(rel.as_posix())
    return found


def _finish(settings: Settings, session_id: str, name: str,
            folder: Path, file_count: int, total_bytes: int) -> dict:
    root = _project_root(folder)
    sources = list_source_files(root)
    if not sources:
        shutil.rmtree(folder, ignore_errors=True)
        raise UploadError(
            "No Android source files (Java, Kotlin or XML) were found "
            "in this upload. Please upload an Android project.")
    return {
        "name": name,
        "local_path": str(root),
        "folder": str(folder),
        "file_count": file_count,
        "source_file_count": len(sources),
        "total_bytes": total_bytes,
        "source_files": sources,
    }


def store_zip_upload(settings: Settings, session_id: str, filename: str,
                     data: bytes) -> dict:
    """Validate and store an uploaded ZIP project for this session."""
    if len(data) > settings.max_upload_bytes:
        raise UploadError(
            f"This file is too large. Please upload a project under "
            f"{settings.max_upload_bytes // (1024 * 1024)} MB.", status=413)
    folder = _session_folder(settings, session_id) / uuid.uuid4().hex[:16]
    folder.mkdir(parents=True, exist_ok=True)
    zip_path = folder / "_upload.zip"
    zip_path.write_bytes(data)
    try:
        try:
            archive = zipfile.ZipFile(zip_path)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
            raise UploadError(
                "This file could not be read as a ZIP archive. "
                "Please upload a valid ZIP file.") from exc
        with archive:
            members = [m for m in archive.infolist() if not m.is_dir()]
            if len(members) > settings.max_upload_files:
                raise UploadError(
                    f"This upload has too many files "
                    f"({len(members):,}). The limit is "
                    f"{settings.max_upload_files:,} files.", status=413)
            total = sum(m.file_size for m in members)
            if total > settings.max_upload_total_bytes:
                raise UploadError(
                    "This project is too large once extracted. Please "
                    f"upload a project under "
                    f"{settings.max_upload_total_bytes // (1024 * 1024)} MB.",
                    status=413)
            written = 0
            for member in members:
                # Reject symlink entries: unix mode file-type bits.
                mode = (member.external_attr >> 16) & 0xFFFF
                if mode and stat.S_ISLNK(mode):
                    raise UploadError(_UNSAFE_MESSAGE)
                relative = _safe_relative_path(member.filename)
                try:
                    content = archive.read(member)
                except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                    raise UploadError(
                        "This ZIP file could not be extracted. It may "
                        "be corrupted or password-protected.") from exc
                _write_file(folder, relative, content)
                written += 1
    except UploadError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    finally:
        zip_path.unlink(missing_ok=True)
    name = Path(filename or "Uploaded project").stem or "Uploaded project"
    return _finish(settings, session_id, name, folder, written, total)


def store_files_upload(settings: Settings, session_id: str, name: str,
                       files: list[tuple[str, bytes]]) -> dict:
    """Store loose uploaded files (folder selection or multi-file)."""
    if not files:
        raise UploadError("Please choose at least one file to upload.")
    if len(files) > settings.max_upload_files:
        raise UploadError(
            f"This upload has too many files ({len(files):,}). The "
            f"limit is {settings.max_upload_files:,} files.", status=413)
    total = sum(len(data) for _path, data in files)
    if total > settings.max_upload_bytes:
        raise UploadError(
            f"This upload is too large. Please upload under "
            f"{settings.max_upload_bytes // (1024 * 1024)} MB in total.",
            status=413)
    folder = _session_folder(settings, session_id) / uuid.uuid4().hex[:16]
    folder.mkdir(parents=True, exist_ok=True)
    try:
        for raw_path, data in files:
            _write_file(folder, _safe_relative_path(raw_path), data)
    except UploadError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    clean_name = (name or "Uploaded project").strip()[:80] or "Uploaded project"
    return _finish(settings, session_id, clean_name, folder,
                   len(files), total)


def upload_payload(upload: dict, include_files: bool = False) -> dict:
    payload = {key: upload.get(key) for key in
               ("id", "name", "file_count", "source_file_count",
                "total_bytes", "created_at")}
    if include_files:
        root = Path(upload["local_path"])
        payload["source_files"] = list_source_files(root) \
            if root.is_dir() else []
    return payload


def remove_upload_files(settings: Settings, session_id: str,
                        local_path: str) -> bool:
    """Delete one upload's folder, confined to this session's uploads."""
    session_root = _session_folder(settings, session_id).resolve()
    target = Path(local_path)
    # local_path may be the unwrapped project root inside the folder.
    folder = target
    while folder.parent.resolve() != session_root and \
            session_root in folder.resolve().parents:
        folder = folder.parent
    if folder.resolve().parent != session_root:
        log.warning("refused to delete upload outside session folder")
        return False
    shutil.rmtree(folder, ignore_errors=True)
    return not folder.exists()


def clear_session_uploads(settings: Settings, session_id: str) -> int:
    folder = _session_folder(settings, session_id)
    if not folder.is_dir():
        return 0
    count = sum(1 for _ in folder.iterdir())
    shutil.rmtree(folder, ignore_errors=True)
    return count
