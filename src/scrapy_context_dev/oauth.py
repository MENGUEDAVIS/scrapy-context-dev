"""OAuth 2.0 public-client PKCE (S256) login, loopback callback server with
embedded local HTML status pages, rotating refresh-token manager, and revocation.

Follows RFC 8252 (OAuth 2.0 for Native Apps), RFC 9700 (OAuth 2.0 Security BCP),
and Context.dev's official OAuth documentation. Never embeds a client_secret.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import http.server
import importlib.resources
import secrets
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .models import ContextDevError, ContextDevReauthRequiredError, validate_service_url
from .storage import (
    CredentialStore,
    StoredOAuthSession,
    async_cross_process_refresh_lock,
)

# Public OAuth 2.0 client_id for "Scrapy Context Integration" (NOT a secret; PKCE S256 only)
DEFAULT_OAUTH_CLIENT_ID = "ctxt_app_Csw4Wk7WiXTUx9G_WDUoBLNeXZGMt2lWyEPnxCxqg-w"

DEFAULT_AUTHORIZE_URL = "https://www.context.dev/oauth2/authorize"
DEFAULT_TOKEN_URL = "https://www.context.dev/oauth2/token"
DEFAULT_REVOCATION_URL = "https://www.context.dev/oauth2/revoke"
DEFAULT_OAUTH_SCOPE = "data:execute"
DEFAULT_REDIRECT_HOST = "127.0.0.1"
DEFAULT_REDIRECT_PATH = "/callback"
_REFRESH_LEEWAY_SECONDS = 60.0

CallbackState = Literal["success", "denied", "error", "expired", "invalid"]

_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    (
        "Content-Security-Policy",
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
    ),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"),
    ("Pragma", "no-cache"),
)

_STATE_PRESENTATION: dict[CallbackState, dict[str, str]] = {
    "success": {
        "title": "Connected",
        "badge": "Authentication complete",
        "heading": "You are connected to Context.dev",
        "message": (
            "Your authorization was verified and your session has been stored securely "
            "in your operating system keyring."
        ),
        "hint": "You can now close this browser tab and return to your terminal.",
        "accent": "#2563eb",
        "badge_bg": "#eff6ff",
        "badge_fg": "#1d4ed8",
    },
    "denied": {
        "title": "Authorization Cancelled",
        "badge": "Access denied",
        "heading": "Authorization was not granted",
        "message": (
            "No credentials were stored. Your Scrapy project remains untouched and can "
            "still run in anonymous mode."
        ),
        "hint": "You can close this tab and run `scrapy-context auth login` anytime to try again.",
        "accent": "#64748b",
        "badge_bg": "#f1f5f9",
        "badge_fg": "#334155",
    },
    "expired": {
        "title": "Session Expired",
        "badge": "Expired",
        "heading": "The authorization code or session expired",
        "message": (
            "The authorization code could not be exchanged because it expired or was "
            "already used."
        ),
        "hint": (
            "Close this tab and run `scrapy-context auth login` again to start a fresh sign-in."
        ),
        "accent": "#d97706",
        "badge_bg": "#fffbeb",
        "badge_fg": "#b45309",
    },
    "error": {
        "title": "Authentication Error",
        "badge": "Error",
        "heading": "Could not complete authentication",
        "message": (
            "An error occurred while exchanging your authorization code or saving your "
            "credentials securely."
        ),
        "hint": "Close this tab and check the terminal output for diagnostic details.",
        "accent": "#dc2626",
        "badge_bg": "#fef2f2",
        "badge_fg": "#b91c1c",
    },
    "invalid": {
        "title": "Invalid Callback",
        "badge": "Rejected",
        "heading": "Invalid or duplicate callback request",
        "message": (
            "This callback request failed state validation, used an unexpected path, or "
            "was already processed."
        ),
        "hint": "Close this tab and initiate sign-in directly from `scrapy-context auth login`.",
        "accent": "#dc2626",
        "badge_bg": "#fef2f2",
        "badge_fg": "#b91c1c",
    },
}


def render_callback_html(state: CallbackState, *, detail: str | None = None) -> str:
    """Render an embedded local HTML callback page with strict HTML escaping."""
    template = (
        importlib.resources.files("scrapy_context_dev.templates")
        .joinpath("callback.html")
        .read_text(encoding="utf-8")
    )
    spec = _STATE_PRESENTATION[state]
    message = spec["message"]
    if detail:
        message = f"{message} ({detail})"
    replacements = {
        "{{TITLE}}": html.escape(spec["title"], quote=True),
        "{{BADGE}}": html.escape(spec["badge"], quote=True),
        "{{HEADING}}": html.escape(spec["heading"], quote=True),
        "{{MESSAGE}}": html.escape(message, quote=True),
        "{{ACTION_HINT}}": html.escape(spec["hint"], quote=True),
        "{{ACCENT_COLOR}}": spec["accent"],
        "{{BADGE_BG}}": spec["badge_bg"],
        "{{BADGE_FG}}": spec["badge_fg"],
    }
    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)
    return rendered


@dataclass(frozen=True)
class OAuthConfig:
    """Public OAuth 2.0 client configuration (no client_secret)."""

    client_id: str = DEFAULT_OAUTH_CLIENT_ID
    authorize_url: str = DEFAULT_AUTHORIZE_URL
    token_url: str = DEFAULT_TOKEN_URL
    revocation_url: str = DEFAULT_REVOCATION_URL
    scope: str = DEFAULT_OAUTH_SCOPE
    redirect_host: str = DEFAULT_REDIRECT_HOST
    redirect_path: str = DEFAULT_REDIRECT_PATH


@dataclass(frozen=True)
class PKCEPair:
    """PKCE S256 verifier, challenge, and anti-CSRF state."""

    code_verifier: str
    code_challenge: str
    state: str


def generate_pkce_pair() -> PKCEPair:
    """Generate cryptographically secure PKCE S256 verifier/challenge and state."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(24)
    return PKCEPair(code_verifier=verifier, code_challenge=challenge, state=state)


