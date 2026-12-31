"""GitHub App support for ChangeMind AI: private repositories and webhooks.

This module is deliberately dependency-free. The runtime environment has no
``cryptography`` or ``PyJWT`` installed and ChangeMind keeps a zero-required-
dependency core, so the RS256 app JWT is signed here in pure Python:

* the PEM private key (unencrypted PKCS#8 or PKCS#1 RSA) is parsed with a
  minimal DER/ASN.1 reader to extract the modulus ``n`` and private
  exponent ``d``;
* RSASSA-PKCS1-v1_5 signing with the SHA-256 DigestInfo prefix is done with
  the built-in modular exponentiation ``pow(m, d, n)``.

Encrypted private keys are rejected with a clear error: GitHub issues
unencrypted ``.pem`` keys, and those files must be protected by filesystem
permissions instead (see ``docs/github-app-setup.md``).

Security rules honoured throughout:

* user-facing messages (``GitHubAppError.user_message``) never contain
  secrets, tokens, or local filesystem paths; diagnostics live in
  ``GitHubAppError.detail`` for server-side logs only;
* installation tokens are cached in memory only, never logged, and
  :meth:`GitHubAppClient.redact` strips them (and ``x-access-token``
  credentials) from any string before it is logged or shown;
* the authenticated clone URL embeds a short-lived token: callers must use
  it for a single git operation and never persist or log it.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

__all__ = [
    "GitHubAppConfig",
    "GitHubAppError",
    "GitHubAppClient",
    "make_app_jwt",
    "verify_webhook_signature",
    "parse_webhook_event",
    "build_pr_comment",
]

_DEFAULT_API_BASE = "https://api.github.com"
_USER_AGENT = "ChangeMind-AI"
_API_VERSION = "2022-11-28"

# DER prefix of DigestInfo for SHA-256 (RFC 8017, section 9.2, note 1):
# SEQUENCE { SEQUENCE { OID sha256, NULL }, OCTET STRING } header bytes that
# precede the 32-byte hash inside the PKCS#1 v1.5 encoded message.
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420"
)
# OID 1.2.840.113549.1.1.1 (rsaEncryption), as DER content bytes.
_RSA_ENCRYPTION_OID = bytes.fromhex("2a864886f70d010101")

_NOT_CONFIGURED_MESSAGE = (
    "GitHub App access is not configured on this server yet. "
    "Private repositories need a GitHub App; see the setup guide."
)
_KEY_UNREADABLE_MESSAGE = (
    "The GitHub App private key could not be read on the server. "
    "Check that the key file exists and is readable by the server."
)
_KEY_ENCRYPTED_MESSAGE = (
    "The GitHub App private key is encrypted, which ChangeMind does not "
    "support. Use the unencrypted .pem key downloaded from GitHub and "
    "protect it with file permissions instead."
)
_KEY_INVALID_MESSAGE = (
    "The GitHub App private key is not a valid RSA key. Download a fresh "
    "private key (.pem) from the GitHub App settings and try again."
)
_AUTH_MESSAGE = (
    "GitHub rejected the GitHub App credentials. Check the App ID, the "
    "private key, and that the app is installed on this repository."
)
_NOT_FOUND_MESSAGE = (
    "Repository not found, or the GitHub App does not have access to it. "
    "Install the app on the repository and try again."
)
_NETWORK_MESSAGE = (
    "Could not reach GitHub. Check the server connection and try again."
)
_GITHUB_UNAVAILABLE_MESSAGE = (
    "GitHub is temporarily unavailable. Please try again in a few minutes."
)
_RATE_LIMIT_MESSAGE = (
    "GitHub rate limit reached. Please wait a few minutes and try again."
)
_REQUEST_FAILED_MESSAGE = (
    "The GitHub request could not be completed. Please try again."
)
_NO_INSTALLATION_MESSAGE = (
    "The GitHub App installation could not be determined for this "
    "repository. Install the app on the repository and try again."
)


class GitHubAppError(RuntimeError):
    """A GitHub App failure with separate user copy and log detail.

    ``user_message`` is professional copy that is safe to return to a user
    (it never contains secrets, tokens, or local paths). ``detail`` carries
    diagnostics for server-side logs only and must never be sent to a
    client. ``status_code`` is the GitHub HTTP status when one applies.
    """

    def __init__(self, user_message: str, detail: Optional[str] = None,
                 status_code: Optional[int] = None) -> None:
        super().__init__(user_message)
        self.user_message = user_message
        self.detail = detail or user_message
        self.status_code = status_code


@dataclass
class GitHubAppConfig:
    """GitHub App configuration, normally loaded from the environment.

    ``app_id`` and ``private_key_path`` are required for private-repository
    access. ``webhook_secret`` is additionally required to verify incoming
    webhooks; without it the app can still read private repositories, so it
    is not part of :meth:`missing`. ``installation_id`` is optional: when it
    is not set, the installation is discovered per repository.
    """

    app_id: str = ""
    private_key_path: str = ""
    webhook_secret: Optional[str] = None
    installation_id: Optional[int] = None
    pr_comments_enabled: bool = False
    api_base: str = _DEFAULT_API_BASE

    def __post_init__(self) -> None:
        self.app_id = str(self.app_id or "").strip()
        self.private_key_path = str(self.private_key_path or "").strip()
        if self.webhook_secret is not None:
            self.webhook_secret = str(self.webhook_secret).strip() or None
        if self.installation_id is not None:
            try:
                self.installation_id = int(self.installation_id)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                self.installation_id = None
        self.pr_comments_enabled = bool(self.pr_comments_enabled)
        self.api_base = (str(self.api_base or _DEFAULT_API_BASE)
                         .strip().rstrip("/") or _DEFAULT_API_BASE)

    def __repr__(self) -> str:  # never leak the secret or key path in logs
        return (
            "GitHubAppConfig("
            f"app_id={self.app_id!r}, "
            f"private_key_path={'<set>' if self.private_key_path else None!r}, "
            f"webhook_secret={'<set>' if self.webhook_secret else None!r}, "
            f"installation_id={self.installation_id!r}, "
            f"pr_comments_enabled={self.pr_comments_enabled!r}, "
            f"api_base={self.api_base!r})"
        )

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None
                 ) -> Optional["GitHubAppConfig"]:
        """Build a config from environment variables.

        Reads ``GITHUB_APP_ID``, ``GITHUB_APP_PRIVATE_KEY_PATH``,
        ``GITHUB_WEBHOOK_SECRET``, ``GITHUB_APP_INSTALLATION_ID`` and
        ``CHANGEMIND_PR_COMMENTS`` (``1``/``true``/``yes``/``on`` enable PR
        comments). Returns ``None`` when the app id or the private key path
        is missing, meaning GitHub App access is not configured.
        """
        source: Mapping[str, str] = os.environ if env is None else env

        def _get(name: str) -> str:
            return str(source.get(name) or "").strip()

        app_id = _get("GITHUB_APP_ID")
        private_key_path = _get("GITHUB_APP_PRIVATE_KEY_PATH")
        if not app_id or not private_key_path:
            return None
        installation_raw = _get("GITHUB_APP_INSTALLATION_ID")
        try:
            installation_id: Optional[int] = (
                int(installation_raw) if installation_raw else None
            )
        except ValueError:
            installation_id = None
        return cls(
            app_id=app_id,
            private_key_path=private_key_path,
            webhook_secret=_get("GITHUB_WEBHOOK_SECRET") or None,
            installation_id=installation_id,
            pr_comments_enabled=_get("CHANGEMIND_PR_COMMENTS").lower()
            in {"1", "true", "yes", "on"},
        )

    def missing(self) -> list[str]:
        """Names of required environment variables that are not set."""
        missing: list[str] = []
        if not self.app_id:
            missing.append("GITHUB_APP_ID")
        if not self.private_key_path:
            missing.append("GITHUB_APP_PRIVATE_KEY_PATH")
        return missing

    @property
    def is_configured(self) -> bool:
        """True when private-repository access can be attempted."""
        return not self.missing()

    @property
    def webhooks_configured(self) -> bool:
        """True when incoming webhooks can also be verified."""
        return self.is_configured and bool(self.webhook_secret)


# ---------------------------------------------------------------------------
# Minimal DER/ASN.1 parsing for RSA private keys
# ---------------------------------------------------------------------------

def _read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """Read one DER TLV at ``offset``; return (tag, content, next_offset)."""
    if offset + 2 > len(data):
        raise ValueError("truncated DER")
    tag = data[offset]
    offset += 1
    if tag & 0x1F == 0x1F:
        raise ValueError("multi-byte DER tags are not supported")
    first_length = data[offset]
    offset += 1
    if first_length == 0x80:
        raise ValueError("indefinite DER length is not supported")
    if first_length & 0x80:
        length_bytes = first_length & 0x7F
        if length_bytes == 0 or length_bytes > 4 \
                or offset + length_bytes > len(data):
            raise ValueError("invalid DER length")
        length = int.from_bytes(data[offset:offset + length_bytes], "big")
        offset += length_bytes
    else:
        length = first_length
    end = offset + length
    if end > len(data):
        raise ValueError("DER length exceeds available data")
    return tag, data[offset:end], end


def _sequence_items(content: bytes) -> list[tuple[int, bytes]]:
    items: list[tuple[int, bytes]] = []
    offset = 0
    while offset < len(content):
        tag, item, offset = _read_tlv(content, offset)
        items.append((tag, item))
    return items


def _der_integer(content: bytes) -> int:
    if not content:
        raise ValueError("empty DER integer")
    return int.from_bytes(content, "big", signed=False)


def _parse_pkcs1_rsa_key(der: bytes) -> tuple[int, int]:
    """Extract (n, d) from a PKCS#1 RSAPrivateKey DER sequence."""
    tag, content, end = _read_tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise ValueError("not a DER sequence")
    items = _sequence_items(content)
    # version, modulus n, public exponent e, private exponent d, ...
    if len(items) < 4 or any(item_tag != 0x02 for item_tag, _ in items[:4]):
        raise ValueError("not an RSA private key sequence")
    version = _der_integer(items[0][1])
    if version not in (0, 1):
        raise ValueError(f"unsupported RSA key version {version}")
    modulus = _der_integer(items[1][1])
    private_exponent = _der_integer(items[3][1])
    if modulus <= 0 or private_exponent <= 0 or private_exponent >= modulus:
        raise ValueError("invalid RSA modulus or private exponent")
    return modulus, private_exponent


