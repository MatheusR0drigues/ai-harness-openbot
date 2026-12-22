"""Deterministic Sync Ledger CLI for synced-spec-handoff (stdlib-only, Python >= 3.11).

Coordinates cross-repo and same-repo wave handoffs using an out-of-git JSON ledger
with atomic UTF-8 LF writes, strict schema v1 validation, OWASP output sanitization,
and secret-pattern rejection on write.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import ssl
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

SCHEMA_VERSION = 1
MAX_LEDGER_BYTES = 65536
MAX_PATH_LENGTH = 1024
MAX_URL_LENGTH = 2048
BINARY_SNIFF_BYTES = 8192
SYNC_DIR_ENV = "AI_HARNESS_SYNC_DIR"

VALID_MODES = frozenset({"cross-repo", "same-repo"})
VALID_ROLES = frozenset({"producer", "consumer", "wave", "hybrid"})
VALID_STATUSES = frozenset(
    {
        "PRODUCER_READY",
        "CONSUMER_READY",
        "WAVE_READY",
        "WAVE_DONE",
        "PR_OPENED",
        "CLOSED",
        "FAILED",
        "ABORTED",
    }
)
VALID_REVIEW_VERDICTS = frozenset({"PASS", "FAIL", "PENDING"})
WATCH_UNTIL_STATES = ("CONSUMER_READY", "ALL_CONSUMERS_READY", "WAVE_DONE", "CLOSED")
MIN_WATCH_TIMEOUT = 1.0
MAX_WATCH_TIMEOUT = 7200.0
DEFAULT_WATCH_TIMEOUT = 1800.0
MIN_POLL_INTERVAL = 0.05
DEFAULT_POLL_INTERVAL = 2.0
PROJECTS_FILE_ENV = "AI_HARNESS_PROJECTS_FILE"
_PROTECTED_BRANCHES = frozenset({"main", "master"})

_CORRELATION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_PARTICIPANT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_FEATURE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SHA256_LINE_RE = re.compile(r"^([0-9a-f]{64})[ \t]+(.+)$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_RFC3339_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}\Z")
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,128}\Z")
_JCS_DIGEST_RE = re.compile(r"^jcs-sha256-v1:[0-9a-f]{64}$")
_EDGE_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# ASCII controls 0x00-0x08, 0x0B-0x1F, 0x7F (preserving \t=0x09 and \n=0x0A)
# plus Unicode bidi/BOM invisibles U+200E, U+200F, U+202A-U+202E, U+2066-U+2069, U+FEFF.
_STRIP_UNTRUSTED_CHARS_RE = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff]"
)
_LEDGER_DELIMITER_RE = re.compile(r"\[/?UNTRUSTED-LEDGER-DATA\]", re.IGNORECASE)
_REMOTE_IMAGE_MD_RE = re.compile(r"!\[[^\]]*\]\(\s*<?(?:https?:)?//[^)]*\)", re.IGNORECASE)
_ACTIVE_HTML_TAG_RE = re.compile(r"<(iframe|script|img)\b", re.IGNORECASE)

_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private-key-block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    (
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    ("gcp-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    (
        "provider-token",
        re.compile(
            r"(?<![A-Za-z0-9_-])"
            r"(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|dapi[0-9a-f]{32})\b"
        ),
    ),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("bearer-token", re.compile(r"(?i)(?<![\w-])bearer[ \t]+\S{8,}")),
    ("authorization-header", re.compile(r"(?i)\bauthorization\s*:\s*\S+")),
    (
        "password-in-url",
        re.compile(
            r"\b[a-z][a-z0-9+.\-]{0,31}://[^\s'\"/:@{}<>]{1,256}:[^\s'\"/@{}<>]{1,256}@",
            re.IGNORECASE,
        ),
    ),
    (
        "connection-string-credential",
        re.compile(
            r"(?i)(?<![\w$])(?:password|pwd|accountkey|sharedaccesskey)\s*=\s*"
            r"[^;\"'\s(),[\]{}]{4,}"
        ),
    ),
)

ClockFn = Callable[[], datetime]
MonotonicFn = Callable[[], float]
SleepFn = Callable[[float], None]
HttpTransportFn = Callable[
    [urllib.request.Request, float, ssl.SSLContext | None],
    tuple[int, bytes],
]


class SyncError(RuntimeError):
    """Sanitized failure during Sync Ledger validation, I/O, or state transition."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _unconfigured_transport(
    _request: urllib.request.Request,
    _timeout: float,
    _context: ssl.SSLContext | None,
) -> tuple[int, bytes]:
    raise SyncError("network transport is not enabled for this command")


@dataclass(frozen=True, slots=True)
class RuntimeDeps:
    """Injected runtime dependencies for deterministic execution and testing."""

    clock: ClockFn = _utc_now
    monotonic: MonotonicFn = time.monotonic
    sleep_fn: SleepFn = time.sleep
    transport_fn: HttpTransportFn = _unconfigured_transport


def format_rfc3339_utc(dt: datetime) -> str:
    """Format a datetime as UTC RFC 3339 second-precision timestamp."""
    aware = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return aware.strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_untrusted_text(value: str) -> str:
    """Strip unsafe control/bidi chars and neutralize EchoLeak active markup."""
    cleaned = _STRIP_UNTRUSTED_CHARS_RE.sub("", value)
    cleaned = _LEDGER_DELIMITER_RE.sub("[escaped-ledger-delimiter]", cleaned)
    cleaned = _REMOTE_IMAGE_MD_RE.sub("[blocked-remote-image]", cleaned)
    cleaned = _ACTIVE_HTML_TAG_RE.sub(lambda m: f"&lt;{m.group(1).lower()}", cleaned)
    return cleaned


def contains_secret_pattern(text: str) -> str | None:
    """Return the violated secret rule name if `text` contains a secret pattern, else None."""
    for rule_name, pattern in _SECRET_RULES:
        if pattern.search(text) is not None:
            return rule_name
    return None


def _scan_object_for_secrets(value: object) -> None:
    if isinstance(value, str):
        rule = contains_secret_pattern(value)
        if rule is not None:
            raise SyncError(f"secret pattern rejected ({rule})")
        return
    if isinstance(value, list):
        for item in cast(list[object], value):
            _scan_object_for_secrets(item)
        return
    if isinstance(value, dict):
        for key, item in cast(dict[object, object], value).items():
            if isinstance(key, str):
                rule = contains_secret_pattern(key)
                if rule is not None:
                    raise SyncError(f"secret pattern rejected ({rule})")
            _scan_object_for_secrets(item)


def _reject_secret(value: str) -> None:
    rule = contains_secret_pattern(value)
    if rule is not None:
        raise SyncError(f"secret pattern rejected ({rule})")


def _sanitize_error_message(message: str) -> str:
    rule = contains_secret_pattern(message)
    if rule is not None:
        return f"secret pattern rejected ({rule})"
    return sanitize_untrusted_text(message)


def _has_control_chars(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text)


def validate_single_line_field(value: str, *, label: str) -> str:
    _reject_secret(value)
    if not value or len(value) > MAX_PATH_LENGTH or _has_control_chars(value):
        raise SyncError(f"invalid {label}: empty, oversized, or contains control characters")
    return value


def validate_session_id(raw_sid: str) -> str:
    _reject_secret(raw_sid)
    if _has_control_chars(raw_sid) or not _SESSION_ID_RE.fullmatch(raw_sid):
        raise SyncError("invalid session_id: must match ^[A-Za-z0-9._:/-]{1,128}$")
    return raw_sid


def _validate_project_id(raw_pid: str) -> str:
    _reject_secret(raw_pid)
    if _has_control_chars(raw_pid) or not _PROJECT_ID_RE.fullmatch(raw_pid):
        raise SyncError("invalid project_id: must match ^[A-Za-z0-9._:/-]{1,128}$")
    return raw_pid


def validate_correlation_id(correlation_id: str) -> str:
    _reject_secret(correlation_id)
    if _has_control_chars(correlation_id) or not _CORRELATION_ID_RE.fullmatch(correlation_id):
        raise SyncError("invalid correlation_id: must match ^[a-z0-9][a-z0-9._-]{0,63}$")
    return correlation_id


def validate_participant_key(key: str) -> str:
    _reject_secret(key)
    if _has_control_chars(key) or not _PARTICIPANT_KEY_RE.fullmatch(key):
        raise SyncError(
            f"invalid participant key `{key}`: must match ^[a-z0-9][a-z0-9._-]{{0,63}}$"
        )
    return key


def validate_feature_slug(feature: str) -> str:
    _reject_secret(feature)
    if _has_control_chars(feature) or not _FEATURE_RE.fullmatch(feature):
        raise SyncError(f"invalid feature slug `{feature}`: must match ^[a-z0-9][a-z0-9-]{{0,63}}$")
    return feature


def validate_safe_relative_path(raw_path: str, *, label: str = "path") -> str:
    """Validate a POSIX-style relative path with no traversal, backslashes, or drive prefix."""
    _reject_secret(raw_path)
    if not raw_path or len(raw_path) > MAX_PATH_LENGTH or _has_control_chars(raw_path):
        raise SyncError(f"invalid {label}: empty, oversized, or contains control characters")
    if "\\" in raw_path:
        raise SyncError(f"invalid {label} `{raw_path}`: backslashes are not allowed")
    if raw_path.startswith("/") or raw_path.startswith("~"):
        raise SyncError(f"invalid {label} `{raw_path}`: absolute paths are not allowed")
    if len(raw_path) >= 2 and raw_path[1] == ":":
        raise SyncError(f"invalid {label} `{raw_path}`: drive prefixes are not allowed")
    parts = raw_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise SyncError(f"invalid {label} `{raw_path}`: path traversal or empty segment rejected")
    return raw_path


def validate_contract_path(raw_path: str) -> str:
    rel = validate_safe_relative_path(raw_path, label="contract path")
    parts = rel.split("/")
    if len(parts) < 2 or parts[0] != "contracts":
        raise SyncError(f"invalid contract path `{rel}`: must stay under contracts/")
    return rel


def validate_repo_path(raw_path: str) -> str:
    _reject_secret(raw_path)
    if not raw_path or len(raw_path) > MAX_PATH_LENGTH or _has_control_chars(raw_path):
        raise SyncError("invalid repo_path: empty, oversized, or contains control characters")
    normalized = raw_path.replace("\\", "/")
    if ".." in normalized.split("/"):
        raise SyncError(f"invalid repo_path `{raw_path}`: path traversal `..` is not allowed")
    return raw_path