def build_authorization_url(config: OAuthConfig, redirect_uri: str, pkce: PKCEPair) -> str:
    params = urlencode(
        {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": redirect_uri,
            "scope": config.scope,
            "state": pkce.state,
            "code_challenge": pkce.code_challenge,
            "code_challenge_method": "S256",
        }
    )
    return f"{config.authorize_url}?{params}"


def run_loopback_login(
    config: OAuthConfig,
    store: CredentialStore,
    *,
    timeout_seconds: float = 300.0,
    open_browser: bool = True,
    on_authorize_url: Any | None = None,
    http_client: httpx.Client | None = None,
) -> StoredOAuthSession:
    """Execute RFC 8252 loopback OAuth 2.0 + PKCE S256 flow and store tokens securely.

    - Binds strictly to ``127.0.0.1`` (or ``::1``) on a dynamically assigned free port.
    - Exchanges the authorization code and persists tokens BEFORE rendering the success HTML.
    - Returns security-hardened, non-cached local HTML pages with zero secrets.
    """
    if config.redirect_host not in ("127.0.0.1", "::1"):
        raise ValueError("Loopback redirect_host must be '127.0.0.1' or '::1' (RFC 8252).")
    validate_service_url(config.authorize_url, label="OAuth authorize_url")
    validate_service_url(config.token_url, label="OAuth token_url")
    validate_service_url(config.revocation_url, label="OAuth revocation_url")

    pkce = generate_pkce_pair()
    done_event = threading.Event()
    outcome: dict[str, Any] = {"session": None, "error": None}
    handled_once = threading.Lock()
    already_handled = False

    def _exchange_and_store(code: str, redirect_uri: str) -> StoredOAuthSession:
        owns_client = http_client is None
        client = http_client or httpx.Client(timeout=30.0, follow_redirects=False)
        try:
            resp = client.post(
                config.token_url,
                data={
                    "grant_type": "authorization_code",
                    "client_id": config.client_id,
                    "code": code,
                    "code_verifier": pkce.code_verifier,
                    "redirect_uri": redirect_uri,
                },
            )
        finally:
            if owns_client:
                client.close()

        if resp.status_code >= 400:
            err_code = _extract_oauth_error(resp)
            raise ContextDevError(f"OAuth token exchange failed ({resp.status_code}: {err_code}).")

        session = _parse_token_response(
            resp.json(), client_id=config.client_id, fallback_scope=config.scope
        )
        store.set_oauth_session(session)
        return session

    redirect_uri_holder: dict[str, str] = {"uri": "", "expected_host": ""}

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        timeout = 5.0

        def do_GET(self) -> None:  # noqa: N802
            nonlocal already_handled
            # Prevent DNS rebinding from external browser tabs targeting loopback
            host_hdr = (self.headers.get("Host") or "").strip().lower()
            expected_host = redirect_uri_holder["expected_host"].lower()
            if expected_host and host_hdr != expected_host:
                self._reply_html(403, "invalid")
                return

            parsed = urlsplit(self.path)
            qs = parse_qs(parsed.query)
            state_vals = qs.get("state")
            received_state = state_vals[0] if state_vals else None
            if parsed.path != config.redirect_path or received_state is None:
                self._reply_html(400, "invalid")
                return
            if not secrets.compare_digest(received_state, pkce.state):
                self._reply_html(400, "invalid")
                return

            with handled_once:
                if already_handled:
                    self._reply_html(409, "invalid")
                    return
                already_handled = True

            code_vals = qs.get("code")
            err_vals = qs.get("error")
            code = code_vals[0] if code_vals else None
            err = err_vals[0] if err_vals else None

            if not code:
                err_name = err or "access_denied"
                outcome["error"] = ContextDevError(f"OAuth authorization failed: {err_name}")
                state_name: CallbackState = "denied" if err_name == "access_denied" else "error"
                self._reply_html(200, state_name)
                done_event.set()
                return

            # Exchange code & persist securely BEFORE rendering success page
            try:
                session = _exchange_and_store(code, redirect_uri_holder["uri"])
            except Exception as exc:
                outcome["error"] = exc
                err_str = str(exc)
                cb_state: CallbackState = "expired" if "invalid_grant" in err_str else "error"
                self._reply_html(200, cb_state)
                done_event.set()
                return

            outcome["session"] = session
            self._reply_html(200, "success")
            done_event.set()

        def _reply_html(self, status: int, cb_state: CallbackState) -> None:
            payload = render_callback_html(cb_state).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "close")
            for hdr_name, hdr_val in _SECURITY_HEADERS:
                self.send_header(hdr_name, hdr_val)
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = http.server.ThreadingHTTPServer((config.redirect_host, 0), _CallbackHandler)
    port = server.server_address[1]
    host_display = (
        f"[{config.redirect_host}]" if ":" in config.redirect_host else config.redirect_host
    )
    redirect_uri = f"http://{host_display}:{port}{config.redirect_path}"
    redirect_uri_holder["uri"] = redirect_uri
    redirect_uri_holder["expected_host"] = f"{host_display}:{port}"
    auth_url = build_authorization_url(config, redirect_uri, pkce)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if on_authorize_url is not None:
            on_authorize_url(auth_url)
        if open_browser:
            webbrowser.open(auth_url)

        if not done_event.wait(timeout=timeout_seconds):
            raise ContextDevError("OAuth sign-in timed out waiting for browser callback.")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    if outcome["error"] is not None:
        raise outcome["error"]
    session = outcome["session"]
    if not isinstance(session, StoredOAuthSession):
        raise ContextDevError("OAuth login did not produce a valid session.")
    return session