def _parse_pkcs8_rsa_key(der: bytes) -> tuple[int, int]:
    """Extract (n, d) from an unencrypted PKCS#8 PrivateKeyInfo."""
    tag, content, end = _read_tlv(der, 0)
    if tag != 0x30 or end != len(der):
        raise ValueError("not a DER sequence")
    items = _sequence_items(content)
    # version, algorithm identifier sequence, private key octet string.
    if len(items) < 3 or items[0][0] != 0x02 or items[1][0] != 0x30 \
            or items[2][0] != 0x04:
        raise ValueError("not a PKCS#8 private key")
    algorithm_items = _sequence_items(items[1][1])
    if not algorithm_items or algorithm_items[0][0] != 0x06:
        raise ValueError("missing PKCS#8 algorithm identifier")
    if algorithm_items[0][1] != _RSA_ENCRYPTION_OID:
        raise ValueError("private key is not RSA")
    return _parse_pkcs1_rsa_key(items[2][1])


_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN ([A-Z0-9 ]+)-----(.*?)-----END \1-----", re.DOTALL
)


def _load_rsa_private_key(path: str) -> tuple[int, int]:
    """Load (n, d) from an unencrypted PEM RSA private key file."""
    try:
        text = Path(path).expanduser().read_text(encoding="utf-8",
                                                 errors="strict")
    except (OSError, UnicodeDecodeError) as exc:
        raise GitHubAppError(
            _KEY_UNREADABLE_MESSAGE,
            detail=f"could not read GitHub App private key file: {exc!r}",
        ) from exc

    blocks = _PEM_BLOCK_RE.findall(text)
    if not blocks:
        raise GitHubAppError(
            _KEY_INVALID_MESSAGE,
            detail="private key file contains no PEM block",
        )
    # Prefer a private-key block if the file bundles several blocks.
    label, body = next(
        ((lbl, bdy) for lbl, bdy in blocks if "PRIVATE KEY" in lbl),
        blocks[0],
    )
    label = label.strip()
    if "ENCRYPTED" in label or "ENCRYPTED" in body.upper():
        raise GitHubAppError(
            _KEY_ENCRYPTED_MESSAGE,
            detail=f"encrypted private key (PEM label {label!r}) rejected",
        )
    # Drop traditional PEM header lines such as "Proc-Type: ..." (the
    # encrypted case above has already been rejected); base64 has no colon.
    base64_text = "".join(
        line.strip() for line in body.splitlines() if ":" not in line
    )
    try:
        der = base64.b64decode(base64_text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise GitHubAppError(
            _KEY_INVALID_MESSAGE,
            detail=f"private key PEM body is not valid base64: {exc!r}",
        ) from exc
    try:
        if label == "RSA PRIVATE KEY":
            return _parse_pkcs1_rsa_key(der)
        if label == "PRIVATE KEY":
            return _parse_pkcs8_rsa_key(der)
    except ValueError as exc:
        raise GitHubAppError(
            _KEY_INVALID_MESSAGE,
            detail=f"could not parse RSA private key: {exc}",
        ) from exc
    raise GitHubAppError(
        _KEY_INVALID_MESSAGE,
        detail=f"unsupported PEM label {label!r}; expected an RSA key",
    )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _rs256_sign(signing_input: bytes, modulus: int,
                private_exponent: int) -> bytes:
    """RSASSA-PKCS1-v1_5 signature over SHA-256(signing_input)."""
    digest_info = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(
        signing_input).digest()
    key_bytes = (modulus.bit_length() + 7) // 8
    # EM = 0x00 || 0x01 || PS (0xFF padding) || 0x00 || DigestInfo
    padding_length = key_bytes - len(digest_info) - 3
    if padding_length < 8:
        raise GitHubAppError(
            _KEY_INVALID_MESSAGE,
            detail="RSA key is too small for RS256 signing",
        )
    encoded = (b"\x00\x01" + b"\xff" * padding_length + b"\x00"
               + digest_info)
    signature = pow(int.from_bytes(encoded, "big"), private_exponent,
                    modulus)
    return signature.to_bytes(key_bytes, "big")


def make_app_jwt(config: GitHubAppConfig,
                 now: Optional[float | int | datetime] = None) -> str:
    """Create a short-lived RS256 JWT identifying the GitHub App.

    Claims: ``iss`` is the app id, ``iat`` is 60 seconds in the past (clock
    skew allowance) and ``exp`` is 9 minutes ahead, inside GitHub's
    10-minute maximum. The private key file is read on every call so key
    rotation needs no restart of this module's state.
    """
    if config is None or not config.is_configured:
        missing = ", ".join(config.missing()) if config else "config"
        raise GitHubAppError(
            _NOT_CONFIGURED_MESSAGE,
            detail=f"GitHub App not configured; missing: {missing}",
        )
    if now is None:
        issued_at_base = int(time.time())
    elif isinstance(now, datetime):
        issued_at_base = int(now.timestamp())
    else:
        issued_at_base = int(now)
    issuer: int | str = (int(config.app_id) if config.app_id.isdigit()
                         else config.app_id)
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {
        "iss": issuer,
        "iat": issued_at_base - 60,
        "exp": issued_at_base + 540,
    }
    signing_input = ".".join([
        _b64url(json.dumps(header, separators=(",", ":")).encode("utf-8")),
        _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8")),
    ]).encode("ascii")
    modulus, private_exponent = _load_rsa_private_key(
        config.private_key_path)
    signature = _rs256_sign(signing_input, modulus, private_exponent)
    return signing_input.decode("ascii") + "." + _b64url(signature)


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------

def verify_webhook_signature(secret: str, body: bytes,
                             signature_header: Optional[str]) -> bool:
    """Verify a GitHub ``X-Hub-Signature-256`` header against the raw body.

    The header must be ``sha256=<hex>``; anything missing or malformed is
    rejected. Comparison is constant-time.
    """
    if not secret or not signature_header or body is None:
        return False
    header = str(signature_header).strip()
    prefix = "sha256="
    if not header.startswith(prefix):
        return False
    provided = header[len(prefix):].strip().lower()
    if len(provided) != 64 or any(c not in "0123456789abcdef"
                                   for c in provided):
        return False
    expected = hmac.new(str(secret).encode("utf-8"), bytes(body),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided)


_RELEVANT_PR_ACTIONS = {"opened", "synchronize", "reopened"}
_ZERO_SHA_RE = re.compile(r"^0+$")


def _repo_parts(payload: Mapping[str, Any]) -> tuple[Optional[str],
                                                     Optional[str],
                                                     Optional[str]]:
    repository = payload.get("repository")
    if not isinstance(repository, Mapping):
        return None, None, None
    full_name = str(repository.get("full_name") or "").strip() or None
    owner_obj = repository.get("owner")
    owner = None
    if isinstance(owner_obj, Mapping):
        owner = str(owner_obj.get("login") or "").strip() or None
    repo = str(repository.get("name") or "").strip() or None
    if full_name and "/" in full_name:
        full_owner, _, full_repo = full_name.partition("/")
        owner = owner or full_owner or None
        repo = repo or full_repo or None
    elif owner and repo:
        full_name = f"{owner}/{repo}"
    return full_name, owner, repo


def parse_webhook_event(event: str, payload: dict) -> Optional[dict]:
    """Normalize a GitHub webhook payload, or return ``None`` to ignore it.

    Supported events are ``ping``, ``push`` (branch pushes only; tag pushes
    and branch deletions are ignored) and ``pull_request`` (only the
    ``opened``, ``synchronize`` and ``reopened`` actions). The result always
    has the keys ``event``, ``action``, ``repo_full_name``, ``owner``,
    ``repo``, ``branch``, ``head_sha``, ``installation_id``, ``pr_number``
    and ``sender``; ``action`` is ``None`` for ping/push.
    """
    if not isinstance(payload, Mapping):
        return None
    event_name = str(event or "").strip().lower()
    if event_name not in {"ping", "push", "pull_request"}:
        return None

    repo_full_name, owner, repo = _repo_parts(payload)
    installation = payload.get("installation")
    installation_id = None
    if isinstance(installation, Mapping):
        try:
            installation_id = int(installation.get("id"))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            installation_id = None
    sender_obj = payload.get("sender")
    sender = None
    if isinstance(sender_obj, Mapping):
        sender = str(sender_obj.get("login") or "").strip() or None

    normalized: dict[str, Any] = {
        "event": event_name,
        "action": None,
        "repo_full_name": repo_full_name,
        "owner": owner,
        "repo": repo,
        "branch": None,
        "head_sha": None,
        "installation_id": installation_id,
        "pr_number": None,
        "sender": sender,
    }

    if event_name == "ping":
        return normalized

    if not repo_full_name or not owner or not repo:
        return None

    if event_name == "push":
        if payload.get("deleted"):
            return None
        ref = str(payload.get("ref") or "")
        if not ref.startswith("refs/heads/"):
            return None  # tag push or other ref: nothing to analyze
        branch = ref[len("refs/heads/"):]
        head_sha = str(payload.get("after") or "").strip() or None
        if not head_sha:
            head_commit = payload.get("head_commit")
            if isinstance(head_commit, Mapping):
                head_sha = str(head_commit.get("id") or "").strip() or None
        if not branch or not head_sha or _ZERO_SHA_RE.match(head_sha):
            return None  # branch deletion carries an all-zero "after" sha
        normalized["branch"] = branch
        normalized["head_sha"] = head_sha
        return normalized

    # pull_request
    action = str(payload.get("action") or "").strip().lower()
    if action not in _RELEVANT_PR_ACTIONS:
        return None
    pull_request = payload.get("pull_request")
    if not isinstance(pull_request, Mapping):
        return None
    head = pull_request.get("head")
    if not isinstance(head, Mapping):
        return None
    branch = str(head.get("ref") or "").strip() or None
    head_sha = str(head.get("sha") or "").strip() or None
    pr_number = payload.get("number", pull_request.get("number"))
    try:
        pr_number_int = int(pr_number)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not branch or not head_sha or _ZERO_SHA_RE.match(head_sha):
        return None
    normalized["action"] = action
    normalized["branch"] = branch
    normalized["head_sha"] = head_sha
    normalized["pr_number"] = pr_number_int
    return normalized


# ---------------------------------------------------------------------------
# GitHub API client (installation tokens, PR comments)
# ---------------------------------------------------------------------------

# Injectable HTTP callables, used by tests:
#   http_get(url, headers) -> (status, data)
#   http_post(url, headers, json_body) -> (status, data)
# ``data`` may be a dict, a JSON string/bytes, or plain text. A bare dict
# return is treated as (200, dict). The default implementation uses urllib.
HttpGet = Callable[[str, dict], Any]
HttpPost = Callable[[str, dict, Optional[dict]], Any]

_TOKEN_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
)
_CLONE_CREDENTIAL_RE = re.compile(r"(x-access-token:)[^@\s/]+(@)")
_BEARER_RE = re.compile(r"(?i)(authorization\s*:\s*bearer\s+)\S+")