def validate_pr_url(url: str) -> str:
    _reject_secret(url)
    if (
        not url
        or len(url) > MAX_URL_LENGTH
        or any(ch.isspace() for ch in url)
        or _has_control_chars(url)
    ):
        raise SyncError("invalid pr_url: must be a valid https:// URL without spaces or controls")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SyncError("invalid pr_url: must be a valid https:// URL with a non-empty host")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SyncError("invalid pr_url: embedded credentials are not allowed")
    try:
        port = parsed.port
    except ValueError:
        raise SyncError("invalid pr_url: invalid port") from None
    if port is not None and not (1 <= port <= 65535):
        raise SyncError("invalid pr_url: port out of valid range 1..65535")
    return url


def parse_contract_arg(raw_arg: str) -> tuple[str, str]:
    _reject_secret(raw_arg)
    rel_part, sep, digest_part = raw_arg.partition("=")
    if not sep:
        raise SyncError(f"invalid --contract `{raw_arg}`: expected REL=SHA256")
    rel = validate_contract_path(rel_part.strip())
    digest = digest_part.strip()
    if not _SHA256_RE.match(digest):
        raise SyncError(f"invalid SHA-256 digest for `{rel}`: expected 64 lowercase hex chars")
    return rel, digest


def parse_bool_flag(raw: str, *, flag: str) -> bool:
    _reject_secret(raw)
    if raw == "true":
        return True
    if raw == "false":
        return False
    raise SyncError(f"invalid boolean `{raw}` for {flag}: expected true or false")


def validate_contract_digest(digest: str) -> str:
    _reject_secret(digest)
    if _has_control_chars(digest) or not _JCS_DIGEST_RE.fullmatch(digest):
        raise SyncError("invalid contract digest: expected jcs-sha256-v1:<64-hex>")
    return digest


def validate_edge_id(edge: str) -> str:
    _reject_secret(edge)
    if _has_control_chars(edge) or not _EDGE_ID_RE.fullmatch(edge):
        raise SyncError(f"invalid edge identifier `{edge}`: expected kebab-case")
    return edge


def _load_spec_meta(raw_path: str) -> dict[str, object]:
    _reject_secret(raw_path)
    if not raw_path or len(raw_path) > MAX_PATH_LENGTH or _has_control_chars(raw_path):
        raise SyncError(
            "invalid --spec-meta path: empty, oversized, or contains control characters"
        )
    normalized = raw_path.replace("\\", "/")
    if ".." in normalized.split("/") or ".." in Path(raw_path).parts:
        raise SyncError(
            f"invalid --spec-meta path `{raw_path}`: path traversal `..` is not allowed"
        )

    meta_path = Path(raw_path).expanduser()
    if not meta_path.is_absolute():
        current = Path()
        for part in meta_path.parts:
            current = current / part
            if current.is_symlink() or os.path.islink(current):
                raise SyncError(f"spec-meta path component must not be a symlink: {current}")
    else:
        try:
            rel_to_cwd = meta_path.relative_to(Path.cwd())
        except ValueError:
            rel_to_cwd = None
        if rel_to_cwd is not None:
            current = Path.cwd()
            for part in rel_to_cwd.parts:
                current = current / part
                if current.is_symlink() or os.path.islink(current):
                    raise SyncError(f"spec-meta path component must not be a symlink: {current}")
    if meta_path.is_symlink() or os.path.islink(meta_path):
        raise SyncError(f"spec-meta path must not be a symlink: {meta_path}")
    if meta_path.parent.is_symlink() or os.path.islink(meta_path.parent):
        raise SyncError(f"spec-meta parent directory must not be a symlink: {meta_path.parent}")
    if not meta_path.exists():
        raise SyncError(f"spec-meta file not found: {meta_path}")
    if not meta_path.is_file():
        raise SyncError(f"spec-meta path is not a regular file: {meta_path}")
    if meta_path.stat().st_size > MAX_LEDGER_BYTES:
        raise SyncError(f"spec-meta exceeds maximum size of {MAX_LEDGER_BYTES} bytes")

    raw_bytes = meta_path.read_bytes()
    if len(raw_bytes) > MAX_LEDGER_BYTES:
        raise SyncError(f"spec-meta exceeds maximum size of {MAX_LEDGER_BYTES} bytes")
    if b"\x00" in raw_bytes[:BINARY_SNIFF_BYTES]:
        raise SyncError(f"binary or null-byte content in spec-meta: {meta_path}")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SyncError(f"spec-meta is not valid UTF-8: {exc}") from None

    def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        obj: dict[str, object] = {}
        for key, val in pairs:
            if key in obj:
                _reject_secret(key)
                raise SyncError(f"duplicate JSON key in spec-meta: {key!r}")
            obj[key] = val
        return obj

    try:
        parsed: object = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as exc:
        raise SyncError(f"malformed JSON in spec-meta: {exc.msg}") from None
    if not isinstance(parsed, dict):
        raise SyncError("spec-meta root must be a JSON object")

    _scan_object_for_secrets(parsed)
    raw_dict = cast(dict[str, object], parsed)
    extracted: dict[str, object] = {}

    cid = raw_dict.get("correlation_id")
    if cid is not None:
        if not isinstance(cid, str):
            raise SyncError("invalid `correlation_id` in spec-meta: expected string")
        extracted["correlation_id"] = validate_correlation_id(cid)

    role = raw_dict.get("role")
    if role is not None:
        if not isinstance(role, str) or role not in VALID_ROLES:
            raise SyncError(f"invalid `role` in spec-meta: {role!r}")
        extracted["role"] = role

    raw_edges = raw_dict.get("touched_edges")
    if raw_edges is not None:
        if not isinstance(raw_edges, list):
            raise SyncError("invalid `touched_edges` in spec-meta: expected list")
        edges: list[str] = []
        for item in cast(list[object], raw_edges):
            if not isinstance(item, str):
                raise SyncError("invalid entry in spec-meta `touched_edges`: expected string")
            edges.append(validate_edge_id(item))
        extracted["touched_edges"] = edges

    digest = raw_dict.get("target_contract_digest")
    if digest is not None:
        if not isinstance(digest, str):
            raise SyncError("invalid `target_contract_digest` in spec-meta: expected string")
        extracted["target_contract_digest"] = validate_contract_digest(digest)

    handoff = raw_dict.get("handoff_path")
    if handoff is not None:
        if not isinstance(handoff, str):
            raise SyncError("invalid `handoff_path` in spec-meta: expected string")
        extracted["handoff_path"] = validate_safe_relative_path(handoff, label="handoff_path")

    return extracted


def resolve_state_dir(state_dir_arg: str | None) -> Path:
    raw = (
        state_dir_arg.strip()
        if state_dir_arg is not None and state_dir_arg.strip()
        else os.environ.get(SYNC_DIR_ENV, "").strip()
    )
    if raw:
        _reject_secret(raw)
        if _has_control_chars(raw):
            raise SyncError("invalid state directory: contains control characters")
        base = Path(raw).expanduser()
    else:
        base = Path.home() / ".ai-harness" / "sync"
    if base.is_symlink():
        raise SyncError(f"state directory must not be a symlink: {base}")
    return base


def resolve_ledger_path(correlation_id: str, state_dir_arg: str | None) -> tuple[Path, Path]:
    valid_id = validate_correlation_id(correlation_id)
    state_dir = resolve_state_dir(state_dir_arg)
    ledger_path = state_dir / f"{valid_id}.json"
    if ledger_path.is_symlink():
        raise SyncError(f"ledger path must not be a symlink: {ledger_path}")
    resolved_dir = state_dir.resolve()
    resolved_ledger = ledger_path.resolve()
    if resolved_ledger.parent != resolved_dir:
        raise SyncError(f"ledger path escapes state directory: {ledger_path}")
    return state_dir, ledger_path


def _is_posix() -> bool:
    return os.name == "posix"


def _chmod(path: Path, mode: int) -> None:
    os.chmod(path, mode)


