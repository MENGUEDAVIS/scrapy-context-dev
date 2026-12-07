"""Typed metadata, URL/security validation, rate-limit structures, and exceptions."""

from __future__ import annotations

import ipaddress
import json
import math
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal
from urllib.parse import urlsplit

AuthMode = Literal["anonymous", "api_key", "oauth", "auto"]
EffectiveAuthMode = Literal["anonymous", "api_key", "oauth"]

KEYLESS_ERROR_CODES: frozenset[str] = frozenset(
    {
        "KEYLESS_OPTION_REQUIRES_KEY",
        "KEYLESS_LIMIT_REACHED",
        "KEYLESS_UNAVAILABLE",
    }
)

_MAX_UNIX_TIMESTAMP: int = 253_402_300_799
_BLOCKED_HOSTNAMES: frozenset[str] = frozenset({"localhost", "localhost.localdomain"})


def _parse_non_negative_int(value: str | None) -> int | None:
    if value is None:
        return None
    s = value.strip()
    if not s:
        return None
    try:
        n = int(s)
    except ValueError:
        return None
    return n if n >= 0 else None


def parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    s = value.strip()
    if not s:
        return None
    try:
        sec = float(s)
        return max(0.0, sec) if math.isfinite(sec) else None
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return max(0.0, (dt - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class RateLimitInfo:
    """Rate-limit and billing headers returned by Context.dev."""

    limit: int | None = None
    remaining: int | None = None
    reset_at: datetime | None = None
    retry_after_seconds: float | None = None
    mode: str | None = None
    credits_used: int | None = None
    request_id: str | None = None

    @classmethod
    def from_headers(cls, headers: Mapping[str, str]) -> RateLimitInfo:
        lower = {k.lower(): v for k, v in headers.items()}
        reset_ts = _parse_non_negative_int(lower.get("x-ratelimit-reset"))
        reset_at: datetime | None = None
        if reset_ts is not None and reset_ts <= _MAX_UNIX_TIMESTAMP:
            try:
                reset_at = datetime.fromtimestamp(reset_ts, tz=UTC)
            except (OverflowError, OSError, ValueError):
                reset_at = None
        mode_raw = lower.get("x-ratelimit-mode")
        req_id_raw = lower.get("x-request-id")
        return cls(
            limit=_parse_non_negative_int(lower.get("x-ratelimit-limit")),
            remaining=_parse_non_negative_int(lower.get("x-ratelimit-remaining")),
            reset_at=reset_at,
            retry_after_seconds=parse_retry_after(lower.get("retry-after")),
            mode=mode_raw.strip() if mode_raw and mode_raw.strip() else None,
            credits_used=_parse_non_negative_int(lower.get("x-credits-used")),
            request_id=req_id_raw.strip() if req_id_raw and req_id_raw.strip() else None,
        )


@dataclass(frozen=True)
class FormatOutcome:
    """Per-format execution outcome returned by ``/v1/web/scrape``.

    Allows callers to distinguish a successful empty extraction
    (``success=True`` with empty data) from an extraction failure
    (``success=False`` with ``error_code``) or a truncated result
    (``is_truncated=True``).
    """

    name: str
    requested: bool
    success: bool | None
    is_truncated: bool = False
    error_code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class ContextDevMetadata:
    """Honest, structured Context.dev metadata attached to ``response.meta``.

    Because Context.dev ``/v1/web/scrape`` returns rendered HTML without exposing
    the raw target HTTP status code or response headers, ``HtmlResponse.status``
    is a synthetic ``200`` when HTML extraction succeeds (``status_is_synthetic=True``).
    """

    request_id: str | None
    final_url: str
    auth_mode_used: EffectiveAuthMode
    cache_status: str | None
    cache_age_ms: int | None
    rate_limit: RateLimitInfo
    provider_status_code: int = 200
    target_status_code: int | None = None
    status_is_synthetic: bool = True
    retries_taken: int = 0
    credits_consumed: int | None = None
    credits_remaining: int | None = None
    markdown: str | None = None
    page_metadata: Mapping[str, Any] | None = None
    extra_formats: Mapping[str, Any] | None = None
    screenshot_data_url: str | None = None
    bytes_content_type: str | None = None
    bytes_base64: str | None = None
    extracted_json: Mapping[str, Any] | None = None
    json_outcome: FormatOutcome | None = None
    images: tuple[Mapping[str, Any], ...] | None = None
    highlights: tuple[str, ...] | None = None
    parsed: Any = None
    product: Mapping[str, Any] | None = None
    is_partial: bool = False
    format_outcomes: Mapping[str, FormatOutcome] | None = None
    estimated_credits: int | None = None
    html_fidelity: Literal["rendered_by_context_dev"] = "rendered_by_context_dev"


class ContextDevError(Exception):
    """Base exception for scrapy-context-dev."""


class ContextDevConfigurationError(ContextDevError):
    """Raised when Scrapy / asyncio / handler settings are incompatible."""


class ContextDevUnsupportedRequestError(ContextDevError):
    """Raised when a Scrapy Request cannot be faithfully executed via Context.dev."""


class ContextDevResponseTooLargeError(ContextDevError):
    """Raised when a Context.dev HTML payload exceeds ``DOWNLOAD_MAXSIZE``."""


class CredentialStorageUnavailableError(ContextDevError):
    """Raised when no secure OS keyring backend is available for storing credentials."""


class ContextDevReauthRequiredError(ContextDevError):
    """Raised when an OAuth session is expired, revoked, or missing and requires re-login."""


class ContextDevArtifactError(ContextDevError):
    """Raised when a binary artifact fails MIME, magic-byte, size, or filesystem security checks."""


class ContextDevBudgetExceededError(ContextDevError):
    """Raised when an authenticated request would exceed a configured client-side credit limit."""

    def __init__(
        self,
        message: str,
        *,
        estimated_credits: int = 0,
        actual_credits_used: int = 0,
    ) -> None:
        super().__init__(message)
        self.estimated_credits = estimated_credits
        self.actual_credits_used = actual_credits_used


class ContextDevAPIError(ContextDevError):
    """Raised when the Context.dev API returns a 4xx/5xx HTTP status."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        error_code: str | None = None,
        request_id: str | None = None,
        signup_url: str | None = None,
        error_data: Mapping[str, Any] | None = None,
        rate_limit: RateLimitInfo | None = None,
        retries_taken: int = 0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.request_id = request_id
        self.signup_url = signup_url
        self.error_data = error_data
        self.rate_limit = rate_limit or RateLimitInfo()
        self.retries_taken = retries_taken

    @property
    def is_keyless_refusal(self) -> bool:
        return (self.error_code in KEYLESS_ERROR_CODES) or (
            self.signup_url is not None and "keyless" in self.signup_url
        )

    @property
    def is_usage_exceeded(self) -> bool:
        return self.status_code == 402 or self.error_code == "USAGE_EXCEEDED"


class ContextDevTargetError(ContextDevError):
    """Raised when Context.dev returns HTTP 200 but the target page failed to render."""

    def __init__(
        self,
        message: str,
        *,
        url: str,
        error_code: str | None = None,
        request_id: str | None = None,
        retries_taken: int = 0,
    ) -> None:
        super().__init__(message)
        self.url = url
        self.error_code = error_code
        self.request_id = request_id
        self.retries_taken = retries_taken


def validate_target_url(url: str, *, block_private_urls: bool = True) -> None:
    """Validate a target URL locally before sending it to Context.dev.

    This is a client-side hygiene & SSRF guard; it does not replace or claim to
    control DNS resolution or redirects performed remotely by Context.dev.
    """
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ContextDevUnsupportedRequestError(
            f"Unsupported URL scheme {parsed.scheme!r}; only 'http' and 'https' are supported."
        )
    if not parsed.hostname:
        raise ContextDevUnsupportedRequestError("Target URL must include a valid hostname.")
    if parsed.username is not None or parsed.password is not None:
        raise ContextDevUnsupportedRequestError(
            "URLs containing embedded credentials (user:pass@host) are rejected for security."
        )

    if not block_private_urls:
        return

    host = parsed.hostname.lower().rstrip(".")
    if host in _BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.endswith(".local"):
        raise ContextDevUnsupportedRequestError(
            f"Refusing to send local/private hostname {host!r} to Context.dev."
        )

    ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        # Catch non-canonical IPv4 forms (decimal 2130706433, hex 0x7f000001, octal 0177.0.0.1,
        # shorthand 127.1) via local-only inet_aton parsing (no DNS lookup).
        try:
            packed = socket.inet_aton(host)
            ip = ipaddress.IPv4Address(packed)
        except OSError:
            return

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise ContextDevUnsupportedRequestError(
            f"Refusing to send non-public IP address {host!r} to Context.dev."
        )


def validate_service_url(url: str, *, label: str = "service URL") -> str:
    """Require HTTPS for Context.dev API/OAuth endpoints (HTTP allowed only for loopback tests)."""
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    if parsed.username is not None or parsed.password is not None:
        raise ContextDevConfigurationError(
            f"{label} must not contain embedded credentials."
        )
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme == "https" and host:
        return cleaned
    if parsed.scheme == "http" and host in ("127.0.0.1", "::1", "localhost"):
        return cleaned
    raise ContextDevConfigurationError(
        f"Insecure or invalid {label} {url!r}: HTTPS is required to protect API keys "
        "and OAuth tokens in transit."
    )


MAX_JSON_SCHEMA_BYTES = 50 * 1024  # 50 KB per Context.dev OpenAPI jsonParams.schema


def validate_json_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a JSON Schema before sending it in ``jsonParams.schema``.

    Enforces Context.dev's published constraints (must be a JSON-serializable top-level
    object schema with ``type == "object"``, <= 50 KB) before spending any credits.
    """
    if not isinstance(schema, Mapping):
        raise ContextDevConfigurationError("JSON extraction schema must be a JSON object mapping.")
    schema_dict = dict(schema)
    schema_type = schema_dict.get("type")
    if schema_type != "object":
        raise ContextDevConfigurationError(
            "Context.dev jsonParams.schema must describe a top-level object "
            f"('type': 'object'); got {schema_type!r}."
        )
    try:
        serialized = json.dumps(schema_dict, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContextDevConfigurationError(
            f"JSON extraction schema is not JSON-serializable: {exc}"
        ) from exc
    if len(serialized) > MAX_JSON_SCHEMA_BYTES:
        raise ContextDevConfigurationError(
            f"JSON extraction schema ({len(serialized)} bytes) exceeds "
            f"Context.dev's 50 KB limit ({MAX_JSON_SCHEMA_BYTES} bytes)."
        )
    return schema_dict