class GitHubAppClient:
    """Small GitHub App API client with in-memory token caching.

    ``http_post``/``http_get`` are injectable for tests; see the
    ``HttpPost``/``HttpGet`` notes above for the calling convention. All
    failures raise :class:`GitHubAppError` with professional user copy;
    tokens are redacted from every detail string.
    """

    def __init__(self, config: GitHubAppConfig,
                 http_post: Optional[HttpPost] = None,
                 http_get: Optional[HttpGet] = None,
                 timeout: float = 30.0) -> None:
        self.config = config
        self._http_post = http_post
        self._http_get = http_get
        self.timeout = timeout
        self._lock = threading.Lock()
        # installation_id -> (token, expires_at_epoch)
        self._token_cache: dict[int, tuple[str, float]] = {}
        # (owner, repo) lowercased -> installation_id
        self._installation_cache: dict[tuple[str, str], int] = {}

    # -- redaction ---------------------------------------------------------

    @staticmethod
    def redact(text: Any, token: Optional[str] = None) -> str:
        """Strip tokens and clone credentials from any string."""
        result = "" if text is None else str(text)
        if token:
            result = result.replace(str(token), "***")
        result = _CLONE_CREDENTIAL_RE.sub(r"\1***\2", result)
        result = _BEARER_RE.sub(r"\1***", result)
        result = _TOKEN_RE.sub("***", result)
        return result

    # -- HTTP plumbing -----------------------------------------------------

    def _headers(self, bearer: str, *, json_body: bool = False) -> dict:
        headers = {
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/vnd.github+json",
            "User-Agent": _USER_AGENT,
            "X-GitHub-Api-Version": _API_VERSION,
        }
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _default_request(self, method: str, url: str, headers: dict,
                         json_body: Optional[dict]) -> tuple[int, Any]:
        data = None
        if method == "POST":
            data = json.dumps(json_body or {}).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request,
                                        timeout=self.timeout) as response:
                return int(response.status), response.read()
        except urllib.error.HTTPError as exc:
            try:
                return int(exc.code), exc.read()
            except Exception:
                return int(exc.code), b""
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubAppError(
                _NETWORK_MESSAGE,
                detail=self.redact(f"GitHub request failed: {exc!r}"),
            ) from exc

    @staticmethod
    def _normalize_response(result: Any) -> tuple[int, dict]:
        status: Any = 200
        data: Any = result
        if isinstance(result, (tuple, list)) and len(result) == 2:
            status, data = result
        elif hasattr(result, "status") or hasattr(result, "status_code"):
            status = getattr(result, "status",
                             getattr(result, "status_code", 200))
            json_method = getattr(result, "json", None)
            if callable(json_method):
                try:
                    data = json_method()
                except Exception:
                    data = getattr(result, "text", "")
            else:
                data = getattr(result, "text", "")
        try:
            status_int = int(status)
        except (TypeError, ValueError):
            status_int = 0
        if isinstance(data, (bytes, bytearray)):
            data = bytes(data).decode("utf-8", errors="replace")
        if isinstance(data, str):
            text = data.strip()
            if not text:
                return status_int, {}
            try:
                parsed = json.loads(text)
            except ValueError:
                return status_int, {"message": text[:500]}
            data = parsed
        if isinstance(data, dict):
            return status_int, data
        if data is None:
            return status_int, {}
        return status_int, {"message": str(data)[:500]}

    def _request(self, method: str, path: str, bearer: str,
                 json_body: Optional[dict] = None) -> dict:
        url = self.config.api_base + path
        headers = self._headers(bearer, json_body=(method == "POST"))
        try:
            if method == "POST":
                if self._http_post is not None:
                    raw = self._http_post(url, headers, json_body)
                else:
                    raw = self._default_request(method, url, headers,
                                                json_body)
            else:
                if self._http_get is not None:
                    raw = self._http_get(url, headers)
                else:
                    raw = self._default_request(method, url, headers, None)
        except GitHubAppError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError,
                OSError) as exc:
            raise GitHubAppError(
                _NETWORK_MESSAGE,
                detail=self.redact(f"GitHub request failed: {exc!r}",
                                   token=bearer),
            ) from exc
        except Exception as exc:  # injected transport failure
            raise GitHubAppError(
                _REQUEST_FAILED_MESSAGE,
                detail=self.redact(f"GitHub transport error: {exc!r}",
                                   token=bearer),
            ) from exc

        status, data = self._normalize_response(raw)
        if 200 <= status < 300:
            return data
        message = str(data.get("message") or "").strip()
        detail = self.redact(
            f"GitHub API {method} {path} returned {status}: {message}",
            token=bearer,
        )
        if status in (401, 403) and "rate limit" in message.lower():
            raise GitHubAppError(_RATE_LIMIT_MESSAGE, detail=detail,
                                 status_code=status)
        if status == 429:
            raise GitHubAppError(_RATE_LIMIT_MESSAGE, detail=detail,
                                 status_code=status)
        if status in (401, 403):
            raise GitHubAppError(_AUTH_MESSAGE, detail=detail,
                                 status_code=status)
        if status == 404:
            raise GitHubAppError(_NOT_FOUND_MESSAGE, detail=detail,
                                 status_code=status)
        if status >= 500:
            raise GitHubAppError(_GITHUB_UNAVAILABLE_MESSAGE, detail=detail,
                                 status_code=status)
        raise GitHubAppError(_REQUEST_FAILED_MESSAGE, detail=detail,
                             status_code=status)

    # -- tokens ------------------------------------------------------------

    @staticmethod
    def _parse_expiry(value: Any) -> float:
        if isinstance(value, str) and value.strip():
            text = value.strip().replace("Z", "+00:00")
            try:
                parsed = datetime.fromisoformat(text)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.timestamp()
            except ValueError:
                pass
        # GitHub installation tokens live for one hour; assume slightly
        # less when the expiry cannot be parsed.
        return time.time() + 55 * 60

    def clear_token_cache(self,
                          installation_id: Optional[int] = None) -> None:
        with self._lock:
            if installation_id is None:
                self._token_cache.clear()
            else:
                self._token_cache.pop(int(installation_id), None)

    def installation_token(self, installation_id: Optional[int] = None,
                           *, force_refresh: bool = False) -> str:
        """Return a cached or freshly exchanged installation access token."""
        resolved = (installation_id if installation_id is not None
                    else self.config.installation_id)
        if resolved is None:
            raise GitHubAppError(
                _NO_INSTALLATION_MESSAGE,
                detail="no installation id supplied or configured",
            )
        resolved = int(resolved)
        if not force_refresh:
            with self._lock:
                cached = self._token_cache.get(resolved)
            if cached and cached[1] - time.time() > 60:
                return cached[0]
        app_jwt = make_app_jwt(self.config)
        data = self._request(
            "POST", f"/app/installations/{resolved}/access_tokens", app_jwt,
            json_body={},
        )
        token = str(data.get("token") or "").strip()
        if not token:
            raise GitHubAppError(
                _AUTH_MESSAGE,
                detail="GitHub token exchange returned no token",
            )
        expires_at = self._parse_expiry(data.get("expires_at"))
        with self._lock:
            self._token_cache[resolved] = (token, expires_at)
        return token

    def find_installation_id(self, owner: str, repo: str) -> int:
        """Discover which app installation covers ``owner/repo``."""
        owner_clean, repo_clean = _validate_owner_repo(owner, repo)
        cache_key = (owner_clean.lower(), repo_clean.lower())
        with self._lock:
            cached = self._installation_cache.get(cache_key)
        if cached is not None:
            return cached
        app_jwt = make_app_jwt(self.config)
        path = (f"/repos/{urllib.parse.quote(owner_clean, safe='')}"
                f"/{urllib.parse.quote(repo_clean, safe='')}/installation")
        data = self._request("GET", path, app_jwt)
        try:
            installation_id = int(data.get("id"))  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise GitHubAppError(
                _NO_INSTALLATION_MESSAGE,
                detail="GitHub installation lookup returned no id",
            ) from exc
        with self._lock:
            self._installation_cache[cache_key] = installation_id
        return installation_id

    def _token_for_repo(self, owner: str, repo: str) -> tuple[str, int]:
        installation_id = self.config.installation_id
        if installation_id is None:
            installation_id = self.find_installation_id(owner, repo)
        return self.installation_token(installation_id), int(installation_id)

    def token_for_repo(self, owner: str, repo: str) -> str:
        """Installation token for a repository (configured or discovered)."""
        token, _ = self._token_for_repo(owner, repo)
        return token

    @staticmethod
    def authenticated_clone_url(owner: str, repo: str, token: str) -> str:
        """HTTPS clone URL embedding a short-lived installation token.

        The returned URL is a credential: use it for one git operation and
        never persist or log it (pass any related output through
        :meth:`redact` first).
        """
        owner_clean, repo_clean = _validate_owner_repo(owner, repo)
        if not token or not str(token).strip():
            raise GitHubAppError(
                _AUTH_MESSAGE,
                detail="authenticated clone URL requested without a token",
            )
        encoded_token = urllib.parse.quote(str(token).strip(), safe="")
        return (
            f"https://x-access-token:{encoded_token}@github.com/"
            f"{urllib.parse.quote(owner_clean, safe='')}/"
            f"{urllib.parse.quote(repo_clean, safe='')}.git"
        )

    # -- pull request comments ---------------------------------------------

    def post_pr_comment(self, owner: str, repo: str, pr_number: int,
                        body: str, token: Optional[str] = None) -> dict:
        """Post a comment on a pull request; returns the created comment.

        When ``token`` is not supplied one is obtained for the repository
        and a single retry with a fresh token is made if GitHub answers
        401 (for example a cached token was revoked). Whether comments are
        enabled at all (``config.pr_comments_enabled``) is the caller's
        decision; this method always honours an explicit call.
        """
        owner_clean, repo_clean = _validate_owner_repo(owner, repo)
        try:
            number = int(pr_number)
        except (TypeError, ValueError) as exc:
            raise GitHubAppError(
                _REQUEST_FAILED_MESSAGE,
                detail=f"invalid pull request number: {pr_number!r}",
            ) from exc
        if number <= 0 or not str(body or "").strip():
            raise GitHubAppError(
                _REQUEST_FAILED_MESSAGE,
                detail="pull request comment needs a number and a body",
            )
        path = (f"/repos/{urllib.parse.quote(owner_clean, safe='')}"
                f"/{urllib.parse.quote(repo_clean, safe='')}"
                f"/issues/{number}/comments")
        if token is not None:
            return self._request("POST", path, token,
                                 json_body={"body": body})
        fresh_token, installation_id = self._token_for_repo(owner_clean,
                                                            repo_clean)
        try:
            return self._request("POST", path, fresh_token,
                                 json_body={"body": body})
        except GitHubAppError as exc:
            if exc.status_code != 401:
                raise
            self.clear_token_cache(installation_id)
            retry_token = self.installation_token(installation_id,
                                                  force_refresh=True)
            return self._request("POST", path, retry_token,
                                 json_body={"body": body})