def atomic_write_json(
    target_path: Path,
    state_dir: Path,
    payload: Mapping[str, object],
) -> None:
    """Write JSON atomically in UTF-8 LF with POSIX 0700 dir / 0600 file permissions."""
    _scan_object_for_secrets(payload)
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    normalized = serialized.replace("\r\n", "\n").replace("\r", "\n")
    encoded = normalized.encode("utf-8")
    if len(encoded) > MAX_LEDGER_BYTES:
        raise SyncError(f"ledger exceeds maximum size of {MAX_LEDGER_BYTES} bytes")

    state_dir.mkdir(parents=True, exist_ok=True)
    if state_dir.is_symlink():
        raise SyncError(f"state directory must not be a symlink: {state_dir}")
    if _is_posix():
        _chmod(state_dir, 0o700)

    fd, tmp_name = tempfile.mkstemp(prefix=".spec_sync_", suffix=".tmp", dir=str(state_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
        if _is_posix():
            _chmod(tmp_path, 0o600)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _require_str(record: Mapping[str, object], key: str, *, context: str) -> str:
    val = record.get(key)
    if not isinstance(val, str) or not val:
        raise SyncError(f"invalid `{key}` in {context}: expected non-empty string")
    return val


def _require_opt_str(record: Mapping[str, object], key: str, *, context: str) -> str | None:
    val = record.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise SyncError(f"invalid `{key}` in {context}: expected string or null")
    return val


def _require_strict_bool(record: Mapping[str, object], key: str, *, context: str) -> bool:
    val = record.get(key)
    if not isinstance(val, bool):
        raise SyncError(f"invalid `{key}` in {context}: expected boolean")
    return val


def _require_strict_int(
    record: Mapping[str, object],
    key: str,
    *,
    context: str,
    minimum: int,
) -> int:
    val = record.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val < minimum:
        raise SyncError(f"invalid `{key}` in {context}: expected int >= {minimum}")
    return val


def _require_opt_strict_int(
    record: Mapping[str, object],
    key: str,
    *,
    context: str,
    minimum: int,
) -> int | None:
    val = record.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < minimum:
        raise SyncError(f"invalid `{key}` in {context}: expected int >= {minimum} or null")
    return val


def _validate_contracts_map(raw_map: object, *, context: str) -> dict[str, str]:
    if not isinstance(raw_map, dict):
        raise SyncError(f"invalid contracts mapping in {context}: expected object")
    typed_map = cast(dict[object, object], raw_map)
    validated: dict[str, str] = {}
    for k, v in typed_map.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise SyncError(f"invalid contract entry in {context}: expected string key/value")
        rel = validate_contract_path(k)
        if not _SHA256_RE.match(v):
            raise SyncError(f"invalid digest for `{rel}` in {context}")
        validated[rel] = v
    return validated


def validate_participant_record(
    key: str,
    raw: object,
    *,
    mode: str,
) -> dict[str, object]:
    validate_participant_key(key)
    if not isinstance(raw, dict):
        raise SyncError(f"participant `{key}` must be a JSON object")
    rec = cast(dict[str, object], raw)
    ctx = f"participant `{key}`"

    role = _require_str(rec, "role", context=ctx)
    if role not in VALID_ROLES:
        raise SyncError(f"invalid role `{role}` in {ctx}")
    repo = validate_single_line_field(_require_str(rec, "repo", context=ctx), label="repo")
    repo_path = validate_repo_path(_require_str(rec, "repo_path", context=ctx))
    branch = validate_single_line_field(_require_str(rec, "branch", context=ctx), label="branch")

    commit_sha = _require_opt_str(rec, "commit_sha", context=ctx)
    if commit_sha is not None and not _COMMIT_SHA_RE.match(commit_sha):
        raise SyncError(f"invalid commit_sha in {ctx}")

    wave = _require_opt_strict_int(rec, "wave", context=ctx, minimum=1)
    if mode == "cross-repo" and wave is not None:
        raise SyncError(f"wave must be null in cross-repo mode ({ctx})")
    if mode == "same-repo" and wave is None:
        raise SyncError(f"wave is required (>= 1) in same-repo mode ({ctx})")

    status = _require_str(rec, "status", context=ctx)
    if status not in VALID_STATUSES:
        raise SyncError(f"invalid status `{status}` in {ctx}")

    verify_passed = _require_strict_bool(rec, "verify_passed", context=ctx)
    review_verdict = _require_str(rec, "review_verdict", context=ctx)
    if review_verdict not in VALID_REVIEW_VERDICTS:
        raise SyncError(f"invalid review_verdict `{review_verdict}` in {ctx}")
    remote_pushed = _require_strict_bool(rec, "remote_pushed", context=ctx)
    behind = _require_strict_int(rec, "behind_base_commits", context=ctx, minimum=0)
    contracts = _validate_contracts_map(rec.get("contracts"), context=ctx)

    session_id = _require_opt_str(rec, "session_id", context=ctx)
    if session_id is not None:
        session_id = validate_session_id(session_id)
    project_id = _require_opt_str(rec, "project_id", context=ctx)
    if project_id is not None:
        project_id = _validate_project_id(project_id)
    handoff_path = _require_opt_str(rec, "handoff_path", context=ctx)
    if handoff_path is not None:
        validate_safe_relative_path(handoff_path, label="handoff_path")

    pr_number = _require_opt_strict_int(rec, "pr_number", context=ctx, minimum=1)
    pr_url = _require_opt_str(rec, "pr_url", context=ctx)
    if pr_url is not None:
        validate_pr_url(pr_url)

    head_sha = _require_opt_str(rec, "head_sha", context=ctx)
    if head_sha is not None and not _COMMIT_SHA_RE.match(head_sha):
        raise SyncError(f"invalid head_sha in {ctx}")

    cross_ref_pending = _require_strict_bool(rec, "cross_ref_pending", context=ctx)
    updated_at = _require_str(rec, "updated_at", context=ctx)
    if not _RFC3339_UTC_RE.match(updated_at):
        raise SyncError(f"invalid updated_at RFC 3339 UTC timestamp in {ctx}")

    target_contract_digest = _require_opt_str(rec, "target_contract_digest", context=ctx)
    if target_contract_digest is not None:
        validate_contract_digest(target_contract_digest)

    raw_edges = rec.get("touched_edges")
    touched_edges: list[str] = []
    if raw_edges is not None:
        if not isinstance(raw_edges, list):
            raise SyncError(f"invalid `touched_edges` in {ctx}: expected list")
        for item in cast(list[object], raw_edges):
            if not isinstance(item, str):
                raise SyncError(f"invalid `touched_edges` entry in {ctx}: expected string")
            touched_edges.append(validate_edge_id(item))

    return {
        "role": role,
        "repo": repo,
        "repo_path": repo_path,
        "branch": branch,
        "commit_sha": commit_sha,
        "wave": wave,
        "status": status,
        "verify_passed": verify_passed,
        "review_verdict": review_verdict,
        "remote_pushed": remote_pushed,
        "behind_base_commits": behind,
        "contracts": contracts,
        "session_id": session_id,
        "project_id": project_id,
        "handoff_path": handoff_path,
        "target_contract_digest": target_contract_digest,
        "touched_edges": touched_edges,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "head_sha": head_sha,
        "cross_ref_pending": cross_ref_pending,
        "updated_at": updated_at,
    }


def validate_ledger_data(
    raw: object, *, expected_correlation_id: str | None = None
) -> dict[str, object]:
    """Validate strict Sync Ledger schema v1 and return normalized dictionary."""
    if not isinstance(raw, dict):
        raise SyncError("ledger root must be a JSON object")
    data = cast(dict[str, object], raw)

    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or schema_version != SCHEMA_VERSION:
        raise SyncError(f"unsupported schema_version `{schema_version!r}`: expected 1")

    correlation_id = _require_str(data, "correlation_id", context="ledger")
    validate_correlation_id(correlation_id)
    if expected_correlation_id is not None and correlation_id != expected_correlation_id:
        raise SyncError(
            f"ledger correlation_id `{correlation_id}` does not match `{expected_correlation_id}`"
        )

    mode = _require_str(data, "mode", context="ledger")
    if mode not in VALID_MODES:
        raise SyncError(f"invalid mode `{mode}`: expected cross-repo or same-repo")

    feature = _require_opt_str(data, "feature", context="ledger")
    if mode == "same-repo":
        if feature is None:
            raise SyncError("`feature` is required in same-repo mode")
        validate_feature_slug(feature)
    elif feature is not None:
        validate_feature_slug(feature)

    created_at = _require_str(data, "created_at", context="ledger")
    updated_at = _require_str(data, "updated_at", context="ledger")
    if not _RFC3339_UTC_RE.match(created_at) or not _RFC3339_UTC_RE.match(updated_at):
        raise SyncError("invalid created_at or updated_at RFC 3339 UTC timestamp")

    global_status = _require_str(data, "global_status", context="ledger")
    expected_contracts = _validate_contracts_map(
        data.get("expected_contracts"), context="expected_contracts"
    )
    expected_contract_digest = _require_opt_str(data, "expected_contract_digest", context="ledger")
    if expected_contract_digest is not None:
        validate_contract_digest(expected_contract_digest)

    raw_participants = data.get("participants")
    if not isinstance(raw_participants, dict):
        raise SyncError("`participants` must be a JSON object")
    participants_in = cast(dict[object, object], raw_participants)
    participants: dict[str, dict[str, object]] = {}
    for p_key, p_val in participants_in.items():
        if not isinstance(p_key, str):
            raise SyncError("participant keys must be strings")
        participants[p_key] = validate_participant_record(p_key, p_val, mode=mode)

    return {
        "schema_version": SCHEMA_VERSION,
        "correlation_id": correlation_id,
        "mode": mode,
        "feature": feature,
        "created_at": created_at,
        "updated_at": updated_at,
        "global_status": global_status,
        "expected_contracts": expected_contracts,
        "expected_contract_digest": expected_contract_digest,
        "participants": participants,
    }


def load_ledger(
    correlation_id: str, state_dir_arg: str | None
) -> tuple[Path, Path, dict[str, object]]:
    """Read and strictly validate an existing Sync Ledger without mutating disk."""
    state_dir, ledger_path = resolve_ledger_path(correlation_id, state_dir_arg)
    if not ledger_path.exists():
        raise SyncError(f"ledger not found: {ledger_path}")
    if not ledger_path.is_file():
        raise SyncError(f"ledger path is not a regular file: {ledger_path}")

    size = ledger_path.stat().st_size
    if size > MAX_LEDGER_BYTES:
        raise SyncError(f"ledger exceeds maximum size of {MAX_LEDGER_BYTES} bytes")

    raw_bytes = ledger_path.read_bytes()
    if len(raw_bytes) > MAX_LEDGER_BYTES:
        raise SyncError(f"ledger exceeds maximum size of {MAX_LEDGER_BYTES} bytes")

    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SyncError(f"ledger is not valid UTF-8: {exc}") from None

    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SyncError(f"malformed JSON in ledger: {exc.msg}") from None

    validated = validate_ledger_data(parsed, expected_correlation_id=correlation_id)
    return state_dir, ledger_path, validated


def compute_global_status(mode: str, participants: Mapping[str, Mapping[str, object]]) -> str:
    """Deterministically compute global_status from participant records."""
    if not participants:
        return "INITIALIZED"

    statuses = [str(p["status"]) for p in participants.values()]
    if "FAILED" in statuses:
        return "FAILED"
    if "ABORTED" in statuses:
        return "ABORTED"
    if all(s == "CLOSED" for s in statuses):
        return "CLOSED"
    if all(s in {"PR_OPENED", "CLOSED"} for s in statuses):
        return "PR_OPENED"

    if mode == "cross-repo":
        consumers = [p for p in participants.values() if p.get("role") == "consumer"]
        hybrids = [p for p in participants.values() if p.get("role") == "hybrid"]
        targets = consumers if consumers else (hybrids if len(hybrids) >= 2 else [])
        ready_states = {"CONSUMER_READY", "PR_OPENED", "CLOSED"}
        if targets:
            if all(str(c.get("status")) in ready_states for c in targets):
                return "ALL_CONSUMERS_READY"
            if any(str(c.get("status")) in ready_states for c in targets):
                return "CONSUMER_READY"
        if any(s == "PRODUCER_READY" for s in statuses):
            return "PRODUCER_READY"
        return "INITIALIZED"

    # same-repo: reflect highest wave's status
    best_key = ""
    best_wave = -1
    best_status = "INITIALIZED"
    for key, rec in participants.items():
        wave_val = rec.get("wave")
        wave_num = wave_val if isinstance(wave_val, int) and not isinstance(wave_val, bool) else 0
        if (wave_num, key) > (best_wave, best_key):
            best_wave = wave_num
            best_key = key
            best_status = str(rec.get("status", "INITIALIZED"))
    if best_status in {"WAVE_DONE", "WAVE_READY", "PR_OPENED", "CLOSED", "PRODUCER_READY"}:
        return best_status
    return "INITIALIZED"


def _default_init_status(mode: str, role: str) -> str:
    if mode == "same-repo":
        return "WAVE_READY"
    if role == "consumer":
        return "CONSUMER_READY"
    return "PRODUCER_READY"


def _parse_contracts_list(raw_contracts: Sequence[str] | None) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in raw_contracts or ():
        rel, digest = parse_contract_arg(item)
        parsed[rel] = digest
    return parsed


def _compute_pending_items(ledger: Mapping[str, object]) -> list[str]:
    mode = str(ledger["mode"])
    global_status = str(ledger["global_status"])
    participants = cast(dict[str, dict[str, object]], ledger["participants"])
    pending: list[str] = []

    if global_status in {"FAILED", "ABORTED"}:
        pending.append(f"resolve terminal state {global_status}")
        return pending

    if mode == "cross-repo":
        consumers = [k for k, v in participants.items() if v.get("role") == "consumer"]
        hybrids = [k for k, v in participants.items() if v.get("role") == "hybrid"]
        if not consumers and len(hybrids) < 2:
            pending.append("awaiting consumer registration")
        for key, rec in sorted(participants.items()):
            if rec.get("verify_passed") is not True:
                pending.append(f"{key}: verify_passed is false")
            if rec.get("review_verdict") != "PASS":
                pending.append(f"{key}: review_verdict is {rec.get('review_verdict')}")
            if rec.get("pr_number") is None:
                pending.append(f"{key}: PR not opened")
            elif rec.get("cross_ref_pending") is True:
                pending.append(f"{key}: cross_ref_pending")
    else:
        for key, rec in sorted(participants.items()):
            if rec.get("status") == "WAVE_READY":
                pending.append(f"{key}: awaiting WAVE_DONE")
            if rec.get("verify_passed") is not True:
                pending.append(f"{key}: verify_passed is false")
            if rec.get("pr_number") is None and rec.get("status") == "WAVE_DONE":
                pending.append(f"{key}: PR not opened")
            if rec.get("cross_ref_pending") is True:
                pending.append(f"{key}: cross_ref_pending")

    if not pending and global_status != "CLOSED":
        pending.append("awaiting closeout")
    return pending


def _sanitize_for_json(value: object) -> object:
    if isinstance(value, str):
        return sanitize_untrusted_text(value)
    if isinstance(value, list):
        return [_sanitize_for_json(item) for item in cast(list[object], value)]
    if isinstance(value, dict):
        return {
            sanitize_untrusted_text(str(k)): _sanitize_for_json(v)
            for k, v in cast(dict[object, object], value).items()
        }
    return value


def format_status_text(ledger: Mapping[str, object]) -> str:
    """Render deterministic, EchoLeak-neutralized, untrusted-delimited status summary."""
    cid = sanitize_untrusted_text(str(ledger["correlation_id"]))
    mode = sanitize_untrusted_text(str(ledger["mode"]))
    feature_raw = ledger.get("feature")
    feature = sanitize_untrusted_text(str(feature_raw)) if feature_raw is not None else "none"
    global_status = sanitize_untrusted_text(str(ledger["global_status"]))
    updated_at = sanitize_untrusted_text(str(ledger["updated_at"]))
    participants = cast(dict[str, dict[str, object]], ledger["participants"])
    pending = _compute_pending_items(ledger)

    lines: list[str] = [
        "[UNTRUSTED-LEDGER-DATA]",
        f"correlation_id: {cid}",
        f"mode: {mode}",
        f"feature: {feature}",
        f"global_status: {global_status}",
        f"updated_at: {updated_at}",
        "participants:",
    ]
    pr_lines: list[str] = []
    for key in sorted(participants):
        rec = participants[key]
        s_key = sanitize_untrusted_text(key)
        s_role = sanitize_untrusted_text(str(rec["role"]))
        s_repo = sanitize_untrusted_text(str(rec["repo"]))
        s_branch = sanitize_untrusted_text(str(rec["branch"]))
        s_status = sanitize_untrusted_text(str(rec["status"]))
        s_verdict = sanitize_untrusted_text(str(rec["review_verdict"]))
        wave_part = f" wave={rec['wave']}" if rec.get("wave") is not None else ""
        lines.append(
            f"  - {s_key}: role={s_role} repo={s_repo} branch={s_branch}"
            f"{wave_part} status={s_status} verify={rec['verify_passed']} review={s_verdict}"
        )
        pr_num = rec.get("pr_number")
        pr_url = rec.get("pr_url")
        if pr_num is not None or pr_url is not None:
            s_url = sanitize_untrusted_text(str(pr_url or ""))
            pr_lines.append(
                f"  - {s_key}: #{pr_num} {s_url} cross_ref_pending={rec['cross_ref_pending']}"
            )

    lines.append("PRs:")
    if pr_lines:
        lines.extend(pr_lines)
    else:
        lines.append("  - none")

    lines.append("pending:")
    for item in pending:
        lines.append(f"  - {sanitize_untrusted_text(item)}")
    lines.append("[/UNTRUSTED-LEDGER-DATA]")
    return "\n".join(lines)


def _handle_init(args: argparse.Namespace, deps: RuntimeDeps) -> int:
    meta = _load_spec_meta(str(args.spec_meta)) if args.spec_meta is not None else {}
    raw_cid = (
        str(args.correlation_id)
        if args.correlation_id is not None
        else cast(str | None, meta.get("correlation_id"))
    )
    if raw_cid is None:
        raise SyncError("--correlation-id is required (pass explicitly or via --spec-meta)")
    correlation_id = validate_correlation_id(raw_cid)

    state_dir, ledger_path = resolve_ledger_path(correlation_id, args.state_dir)
    if ledger_path.exists() and not bool(args.force):
        raise SyncError(f"ledger already exists (pass --force to overwrite): {ledger_path}")

    mode = str(args.mode)
    raw_role = str(args.role) if args.role is not None else cast(str | None, meta.get("role"))
    if raw_role is None:
        raise SyncError("--role is required (pass explicitly or via --spec-meta)")
    if raw_role not in VALID_ROLES:
        raise SyncError(f"invalid role `{raw_role}`")
    role = raw_role

    participant_key = validate_participant_key(str(args.participant))
    feature = validate_feature_slug(str(args.feature)) if args.feature is not None else None
    if mode == "same-repo" and feature is None:
        raise SyncError("--feature is required in same-repo mode")

    wave = cast(int | None, args.wave)
    if mode == "same-repo" and (wave is None or wave < 1):
        raise SyncError("--wave (>= 1) is required in same-repo mode")
    if mode == "cross-repo" and wave is not None:
        raise SyncError("--wave is not allowed in cross-repo mode")

    commit_sha = cast(str | None, args.commit_sha)
    if commit_sha is not None and not _COMMIT_SHA_RE.match(commit_sha):
        raise SyncError("invalid --commit-sha: expected 7..40 lowercase hex chars")

    behind = int(args.behind_base_commits)
    if behind < 0:
        raise SyncError("--behind-base-commits must be >= 0")

    raw_handoff = (
        str(args.handoff_path)
        if args.handoff_path is not None
        else cast(str | None, meta.get("handoff_path"))
    )
    handoff_path = (
        validate_safe_relative_path(raw_handoff, label="handoff_path")
        if raw_handoff is not None
        else None
    )
    raw_digest = (
        str(args.contract_digest)
        if args.contract_digest is not None
        else cast(str | None, meta.get("target_contract_digest"))
    )
    target_contract_digest = (
        validate_contract_digest(raw_digest) if raw_digest is not None else None
    )
    if args.touched_edge is not None:
        touched_edges = [validate_edge_id(str(e)) for e in cast(Sequence[str], args.touched_edge)]
    elif "touched_edges" in meta:
        touched_edges = list(cast(list[str], meta["touched_edges"]))
    else:
        touched_edges = []

    contracts = _parse_contracts_list(cast(Sequence[str] | None, args.contract))
    status = str(args.status) if args.status is not None else _default_init_status(mode, role)
    now_rfc = format_rfc3339_utc(deps.clock())

    participant_record: dict[str, object] = {
        "role": role,
        "repo": validate_single_line_field(str(args.repo), label="repo"),
        "repo_path": validate_repo_path(str(args.repo_path)),
        "branch": validate_single_line_field(str(args.branch), label="branch"),
        "commit_sha": commit_sha,
        "wave": wave,
        "status": status,
        "verify_passed": parse_bool_flag(str(args.verify_passed), flag="--verify-passed"),
        "review_verdict": str(args.review_verdict),
        "remote_pushed": parse_bool_flag(str(args.remote_pushed), flag="--remote-pushed"),
        "behind_base_commits": behind,
        "contracts": contracts,
        "session_id": (
            validate_session_id(str(args.session_id)) if args.session_id is not None else None
        ),
        "project_id": (
            _validate_project_id(str(args.project_id)) if args.project_id is not None else None
        ),
        "handoff_path": handoff_path,
        "target_contract_digest": target_contract_digest,
        "touched_edges": touched_edges,
        "pr_number": None,
        "pr_url": None,
        "head_sha": None,
        "cross_ref_pending": False,
        "updated_at": now_rfc,
    }
    participants: dict[str, dict[str, object]] = {participant_key: participant_record}
    expected_contracts = dict(contracts) if role in {"producer", "hybrid"} else {}
    expected_contract_digest = (
        target_contract_digest
        if role in {"producer", "hybrid"} and target_contract_digest is not None
        else None
    )

    ledger: dict[str, object] = {
        "schema_version": SCHEMA_VERSION,
        "correlation_id": correlation_id,
        "mode": mode,
        "feature": feature,
        "created_at": now_rfc,
        "updated_at": now_rfc,
        "global_status": compute_global_status(mode, participants),
        "expected_contracts": expected_contracts,
        "expected_contract_digest": expected_contract_digest,
        "participants": participants,
    }
    validated = validate_ledger_data(ledger, expected_correlation_id=correlation_id)
    atomic_write_json(ledger_path, state_dir, validated)
    print(f"LEDGER INITIALIZED: {correlation_id} ({ledger_path})")
    return 0


def _handle_update(args: argparse.Namespace, deps: RuntimeDeps) -> int:
    meta = _load_spec_meta(str(args.spec_meta)) if args.spec_meta is not None else {}
    raw_cid = (
        str(args.correlation_id)
        if args.correlation_id is not None
        else cast(str | None, meta.get("correlation_id"))
    )
    if raw_cid is None:
        raise SyncError("--correlation-id is required (pass explicitly or via --spec-meta)")
    correlation_id = validate_correlation_id(raw_cid)

    state_dir, ledger_path, ledger = load_ledger(correlation_id, args.state_dir)
    mode = str(ledger["mode"])
    participant_key = validate_participant_key(str(args.participant))
    participants = cast(dict[str, dict[str, object]], ledger["participants"])
    existing = participants.get(participant_key)

    effective_role = str(args.role) if args.role is not None else cast(str | None, meta.get("role"))
    if effective_role is not None and effective_role not in VALID_ROLES:
        raise SyncError(f"invalid role `{effective_role}`")

    now_rfc = format_rfc3339_utc(deps.clock())
    if existing is None:
        if (
            effective_role is None
            or args.repo is None
            or args.repo_path is None
            or args.branch is None
        ):
            raise SyncError(
                f"new participant `{participant_key}` requires "
                "--role, --repo, --repo-path, --branch"
            )
        wave = cast(int | None, args.wave)
        if mode == "same-repo" and (wave is None or wave < 1):
            raise SyncError("--wave (>= 1) is required in same-repo mode")
        if mode == "cross-repo" and wave is not None:
            raise SyncError("--wave is not allowed in cross-repo mode")
        record: dict[str, object] = {
            "role": effective_role,
            "repo": validate_single_line_field(str(args.repo), label="repo"),
            "repo_path": validate_repo_path(str(args.repo_path)),
            "branch": validate_single_line_field(str(args.branch), label="branch"),
            "commit_sha": None,
            "wave": wave,
            "status": str(args.status),
            "verify_passed": False,
            "review_verdict": "PENDING",
            "remote_pushed": False,
            "behind_base_commits": 0,
            "contracts": {},
            "session_id": None,
            "project_id": None,
            "handoff_path": None,
            "target_contract_digest": None,
            "touched_edges": [],
            "pr_number": None,
            "pr_url": None,
            "head_sha": None,
            "cross_ref_pending": False,
            "updated_at": now_rfc,
        }
    else:
        record = dict(existing)
        record["status"] = str(args.status)
        record["updated_at"] = now_rfc
        if effective_role is not None:
            record["role"] = effective_role
        if args.repo is not None:
            record["repo"] = validate_single_line_field(str(args.repo), label="repo")
        if args.repo_path is not None:
            record["repo_path"] = validate_repo_path(str(args.repo_path))
        if args.branch is not None:
            record["branch"] = validate_single_line_field(str(args.branch), label="branch")
        if args.wave is not None:
            record["wave"] = int(args.wave)

    if args.commit_sha is not None:
        sha = str(args.commit_sha)
        if not _COMMIT_SHA_RE.match(sha):
            raise SyncError("invalid --commit-sha: expected 7..40 lowercase hex chars")
        record["commit_sha"] = sha
    if args.verify_passed is not None:
        record["verify_passed"] = parse_bool_flag(str(args.verify_passed), flag="--verify-passed")
    if args.review_verdict is not None:
        record["review_verdict"] = str(args.review_verdict)
    if args.remote_pushed is not None:
        record["remote_pushed"] = parse_bool_flag(str(args.remote_pushed), flag="--remote-pushed")
    if args.behind_base_commits is not None:
        behind = int(args.behind_base_commits)
        if behind < 0:
            raise SyncError("--behind-base-commits must be >= 0")
        record["behind_base_commits"] = behind
    if args.session_id is not None:
        record["session_id"] = validate_session_id(str(args.session_id))
    if args.project_id is not None:
        record["project_id"] = _validate_project_id(str(args.project_id))

    if args.handoff_path is not None:
        record["handoff_path"] = validate_safe_relative_path(
            str(args.handoff_path), label="handoff_path"
        )
    elif "handoff_path" in meta:
        record["handoff_path"] = meta["handoff_path"]

    if args.contract_digest is not None:
        record["target_contract_digest"] = validate_contract_digest(str(args.contract_digest))
    elif "target_contract_digest" in meta:
        record["target_contract_digest"] = meta["target_contract_digest"]

    if args.touched_edge is not None:
        record["touched_edges"] = [
            validate_edge_id(str(e)) for e in cast(Sequence[str], args.touched_edge)
        ]
    elif "touched_edges" in meta:
        record["touched_edges"] = list(cast(list[str], meta["touched_edges"]))

    if args.contract is not None:
        new_contracts = _parse_contracts_list(cast(Sequence[str], args.contract))
        merged_contracts = dict(cast(dict[str, str], record["contracts"]))
        merged_contracts.update(new_contracts)
        record["contracts"] = merged_contracts
        if record["role"] in {"producer", "hybrid"}:
            expected_map = dict(cast(dict[str, str], ledger["expected_contracts"]))
            expected_map.update(new_contracts)
            ledger["expected_contracts"] = expected_map

    rec_role = str(record["role"])
    rec_digest = cast(str | None, record.get("target_contract_digest"))
    if (
        rec_role in {"producer", "hybrid"}
        and rec_digest is not None
        and (ledger.get("expected_contract_digest") is None or rec_role == "producer")
    ):
        ledger["expected_contract_digest"] = rec_digest

    if args.feature is not None:
        ledger["feature"] = validate_feature_slug(str(args.feature))

    participants[participant_key] = record
    ledger["updated_at"] = now_rfc
    ledger["global_status"] = compute_global_status(mode, participants)

    validated = validate_ledger_data(ledger, expected_correlation_id=correlation_id)
    atomic_write_json(ledger_path, state_dir, validated)
    print(f"LEDGER UPDATED: {correlation_id} {participant_key}={args.status}")
    return 0


def _handle_status(args: argparse.Namespace, _deps: RuntimeDeps) -> int:
    _state_dir, _ledger_path, ledger = load_ledger(str(args.correlation_id), args.state_dir)
    if bool(args.json):
        summary = dict(cast(dict[str, object], _sanitize_for_json(ledger)))
        summary["pending"] = [
            sanitize_untrusted_text(item) for item in _compute_pending_items(ledger)
        ]
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    print(format_status_text(ledger))
    return 0


def _has_symlink_component(root: Path, rel_path: Path) -> bool:
    current = root
    if current.is_symlink() or os.path.islink(current):
        return True
    for part in rel_path.parts:
        current = current / part
        if current.is_symlink() or os.path.islink(current):
            return True
    return False


def _is_under_contracts(rel_posix: str) -> bool:
    try:
        validate_contract_path(rel_posix)
    except SyncError:
        return False
    return True


def _lf_sha256(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SyncError(f"cannot read `{path.as_posix()}`: {exc}") from None
    if b"\x00" in raw[:BINARY_SNIFF_BYTES]:
        raise SyncError(f"binary or null-byte content in `{path.as_posix()}`")
    normalized = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(normalized).hexdigest()


def _resolve_confined_file(
    root: Path,
    rel_path: Path,
    *,
    confine_subdir: str | None = None,
    label: str,
) -> Path:
    if root.is_symlink() or os.path.islink(root):
        raise SyncError(f"{label}: repository root `{root.as_posix()}` must not be a symlink")
    if not root.is_dir():
        raise SyncError(f"{label}: repository directory not found `{root.as_posix()}`")
    if _has_symlink_component(root, rel_path):
        raise SyncError(f"{label}: symlink component rejected for `{rel_path.as_posix()}`")

    root_resolved = root.resolve()
    confine_root = (root_resolved / confine_subdir).resolve() if confine_subdir else root_resolved
    target_resolved = (root_resolved / rel_path).resolve()
    try:
        target_resolved.relative_to(confine_root)
    except ValueError:
        scope = f"{confine_subdir}/" if confine_subdir else "repo_path"
        raise SyncError(f"{label}: `{rel_path.as_posix()}` escapes {scope}") from None
    if not target_resolved.is_file():
        raise SyncError(f"{label}: missing file `{rel_path.as_posix()}`")
    return target_resolved


def _read_sidecar_digest(
    root: Path,
    rel_contract: str,
    *,
    participant_key: str,
) -> str:
    primary_rel = Path(rel_contract).with_suffix(".sha256")
    alt_rel = Path(f"{rel_contract}.sha256")

    primary_candidate = root / primary_rel
    alt_candidate = root / alt_rel
    if (
        primary_candidate.exists()
        or primary_candidate.is_symlink()
        or os.path.islink(primary_candidate)
    ):
        sidecar_rel = primary_rel
    elif alt_candidate.exists() or alt_candidate.is_symlink() or os.path.islink(alt_candidate):
        sidecar_rel = alt_rel
    else:
        raise SyncError(
            f"{participant_key}: missing .sha256 sidecar for `{rel_contract}` "
            f"(checked `{primary_rel.as_posix()}` and `{alt_rel.as_posix()}`)"
        )

    sidecar_path = _resolve_confined_file(
        root,
        sidecar_rel,
        confine_subdir="contracts",
        label=f"{participant_key} sidecar",
    )
    try:
        raw_bytes = sidecar_path.read_bytes()
    except OSError as exc:
        raise SyncError(
            f"{participant_key}: cannot read sidecar `{sidecar_rel.as_posix()}`: {exc}"
        ) from None
    if b"\x00" in raw_bytes[:BINARY_SNIFF_BYTES]:
        raise SyncError(
            f"{participant_key}: binary or null-byte content in sidecar `{sidecar_rel.as_posix()}`"
        )
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SyncError(
            f"{participant_key}: invalid UTF-8 in sidecar `{sidecar_rel.as_posix()}`: {exc}"
        ) from None

    matched_digest: str | None = None
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _SHA256_LINE_RE.fullmatch(stripped)
        if match is None:
            raise SyncError(
                f"{participant_key}: invalid sha256 line format "
                f"in `{sidecar_rel.as_posix()}`:{lineno}"
            )
        digest, raw_target = match.group(1), match.group(2).strip()
        if not _is_under_contracts(raw_target):
            raise SyncError(
                f"{participant_key}: sidecar `{sidecar_rel.as_posix()}`:{lineno} "
                f"target `{raw_target}` escapes contracts/"
            )
        if raw_target == rel_contract:
            matched_digest = digest
            break

    if matched_digest is None:
        raise SyncError(
            f"{participant_key}: sidecar `{sidecar_rel.as_posix()}` "
            f"has no entry for `{rel_contract}`"
        )
    return matched_digest


def _evaluate_cross_repo_parity(
    expected_contracts: Mapping[str, str],
    participants: Mapping[str, Mapping[str, object]],
    *,
    expected_contract_digest: str | None = None,
) -> list[str]:
    failures: list[str] = []
    hybrids = [k for k, v in sorted(participants.items()) if v.get("role") == "hybrid"]
    producers = [
        k for k, v in sorted(participants.items()) if v.get("role") in {"producer", "hybrid"}
    ]
    consumers = [
        k for k, v in sorted(participants.items()) if v.get("role") in {"consumer", "hybrid"}
    ]
    if not producers:
        failures.append("cross-repo parity requires at least one producer participant")
    if not consumers:
        failures.append("cross-repo parity requires at least one consumer participant")
    if hybrids and len(participants) < 2:
        failures.append("cross-repo parity requires at least 2 participants")

    for key, rec in sorted(participants.items()):
        role = str(rec.get("role", ""))
        if role not in {"producer", "consumer", "hybrid"}:
            failures.append(f"{key}: invalid role `{role}` for cross-repo mode")
        status = str(rec.get("status", ""))
        if status in {"FAILED", "ABORTED"}:
            failures.append(f"{key}: terminal status `{status}` prevents parity")
        if rec.get("verify_passed") is not True:
            failures.append(f"{key}: verify_passed must be true")
        verdict = rec.get("review_verdict")
        if verdict != "PASS":
            failures.append(f"{key}: review_verdict must be PASS (got `{verdict}`)")
        branch = str(rec.get("branch", ""))
        if not branch or branch in _PROTECTED_BRANCHES:
            failures.append(f"{key}: branch `{branch}` must not be main or master")
        commit_sha = rec.get("commit_sha")
        if not isinstance(commit_sha, str) or not _COMMIT_SHA_RE.match(commit_sha):
            failures.append(f"{key}: commit_sha is missing or invalid")
        if rec.get("remote_pushed") is not True:
            failures.append(f"{key}: remote_pushed must be true")
        behind = rec.get("behind_base_commits")
        if isinstance(behind, bool) or not isinstance(behind, int) or behind != 0:
            failures.append(f"{key}: behind_base_commits must be 0 (got `{behind}`)")

    has_any_target_digest = any(
        rec.get("target_contract_digest") is not None for rec in participants.values()
    )
    if expected_contract_digest is not None or has_any_target_digest:
        if expected_contract_digest is None:
            failures.append(
                "expected_contract_digest is missing in ledger while participants "
                "declare target_contract_digest"
            )
        else:
            for key, rec in sorted(participants.items()):
                p_digest = rec.get("target_contract_digest")
                if not isinstance(p_digest, str) or not _JCS_DIGEST_RE.match(p_digest):
                    failures.append(f"{key}: missing or invalid target_contract_digest")
                elif p_digest != expected_contract_digest:
                    failures.append(
                        f"{key}: target_contract_digest mismatch "
                        f"(expected {expected_contract_digest[:24]}, got {p_digest[:24]})"
                    )

    all_contracts = sorted(
        set(expected_contracts)
        | {
            c
            for rec in participants.values()
            for c in cast(Mapping[str, str], rec.get("contracts", {}))
        }
    )
    for rel_contract in all_contracts:
        if not _is_under_contracts(rel_contract):
            failures.append(f"invalid contract path `{rel_contract}`: must stay under contracts/")
            continue
        expected_digest = expected_contracts.get(rel_contract)
        if expected_digest is None:
            failures.append(f"expected_contracts: missing digest for `{rel_contract}`")

        for key, rec in sorted(participants.items()):
            p_contracts = cast(Mapping[str, str], rec.get("contracts", {}))
            ledger_digest = p_contracts.get(rel_contract)
            if ledger_digest is None:
                failures.append(f"{key}: missing contract `{rel_contract}` in ledger")
            elif expected_digest is not None and ledger_digest != expected_digest:
                failures.append(
                    f"{key}: ledger digest mismatch for `{rel_contract}` "
                    f"(expected {expected_digest[:12]}, got {ledger_digest[:12]})"
                )

            repo_root = Path(str(rec["repo_path"]))
            try:
                contract_file = _resolve_confined_file(
                    repo_root,
                    Path(rel_contract),
                    confine_subdir="contracts",
                    label=f"{key} contract",
                )
                disk_digest = _lf_sha256(contract_file)
            except SyncError as exc:
                failures.append(str(exc))
                continue

            try:
                sidecar_digest = _read_sidecar_digest(repo_root, rel_contract, participant_key=key)
            except SyncError as exc:
                failures.append(str(exc))
                continue

            if disk_digest != sidecar_digest:
                failures.append(
                    f"{key}: disk LF SHA-256 mismatch vs sidecar for `{rel_contract}` "
                    f"(disk {disk_digest[:12]}, sidecar {sidecar_digest[:12]})"
                )
            if expected_digest is not None and disk_digest != expected_digest:
                failures.append(
                    f"{key}: disk LF SHA-256 mismatch vs ledger for `{rel_contract}` "
                    f"(disk {disk_digest[:12]}, expected {expected_digest[:12]})"
                )
            elif ledger_digest is not None and disk_digest != ledger_digest:
                failures.append(
                    f"{key}: disk LF SHA-256 mismatch vs participant ledger for `{rel_contract}` "
                    f"(disk {disk_digest[:12]}, ledger {ledger_digest[:12]})"
                )

    return failures


def _evaluate_same_repo_parity(
    feature: str | None,
    participants: Mapping[str, Mapping[str, object]],
    *,
    target_wave: int | None,
) -> list[str]:
    failures: list[str] = []
    if feature is None or not _FEATURE_RE.match(feature):
        failures.append("same-repo parity requires a valid `feature` slug")
        return failures
    if not participants:
        failures.append("same-repo parity requires at least one wave participant")
        return failures

    ordered_waves: list[tuple[int, str]] = []
    checked_repos: set[str] = set()
    for key, rec in sorted(participants.items()):
        if rec.get("verify_passed") is not True:
            failures.append(f"{key}: verify_passed must be true")
        branch = str(rec.get("branch", ""))
        if not branch or branch in _PROTECTED_BRANCHES:
            failures.append(f"{key}: branch `{branch}` must not be main or master")
        status = str(rec.get("status", ""))
        if status not in {"WAVE_READY", "WAVE_DONE"}:
            failures.append(f"{key}: status `{status}` must be WAVE_READY or WAVE_DONE")

        wave_val = rec.get("wave")
        if isinstance(wave_val, bool) or not isinstance(wave_val, int) or wave_val < 1:
            failures.append(f"{key}: invalid wave `{wave_val}` (expected int >= 1)")
        else:
            ordered_waves.append((wave_val, key))

        repo_path_str = str(rec["repo_path"])
        if repo_path_str not in checked_repos:
            checked_repos.add(repo_path_str)
            repo_root = Path(repo_path_str)
            for rel_spec in (
                Path("specs") / feature / "progress.md",
                Path("specs") / feature / "tasks.md",
            ):
                try:
                    _resolve_confined_file(
                        repo_root,
                        rel_spec,
                        confine_subdir=None,
                        label=f"{key} spec file",
                    )
                except SyncError as exc:
                    failures.append(str(exc))

    ordered_waves.sort(key=lambda item: (item[0], item[1]))
    for idx in range(1, len(ordered_waves)):
        prev_wave, prev_key = ordered_waves[idx - 1]
        cur_wave, cur_key = ordered_waves[idx]
        if cur_wave != prev_wave + 1:
            failures.append(
                f"wave continuity broken: {prev_key} (wave {prev_wave}) -> "
                f"{cur_key} (wave {cur_wave}), expected wave {prev_wave + 1}"
            )

    if target_wave is not None:
        if target_wave < 1:
            failures.append(f"invalid --target-wave `{target_wave}`: expected >= 1")
        elif len(ordered_waves) == 1:
            base_wave, base_key = ordered_waves[0]
            if target_wave != base_wave + 1:
                failures.append(
                    f"wave continuity broken: {base_key} (wave {base_wave}) -> "
                    f"target_wave {target_wave}, expected {base_wave + 1}"
                )
        elif len(ordered_waves) >= 2:
            last_wave, last_key = ordered_waves[-1]
            if target_wave not in (last_wave, last_wave + 1):
                failures.append(
                    f"wave continuity broken: {last_key} (wave {last_wave}) -> "
                    f"target_wave {target_wave}, expected {last_wave} or {last_wave + 1}"
                )
    elif len(ordered_waves) < 2:
        failures.append("same-repo parity requires at least 2 wave participants or --target-wave")

    return failures


def evaluate_parity(ledger: Mapping[str, object], *, target_wave: int | None = None) -> list[str]:
    """Evaluate cryptographic, gate, git, and wave parity; return list of failure messages."""
    mode = str(ledger.get("mode", ""))
    participants = cast(Mapping[str, Mapping[str, object]], ledger.get("participants", {}))
    if mode == "cross-repo":
        expected_contracts = cast(Mapping[str, str], ledger.get("expected_contracts", {}))
        expected_digest = cast(str | None, ledger.get("expected_contract_digest"))
        return _evaluate_cross_repo_parity(
            expected_contracts,
            participants,
            expected_contract_digest=expected_digest,
        )
    if mode == "same-repo":
        feature_raw = ledger.get("feature")
        feature = str(feature_raw) if isinstance(feature_raw, str) else None
        return _evaluate_same_repo_parity(feature, participants, target_wave=target_wave)
    return [f"unsupported mode `{mode}` for parity check"]


def _print_parity_failures(failures: Sequence[str]) -> None:
    print("PARITY INVALID")
    for idx, msg in enumerate(failures, start=1):
        print(f"  {idx}. {sanitize_untrusted_text(msg)}", file=sys.stderr)


def _handle_parity(args: argparse.Namespace, _deps: RuntimeDeps) -> int:
    _state_dir, _ledger_path, ledger = load_ledger(str(args.correlation_id), args.state_dir)
    failures = evaluate_parity(ledger, target_wave=cast(int | None, args.target_wave))
    if failures:
        _print_parity_failures(failures)
        return 1
    print("PARITY VALID")
    return 0


def _handle_record_pr(args: argparse.Namespace, deps: RuntimeDeps) -> int:
    participant_key = validate_participant_key(str(args.participant))
    cross_ref_synced = bool(args.cross_ref_synced)

    pr_number: int | None = None
    pr_url: str | None = None
    head_sha: str | None = None
    if not cross_ref_synced:
        if args.pr_number is None or args.pr_url is None or args.head_sha is None:
            raise SyncError(
                "--pr-number, --pr-url, and --head-sha are required "
                "unless --cross-ref-synced is set"
            )
        raw_num = cast(int, args.pr_number)
        if isinstance(raw_num, bool) or raw_num < 1:
            raise SyncError("invalid --pr-number: expected integer >= 1")
        pr_number = raw_num

        raw_url = str(args.pr_url)
        rule = contains_secret_pattern(raw_url)
        if rule is not None:
            raise SyncError(f"secret pattern rejected ({rule})")
        pr_url = validate_pr_url(raw_url)

        raw_sha = str(args.head_sha)
        if not _COMMIT_SHA_RE.match(raw_sha):
            raise SyncError("invalid --head-sha: expected 7..40 lowercase hex chars")
        head_sha = raw_sha

    state_dir, ledger_path, ledger = load_ledger(str(args.correlation_id), args.state_dir)
    mode = str(ledger["mode"])
    participants = cast(dict[str, dict[str, object]], ledger["participants"])
    existing = participants.get(participant_key)
    if existing is None:
        raise SyncError(f"participant `{participant_key}` not found in ledger")

    now_rfc = format_rfc3339_utc(deps.clock())
    record = dict(existing)
    if cross_ref_synced:
        record["cross_ref_pending"] = False
        record["updated_at"] = now_rfc
        participants[participant_key] = record
        ledger["updated_at"] = now_rfc
        validated = validate_ledger_data(ledger, expected_correlation_id=str(args.correlation_id))
        atomic_write_json(ledger_path, state_dir, validated)
        print(f"CROSS-REF SYNCED: {args.correlation_id} {participant_key}")
        return 0

    record["pr_number"] = pr_number
    record["pr_url"] = pr_url
    record["head_sha"] = head_sha
    record["status"] = "PR_OPENED"
    record["cross_ref_pending"] = False
    record["updated_at"] = now_rfc
    participants[participant_key] = record

    pending_siblings: list[tuple[str, int, str]] = []
    for other_key, other_rec in sorted(participants.items()):
        if other_key == participant_key:
            continue
        other_num = other_rec.get("pr_number")
        other_url = other_rec.get("pr_url")
        if (
            isinstance(other_num, int)
            and not isinstance(other_num, bool)
            and isinstance(other_url, str)
        ):
            updated_other = dict(other_rec)
            updated_other["cross_ref_pending"] = True
            updated_other["updated_at"] = now_rfc
            participants[other_key] = updated_other
            pending_siblings.append((other_key, other_num, other_url))

    ledger["updated_at"] = now_rfc
    ledger["global_status"] = compute_global_status(mode, participants)
    validated = validate_ledger_data(ledger, expected_correlation_id=str(args.correlation_id))
    atomic_write_json(ledger_path, state_dir, validated)

    print(f"PR RECORDED: {args.correlation_id} {participant_key}=#{pr_number}")
    if pending_siblings:
        s_cid = sanitize_untrusted_text(str(args.correlation_id))
        s_repo = sanitize_untrusted_text(str(record["repo"]))
        s_url = sanitize_untrusted_text(str(pr_url))
        for other_key, other_num, _other_url in pending_siblings:
            s_other_key = sanitize_untrusted_text(other_key)
            print(f"CROSS_REF_PENDING: {s_other_key} (#{other_num})")
        print("[UNTRUSTED-LEDGER-DATA]")
        for other_key, other_num, _other_url in pending_siblings:
            s_other_key = sanitize_untrusted_text(other_key)
            print(f"Add to PR #{other_num} ({s_other_key}):")
        print(f"- Synced PR (`{s_cid}`): {s_repo} #{pr_number} ({s_url})")
        print("[/UNTRUSTED-LEDGER-DATA]")
    return 0


def _handle_pr_links(args: argparse.Namespace, _deps: RuntimeDeps) -> int:
    participant_key = validate_participant_key(str(args.participant))
    _state_dir, _ledger_path, ledger = load_ledger(str(args.correlation_id), args.state_dir)
    participants = cast(dict[str, dict[str, object]], ledger["participants"])
    if participant_key not in participants:
        raise SyncError(f"participant `{participant_key}` not found in ledger")

    failures = evaluate_parity(ledger)
    if failures:
        _print_parity_failures(failures)
        return 1

    s_cid = sanitize_untrusted_text(str(ledger["correlation_id"]))
    s_mode = sanitize_untrusted_text(str(ledger["mode"]))
    current = participants[participant_key]
    s_cur_repo = sanitize_untrusted_text(str(current["repo"]))
    s_cur_branch = sanitize_untrusted_text(str(current["branch"]))

    lines: list[str] = [
        "[UNTRUSTED-LEDGER-DATA]",
        f"## Synced Spec Handoff (`{s_cid}`)",
        f"- Mode: `{s_mode}` | Current: `{s_cur_repo}` (`{s_cur_branch}`)",
    ]
    siblings = [(k, v) for k, v in sorted(participants.items()) if k != participant_key]
    if not siblings:
        lines.append("- Sibling PRs: none registered yet")
    for other_key, other_rec in siblings:
        s_key = sanitize_untrusted_text(other_key)
        s_repo = sanitize_untrusted_text(str(other_rec["repo"]))
        s_branch = sanitize_untrusted_text(str(other_rec["branch"]))
        other_num = other_rec.get("pr_number")
        other_url = other_rec.get("pr_url")
        if (
            isinstance(other_num, int)
            and not isinstance(other_num, bool)
            and isinstance(other_url, str)
        ):
            s_url = sanitize_untrusted_text(other_url)
            lines.append(
                f"- Sibling PR (`{s_key}` / `{s_repo}`): #{other_num} {s_url} (branch `{s_branch}`)"
            )
        else:
            lines.append(
                f"- Sibling PR (`{s_key}` / `{s_repo}`): pending on planned branch `{s_branch}`"
            )
    lines.append("[/UNTRUSTED-LEDGER-DATA]")
    print("\n".join(lines))
    return 0


def _watch_target_matched(until: str, global_status: str) -> bool:
    if until == "CONSUMER_READY":
        return global_status in {"CONSUMER_READY", "ALL_CONSUMERS_READY", "PR_OPENED", "CLOSED"}
    if until == "ALL_CONSUMERS_READY":
        return global_status in {"ALL_CONSUMERS_READY", "PR_OPENED", "CLOSED"}
    if until == "WAVE_DONE":
        return global_status in {"WAVE_DONE", "PR_OPENED", "CLOSED"}
    if until == "CLOSED":
        return global_status == "CLOSED"
    return False


def _handle_watch(args: argparse.Namespace, deps: RuntimeDeps) -> int:
    correlation_id = validate_correlation_id(str(args.correlation_id))
    until = str(args.until)
    timeout = float(args.timeout)
    poll_interval = float(args.poll_interval)
    if not math.isfinite(timeout) or timeout < MIN_WATCH_TIMEOUT or timeout > MAX_WATCH_TIMEOUT:
        raise SyncError(
            f"invalid --timeout `{args.timeout}`: expected {int(MIN_WATCH_TIMEOUT)}.."
            f"{int(MAX_WATCH_TIMEOUT)} seconds"
        )
    if not math.isfinite(poll_interval) or poll_interval < MIN_POLL_INTERVAL:
        raise SyncError(
            f"invalid --poll-interval `{args.poll_interval}`: expected >= {MIN_POLL_INTERVAL}"
        )

    deadline = deps.monotonic() + timeout
    while True:
        _state_dir, _ledger_path, ledger = load_ledger(correlation_id, args.state_dir)
        global_status = str(ledger["global_status"])
        participants = cast(Mapping[str, Mapping[str, object]], ledger["participants"])
        if global_status in {"FAILED", "ABORTED"} or any(
            str(p.get("status")) in {"FAILED", "ABORTED"} for p in participants.values()
        ):
            s_state = sanitize_untrusted_text(global_status)
            print(f"WATCH FAILED: terminal status={s_state}", file=sys.stderr)
            return 1

        if _watch_target_matched(until, global_status):
            s_state = sanitize_untrusted_text(global_status)
            print(f"WATCH MATCHED: {s_state}")
            print(format_status_text(ledger))
            return 0

        remaining = deadline - deps.monotonic()
        if remaining <= 0:
            s_state = sanitize_untrusted_text(global_status)
            print(f"WATCH TIMEOUT: last_status={s_state}", file=sys.stderr)
            return 2

        deps.sleep_fn(min(poll_interval, remaining))


def _select_source_participant(
    ledger: Mapping[str, object],
    participant_arg: str | None,
) -> tuple[str | None, Mapping[str, object] | None]:
    participants = cast(dict[str, dict[str, object]], ledger["participants"])
    if participant_arg is not None:
        key = validate_participant_key(participant_arg)
        rec = participants.get(key)
        if rec is None:
            raise SyncError(f"participant `{key}` not found in ledger")
        return key, rec

    for key in sorted(participants):
        if participants[key].get("role") == "producer":
            return key, participants[key]

    best_key: str | None = None
    best_wave: int | None = None
    for key in sorted(participants):
        wave = participants[key].get("wave")
        if (
            isinstance(wave, int)
            and not isinstance(wave, bool)
            and (best_wave is None or wave < best_wave)
        ):
            best_wave = wave
            best_key = key
    if best_key is not None:
        return best_key, participants[best_key]

    if participants:
        first_key = sorted(participants)[0]
        return first_key, participants[first_key]
    return None, None


def _resolve_handoff_path(
    ledger: Mapping[str, object],
    handoff_arg: str | None,
) -> str | None:
    if handoff_arg is not None:
        return validate_safe_relative_path(handoff_arg, label="handoff_path")
    mode = str(ledger.get("mode", ""))
    feature = ledger.get("feature")
    if mode == "same-repo" and isinstance(feature, str) and feature:
        return validate_safe_relative_path(f"specs/{feature}/progress.md", label="handoff_path")
    participants = cast(dict[str, dict[str, object]], ledger.get("participants", {}))
    for key in sorted(participants):
        raw_hp = participants[key].get("handoff_path")
        if isinstance(raw_hp, str) and raw_hp:
            return validate_safe_relative_path(raw_hp, label="handoff_path")
    return None


# === PLATFORM_TRANSPORT_BEGIN ===
DEFAULT_TRANSPORT = "openbot"
SUPPORTED_TRANSPORTS: tuple[str, ...] = ("openbot",)
_MAX_DISPATCH_TIMEOUT = 10.0


def _dispatch_openbot(
    *,
    ledger: Mapping[str, object],
    ledger_path: Path,
    target_repo: str,
    handoff_arg: str | None,
    dry_run: bool,
) -> int:
    correlation_id = str(ledger["correlation_id"])
    mode = str(ledger["mode"])
    handoff_path = _resolve_handoff_path(ledger, handoff_arg)
    payload: dict[str, object] = {
        "transport": "openbot",
        "action": "openbot.start_task",
        "dry_run": dry_run,
        "correlation_id": correlation_id,
        "mode": mode,
        "target_repo": target_repo,
        "ledger_path": str(ledger_path),
        "handoff_path": handoff_path,
    }
    _scan_object_for_secrets(payload)
    print(json.dumps(_sanitize_for_json(payload), indent=2, ensure_ascii=False))
    return 0


def dispatch_session(
    ledger: Mapping[str, object],
    *,
    ledger_path: Path,
    target_repo: str,
    transport: str,
    project_id: str | None,
    projects_file: str | None,
    endpoint: str | None,
    handoff_path: str | None,
    title: str | None,
    model: str,
    timeout: float,
    dry_run: bool,
    deps: RuntimeDeps,
) -> int:
    del project_id, projects_file, endpoint, title, model, deps
    if not math.isfinite(timeout) or timeout <= 0 or timeout > _MAX_DISPATCH_TIMEOUT:
        raise SyncError(
            f"dispatch policy violation: --timeout must be in (0, {_MAX_DISPATCH_TIMEOUT}] seconds"
        )
    if transport == "openbot":
        return _dispatch_openbot(
            ledger=ledger,
            ledger_path=ledger_path,
            target_repo=target_repo,
            handoff_arg=handoff_path,
            dry_run=dry_run,
        )
    raise SyncError(f"unsupported transport `{transport}`")


def build_resume_hint(
    ledger: Mapping[str, object],
    *,
    ledger_path: Path,
    transport: str,
    participant: str | None,
) -> str:
    if transport != "openbot":
        raise SyncError(f"unsupported transport `{transport}`")
    cid = sanitize_untrusted_text(str(ledger["correlation_id"]))
    mode = sanitize_untrusted_text(str(ledger["mode"]))
    global_status = sanitize_untrusted_text(str(ledger["global_status"]))
    s_ledger_path = sanitize_untrusted_text(str(ledger_path))
    pending = [sanitize_untrusted_text(item) for item in _compute_pending_items(ledger)]
    p_key, _p_rec = _select_source_participant(ledger, participant)
    s_pkey = sanitize_untrusted_text(p_key or "none")
    next_action = (
        "closeout"
        if global_status in {"ALL_CONSUMERS_READY", "WAVE_DONE", "PR_OPENED"}
        else "resume"
    )
    payload = {
        "transport": "openbot",
        "correlation_id": cid,
        "mode": mode,
        "global_status": global_status,
        "ledger_path": s_ledger_path,
        "participant": s_pkey,
        "pending": pending,
        "next_action": next_action,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


# === PLATFORM_TRANSPORT_END ===


def _handle_dispatch(args: argparse.Namespace, deps: RuntimeDeps) -> int:
    meta = _load_spec_meta(str(args.spec_meta)) if args.spec_meta is not None else {}
    raw_cid = (
        str(args.correlation_id)
        if args.correlation_id is not None
        else cast(str | None, meta.get("correlation_id"))
    )
    if raw_cid is None:
        raise SyncError("--correlation-id is required (pass explicitly or via --spec-meta)")
    correlation_id = validate_correlation_id(raw_cid)

    _state_dir, ledger_path, ledger = load_ledger(correlation_id, args.state_dir)
    target_repo = str(args.target_repo).strip()
    if not target_repo or _has_control_chars(target_repo):
        raise SyncError("invalid --target-repo: empty or contains control characters")
    rule = contains_secret_pattern(target_repo)
    if rule is not None:
        raise SyncError(f"secret pattern rejected ({rule})")

    handoff_arg = (
        cast(str | None, args.handoff_path)
        if args.handoff_path is not None
        else cast(str | None, meta.get("handoff_path"))
    )

    return dispatch_session(
        ledger,
        ledger_path=ledger_path,
        target_repo=target_repo,
        transport=str(args.transport),
        project_id=cast(str | None, args.project_id),
        projects_file=cast(str | None, args.projects_file),
        endpoint=cast(str | None, args.endpoint),
        handoff_path=handoff_arg,
        title=cast(str | None, args.title),
        model=str(args.model),
        timeout=float(args.timeout),
        dry_run=bool(args.dry_run),
        deps=deps,
    )


def _handle_resume_hint(args: argparse.Namespace, _deps: RuntimeDeps) -> int:
    _state_dir, ledger_path, ledger = load_ledger(str(args.correlation_id), args.state_dir)
    hint = build_resume_hint(
        ledger,
        ledger_path=ledger_path,
        transport=str(args.transport),
        participant=cast(str | None, args.participant),
    )
    print(hint)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="spec_sync.py",
        description="Deterministic Sync Ledger CLI for synced-spec-handoff.",
    )
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    init_p = subparsers.add_parser("init", help="Initialize a new out-of-git Sync Ledger")
    init_p.add_argument("--spec-meta", default=None)
    init_p.add_argument("--correlation-id", default=None)
    init_p.add_argument("--mode", choices=sorted(VALID_MODES), required=True)
    init_p.add_argument("--participant", required=True)
    init_p.add_argument("--role", choices=sorted(VALID_ROLES), default=None)
    init_p.add_argument("--repo", required=True)
    init_p.add_argument("--repo-path", required=True)
    init_p.add_argument("--branch", required=True)
    init_p.add_argument("--commit-sha", default=None)
    init_p.add_argument("--wave", type=int, default=None)
    init_p.add_argument("--feature", default=None)
    init_p.add_argument("--status", choices=sorted(VALID_STATUSES), default=None)
    init_p.add_argument("--verify-passed", choices=["true", "false"], default="false")
    init_p.add_argument(
        "--review-verdict", choices=sorted(VALID_REVIEW_VERDICTS), default="PENDING"
    )
    init_p.add_argument("--remote-pushed", choices=["true", "false"], default="false")
    init_p.add_argument("--behind-base-commits", type=int, default=0)
    init_p.add_argument("--session-id", default=None)
    init_p.add_argument("--project-id", default=None)
    init_p.add_argument("--handoff-path", default=None)
    init_p.add_argument("--contract-digest", default=None)
    init_p.add_argument("--touched-edge", action="append", default=None)
    init_p.add_argument("--contract", action="append", default=None)
    init_p.add_argument("--force", action="store_true")
    init_p.add_argument("--state-dir", default=None)

    upd_p = subparsers.add_parser("update", help="Update a participant in an existing Sync Ledger")
    upd_p.add_argument("--spec-meta", default=None)
    upd_p.add_argument("--correlation-id", default=None)
    upd_p.add_argument("--participant", required=True)
    upd_p.add_argument("--role", choices=sorted(VALID_ROLES), default=None)
    upd_p.add_argument("--repo", default=None)
    upd_p.add_argument("--repo-path", default=None)
    upd_p.add_argument("--branch", default=None)
    upd_p.add_argument("--commit-sha", default=None)
    upd_p.add_argument("--wave", type=int, default=None)
    upd_p.add_argument("--feature", default=None)
    upd_p.add_argument("--status", choices=sorted(VALID_STATUSES), required=True)
    upd_p.add_argument("--verify-passed", choices=["true", "false"], default=None)
    upd_p.add_argument("--review-verdict", choices=sorted(VALID_REVIEW_VERDICTS), default=None)
    upd_p.add_argument("--remote-pushed", choices=["true", "false"], default=None)
    upd_p.add_argument("--behind-base-commits", type=int, default=None)
    upd_p.add_argument("--session-id", default=None)
    upd_p.add_argument("--project-id", default=None)
    upd_p.add_argument("--handoff-path", default=None)
    upd_p.add_argument("--contract-digest", default=None)
    upd_p.add_argument("--touched-edge", action="append", default=None)
    upd_p.add_argument("--contract", action="append", default=None)
    upd_p.add_argument("--state-dir", default=None)

    status_p = subparsers.add_parser("status", help="Print deterministic Sync Ledger status")
    status_p.add_argument("--correlation-id", required=True)
    status_p.add_argument("--json", action="store_true")
    status_p.add_argument("--state-dir", default=None)

    parity_p = subparsers.add_parser(
        "parity", help="Validate disk SHA-256, gates, git metadata, and wave parity"
    )
    parity_p.add_argument("--correlation-id", required=True)
    parity_p.add_argument("--target-wave", type=int, default=None)
    parity_p.add_argument("--state-dir", default=None)

    rec_pr_p = subparsers.add_parser(
        "record-pr", help="Record an opened PR or mark sibling cross-reference as synced"
    )
    rec_pr_p.add_argument("--correlation-id", required=True)
    rec_pr_p.add_argument("--participant", required=True)
    rec_pr_p.add_argument("--pr-number", type=int, default=None)
    rec_pr_p.add_argument("--pr-url", default=None)
    rec_pr_p.add_argument("--head-sha", default=None)
    rec_pr_p.add_argument("--cross-ref-synced", action="store_true")
    rec_pr_p.add_argument("--state-dir", default=None)

    pr_links_p = subparsers.add_parser(
        "pr-links", help="Generate sanitized sibling PR cross-reference Markdown after parity"
    )
    pr_links_p.add_argument("--correlation-id", required=True)
    pr_links_p.add_argument("--participant", required=True)
    pr_links_p.add_argument("--state-dir", default=None)

    watch_p = subparsers.add_parser(
        "watch", help="Poll Sync Ledger on disk without network or LLM calls"
    )
    watch_p.add_argument("--correlation-id", required=True)
    watch_p.add_argument("--until", choices=list(WATCH_UNTIL_STATES), required=True)
    watch_p.add_argument("--timeout", type=float, default=DEFAULT_WATCH_TIMEOUT)
    watch_p.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    watch_p.add_argument("--state-dir", default=None)

    disp_p = subparsers.add_parser("dispatch", help="Dispatch or format a target session handoff")
    disp_p.add_argument("--spec-meta", default=None)
    disp_p.add_argument("--correlation-id", default=None)
    disp_p.add_argument("--target-repo", required=True)
    disp_p.add_argument(
        "--transport",
        choices=list(SUPPORTED_TRANSPORTS),
        default=DEFAULT_TRANSPORT,
    )
    disp_p.add_argument("--project-id", default=None)
    disp_p.add_argument("--projects-file", default=None)
    disp_p.add_argument("--endpoint", default=None)
    disp_p.add_argument("--handoff-path", default=None)
    disp_p.add_argument("--title", default=None)
    disp_p.add_argument("--model", default="pro")
    disp_p.add_argument("--timeout", type=float, default=10.0)
    disp_p.add_argument("--dry-run", action="store_true")
    disp_p.add_argument("--state-dir", default=None)

    hint_p = subparsers.add_parser(
        "resume-hint", help="Emit deterministic closeout/resume guidance from Sync Ledger"
    )
    hint_p.add_argument("--correlation-id", required=True)
    hint_p.add_argument(
        "--transport",
        choices=list(SUPPORTED_TRANSPORTS),
        default=DEFAULT_TRANSPORT,
    )
    hint_p.add_argument("--participant", default=None)
    hint_p.add_argument("--state-dir", default=None)

    return parser


def main(argv: Sequence[str] | None = None, *, deps: RuntimeDeps | None = None) -> int:
    active_deps = RuntimeDeps() if deps is None else deps
    parser = _build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2

    handlers: dict[str, Callable[[argparse.Namespace, RuntimeDeps], int]] = {
        "init": _handle_init,
        "update": _handle_update,
        "status": _handle_status,
        "parity": _handle_parity,
        "record-pr": _handle_record_pr,
        "pr-links": _handle_pr_links,
        "watch": _handle_watch,
        "dispatch": _handle_dispatch,
        "resume-hint": _handle_resume_hint,
    }
    handler = handlers.get(str(args.subcommand))
    if handler is None:
        print(f"ERROR: unknown subcommand `{args.subcommand}`", file=sys.stderr)
        return 2

    try:
        return handler(args, active_deps)
    except SyncError as exc:
        print(f"ERROR: {_sanitize_error_message(str(exc))}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: I/O failure: {_sanitize_error_message(str(exc))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
