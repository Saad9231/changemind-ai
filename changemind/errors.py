"""Professional, user-facing error messages.

Internal diagnostics (raw tool output, filesystem paths, tracebacks) are
logged server-side only. Everything returned to a user goes through the
messages and sanitizer in this module so implementation details never
leak into API responses, progress events, or CLI output.
"""
from __future__ import annotations

import re

REPO_NOT_FOUND_MESSAGE = (
    "Repository not found. Check the URL and make sure the repository "
    "is public."
)
NETWORK_MESSAGE = (
    "Could not reach GitHub. Check your connection and try again."
)
PREPARE_FAILED_MESSAGE = (
    "We could not prepare this repository. Please try connecting again."
)
ANALYSIS_FAILED_MESSAGE = "Analysis could not be completed. Please try again."
EMPTY_DIFF_MESSAGE = (
    "This commit did not change any files, so there is no impact to analyze."
)
NO_ANDROID_SOURCES_MESSAGE = (
    "No Android source files (Java, Kotlin, or XML) were found in this "
    "project."
)
BRANCH_OR_COMMIT_NOT_FOUND_MESSAGE = (
    "That branch or commit could not be found in this repository."
)
REPOSITORY_OPERATION_FAILED_MESSAGE = (
    "We could not complete that repository operation. Please try again."
)
GENERIC_FAILED_MESSAGE = "Something went wrong. Please try again."

# Anything matching these patterns is an internal diagnostic, not copy
# that may be shown to a user: raw version-control output, stack traces,
# absolute local paths, cache locations, or internal file names.
_UNSAFE_RE = re.compile(
    r"(fatal\s*:|traceback|file\s+\"|line\s+\d+\s*,?\s+in\s|"
    r"[a-zA-Z]:[\\/]|/(?:home|users|root|tmp|var|etc|opt)/|"
    r"data[\\/]repos[\\/]|\.git[\\/]|\.lock\b|core\.hooksPath|"
    r"\bgit\s+(?:clone|fetch|checkout|reset|ls-remote|rev-parse|log|diff)\b|"
    r"stderr|errno|permissionerror|filenotfounderror|"
    r"destination path|already exists and is not an empty directory)",
    re.IGNORECASE,
)


def sanitize_user_message(message: object,
                          fallback: str = GENERIC_FAILED_MESSAGE) -> str:
    """Return ``message`` only if it is safe, single-line user copy."""
    text = " ".join(str(message or "").split()).strip()
    if not text or len(text) > 300 or _UNSAFE_RE.search(text):
        return fallback
    return text


def user_message_for_exception(exc: BaseException,
                               fallback: str = GENERIC_FAILED_MESSAGE) -> str:
    """Map an exception to clean user copy, never echoing diagnostics."""
    explicit = getattr(exc, "user_message", None)
    if explicit:
        return sanitize_user_message(explicit, fallback)
    # Validation errors raised by the analyzer are written as user copy;
    # still pass them through the sanitizer as a second line of defence.
    if isinstance(exc, (ValueError, FileNotFoundError)):
        return sanitize_user_message(str(exc), fallback)
    return fallback


def classify_git_failure(detail: str) -> tuple[str, str, int]:
    """Classify raw version-control output.

    Returns ``(kind, user_message, http_status)``. ``detail`` is internal
    diagnostic text and must only be logged, never returned.
    """
    lowered = (detail or "").lower()

    def has(*needles: str) -> bool:
        return any(needle in lowered for needle in needles)

    if has("empty repository", "cloned an empty"):
        return ("empty", "This repository appears to be empty, so there "
                          "is nothing to analyze yet.", 422)
    if has("remote branch") and "not found" in lowered:
        return ("branch_or_commit", BRANCH_OR_COMMIT_NOT_FOUND_MESSAGE, 404)
    if (has("repository not found", "authentication failed",
            "could not read username", "remote: not found",
            "permission to ", "access denied", "403 forbidden",
            "404 not found")
            or ("not found" in lowered and "repository" in lowered)):
        return ("not_found", REPO_NOT_FOUND_MESSAGE, 404)
    if has("could not resolve host", "name or service not known",
           "temporary failure in name resolution",
           "network is unreachable", "connection refused",
           "connection timed out", "connection reset",
           "failed to connect", "operation timed out",
           "timed out", "ssl", "tls", "early eof", "rpc failed",
           "unable to access", "could not connect"):
        return ("network", NETWORK_MESSAGE, 502)
    if has("couldn't find remote ref", "could not find remote ref",
           "pathspec", "did not match any file", "unknown revision",
           "ambiguous argument", "invalid reference",
           "reference is not a tree", "bad revision",
           "not a commit", "invalid object name"):
        return ("branch_or_commit", BRANCH_OR_COMMIT_NOT_FOUND_MESSAGE, 404)
    if has(".lock", "not a git repository", "bad object", "corrupt",
           "invalid ref", "unable to create", "destination path",
           "already exists and is not an empty directory",
           "bad config", "malformed", "does not appear to be",
           "not in a git directory"):
        return ("cache", PREPARE_FAILED_MESSAGE, 502)
    return ("generic", REPOSITORY_OPERATION_FAILED_MESSAGE, 502)