def _extract_oauth_error(response: httpx.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, str):
                return err
    except Exception:
        pass
    return "token_error"


def _parse_token_response(
    data: Any, *, client_id: str, fallback_scope: str
) -> StoredOAuthSession:
    if not isinstance(data, dict):
        raise ContextDevError("Unexpected non-object OAuth token response.")
    at = data.get("access_token")
    rt = data.get("refresh_token")
    exp_in = data.get("expires_in", 3600)
    if not isinstance(at, str) or not isinstance(rt, str):
        raise ContextDevError("OAuth token response missing access_token or refresh_token.")
    expires_at = time.time() + float(exp_in if isinstance(exp_in, (int, float)) else 3600)
    raw_scope = data.get("scope")
    scope: str = raw_scope if isinstance(raw_scope, str) else fallback_scope
    raw_org = data.get("organization_id")
    org_id: str | None = raw_org if isinstance(raw_org, str) else None
    return StoredOAuthSession(
        access_token=at,
        refresh_token=rt,
        expires_at=expires_at,
        scope=scope,
        client_id=client_id,
        organization_id=org_id,
    )


class OAuthTokenManager:
    """Concurrency-safe, cross-process-locked OAuth token manager.

    Note on distributed atomicity: if the process crashes *after* the remote server
    rotates the refresh token and *before* the local OS keyring write finishes, the
    local session can become stale; running ``scrapy-context auth login`` recovers
    cleanly.
    """

    def __init__(
        self,
        store: CredentialStore,
        *,
        token_url: str = DEFAULT_TOKEN_URL,
        revocation_url: str = DEFAULT_REVOCATION_URL,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._store = store
        self._token_url = token_url
        self._revocation_url = revocation_url
        self._http_client = http_client
        self._async_lock = asyncio.Lock()

    async def get_access_token(self, *, force_refresh: bool = False) -> str:
        """Return a fresh access token, rotating the refresh token under lock when needed."""
        session = self._store.get_oauth_session()
        if session is None:
            raise ContextDevReauthRequiredError(
                "No OAuth session found. Run `scrapy-context auth login` to connect your account."
            )

        if not force_refresh and (session.expires_at - time.time()) > _REFRESH_LEEWAY_SECONDS:
            return session.access_token

        async with self._async_lock:
            return await self._refresh_under_lock(previous=session, force_refresh=force_refresh)

    async def _refresh_under_lock(
        self, *, previous: StoredOAuthSession, force_refresh: bool
    ) -> str:
        async with async_cross_process_refresh_lock():
            latest = self._store.get_oauth_session()
            if latest is None:
                raise ContextDevReauthRequiredError(
                    "OAuth session was removed. Run `scrapy-context auth login`."
                )
            if latest.refresh_token != previous.refresh_token and (
                latest.expires_at - time.time() > _REFRESH_LEEWAY_SECONDS
            ):
                return latest.access_token
            if not force_refresh and (latest.expires_at - time.time()) > _REFRESH_LEEWAY_SECONDS:
                return latest.access_token

            owns_client = self._http_client is None
            client = self._http_client or httpx.AsyncClient(
                timeout=30.0, follow_redirects=False
            )
            try:
                resp = await client.post(
                    self._token_url,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": latest.client_id,
                        "refresh_token": latest.refresh_token,
                    },
                )
            finally:
                if owns_client:
                    await client.aclose()

            if resp.status_code < 400:
                updated = _parse_token_response(
                    resp.json(), client_id=latest.client_id, fallback_scope=latest.scope
                )
                self._store.set_oauth_session(updated)
                return updated.access_token

            err_code = _extract_oauth_error(resp)
            if err_code == "invalid_grant":
                reloaded = self._store.get_oauth_session()
                if reloaded is not None and reloaded.refresh_token != latest.refresh_token:
                    return reloaded.access_token
                raise ContextDevReauthRequiredError(
                    "OAuth refresh token expired or was revoked. "
                    "Run `scrapy-context auth login` to reconnect."
                )
            raise ContextDevError(
                f"OAuth token refresh failed ({resp.status_code}: {err_code})."
            )

    async def revoke_and_logout(self, *, force_local: bool = False) -> bool:
        """Revoke the current refresh token remotely, then delete local tokens."""
        session = self._store.get_oauth_session()
        if session is None:
            return False

        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=30.0, follow_redirects=False)
        try:
            resp = await client.post(
                self._revocation_url,
                data={"token": session.refresh_token},
            )
            if resp.status_code >= 400 and not force_local:
                raise ContextDevError(
                    f"Remote token revocation failed (HTTP {resp.status_code}). "
                    "Retry or pass --force-local to clear local credentials anyway."
                )
        except httpx.HTTPError:
            if not force_local:
                raise
        finally:
            if owns_client:
                await client.aclose()

        self._store.delete_oauth_session()
        return True