def _validate_owner_repo(owner: str, repo: str) -> tuple[str, str]:
    owner_clean = str(owner or "").strip().strip("/")
    repo_clean = str(repo or "").strip().strip("/")
    if repo_clean.lower().endswith(".git"):
        repo_clean = repo_clean[:-4]
    if not owner_clean or not repo_clean or "/" in owner_clean \
            or "/" in repo_clean or any(c.isspace()
                                        for c in owner_clean + repo_clean):
        raise GitHubAppError(
            _NOT_FOUND_MESSAGE,
            detail="invalid repository owner or name",
        )
    return owner_clean, repo_clean


# ---------------------------------------------------------------------------
# Pull request comment rendering
# ---------------------------------------------------------------------------

def _escape_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return (text.replace("\\", "\\\\").replace("|", "\\|")
            .replace("\r", " ").replace("\n", " ").strip())


def _count(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def build_pr_comment(report: dict) -> str:
    """Render an analysis report dict as a Markdown PR comment.

    Expects the analyzer's report shape: ``changed_files``, ``summary``
    (``affected_files``, ``total_affected_files``, ``high_risk``,
    ``medium_risk``, ``tests_to_run_first``), ``affected`` items with
    ``path``/``risk``/``band``/``reasons`` and ``prioritized_tests`` items
    with ``path``/``gradle_command``. Missing pieces degrade gracefully.
    """
    report = report if isinstance(report, Mapping) else {}
    changed = [str(p) for p in (report.get("changed_files") or [])]
    summary = report.get("summary")
    summary = summary if isinstance(summary, Mapping) else {}
    affected = [a for a in (report.get("affected") or [])
                if isinstance(a, Mapping)]
    tests = [t for t in (report.get("prioritized_tests") or [])
             if isinstance(t, Mapping)]

    total_affected = _count(summary.get("total_affected_files"),
                            len(affected))
    high_risk = _count(summary.get("high_risk"))
    medium_risk = _count(summary.get("medium_risk"))
    tests_first = _count(summary.get("tests_to_run_first"), len(tests))

    lines: list[str] = [
        "## ChangeMind AI: Change Impact Analysis",
        "",
        f"**{len(changed)}** changed file(s) · "
        f"**{total_affected}** affected file(s) · "
        f"**{high_risk}** high risk · **{medium_risk}** medium risk · "
        f"**{tests_first}** test(s) to run first",
        "",
    ]

    if changed:
        lines.append("<details><summary>Changed files</summary>")
        lines.append("")
        for path in changed[:20]:
            lines.append(f"- `{_escape_cell(path)}`")
        if len(changed) > 20:
            lines.append(f"- …and {len(changed) - 20} more")
        lines.append("")
        lines.append("</details>")
        lines.append("")

    lines.append("### Top affected files")
    lines.append("")
    if affected:
        lines.append("| File | Risk | Band | Why |")
        lines.append("| --- | ---: | --- | --- |")
        for item in affected[:10]:
            risk_value = item.get("risk")
            try:
                risk_text = f"{float(risk_value):.3f}"  # type: ignore[arg-type]
            except (TypeError, ValueError):
                risk_text = _escape_cell(risk_value) or "-"
            reasons = item.get("reasons") or []
            if isinstance(reasons, (list, tuple)):
                reason_text = "; ".join(str(r) for r in reasons[:2])
            else:
                reason_text = str(reasons)
            lines.append(
                f"| `{_escape_cell(item.get('path'))}` | {risk_text} | "
                f"{_escape_cell(item.get('band')) or '-'} | "
                f"{_escape_cell(reason_text) or '-'} |"
            )
        if total_affected > min(len(affected), 10):
            shown = min(len(affected), 10)
            lines.append("")
            lines.append(
                f"_Showing top {shown} of {total_affected} affected "
                "file(s)._"
            )
    else:
        lines.append("No affected files were identified for this change.")
    lines.append("")

    lines.append("### Tests to run first")
    lines.append("")
    if tests:
        for index, test in enumerate(tests[:5], start=1):
            command = str(test.get("gradle_command") or "").strip()
            suffix = f" — `{_escape_cell(command)}`" if command else ""
            lines.append(
                f"{index}. `{_escape_cell(test.get('path'))}`{suffix}"
            )
        if len(tests) > 5:
            lines.append("")
            lines.append(f"_…and {len(tests) - 5} more prioritized "
                         "test(s) in the full report._")
    else:
        lines.append("No prioritized tests were identified for this "
                     "change.")
    lines.append("")
    lines.append("---")
    lines.append(
        "_Generated by ChangeMind AI. Risk scores are estimates from "
        "structural, semantic and history signals — review before merging. "
        "Repository code is analyzed read-only and is never executed._"
    )
    return "\n".join(lines) + "\n"
