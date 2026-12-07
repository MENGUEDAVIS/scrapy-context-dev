"""Async HTTP client for Context.dev /v1/web/scrape supporting four auth modes:
``anonymous``, ``api_key``, ``oauth``, and ``auto``.
"""

from __future__ import annotations

import asyncio
import os
import random
from collections.abc import Mapping
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import Any

import httpx

from .models import (
    AuthMode,
    ContextDevAPIError,
    ContextDevError,
    ContextDevMetadata,
    ContextDevResponseTooLargeError,
    ContextDevTargetError,
    EffectiveAuthMode,
    RateLimitInfo,
    parse_retry_after,
    validate_target_url,
)
from .oauth import DEFAULT_REVOCATION_URL, DEFAULT_TOKEN_URL, OAuthTokenManager
from .storage import CredentialStore, try_get_default_store

DEFAULT_BASE_URL = "https://api.context.dev/v1"
DEFAULT_TIMEOUT = 120.0
DEFAULT_MAX_RETRIES = 2
_MAX_AUTO_RETRY_AFTER = 60.0


def _should_retry(response: httpx.Response) -> bool:
    header = response.headers.get("x-should-retry")
    if header == "true":
        return True
    if header == "false":
        return False

    status = response.status_code
    if status in (408, 409) or status >= 500:
        return True
    if status != 429:
        return False

    retry_after = parse_retry_after(response.headers.get("retry-after"))
    if retry_after is not None and retry_after > _MAX_AUTO_RETRY_AFTER:
        return False

    try:
        payload = response.json()
    except Exception:
        payload = None

    if isinstance(payload, Mapping):
        if payload.get("error_code") == "KEYLESS_LIMIT_REACHED":
            return False
        err_data = payload.get("error_data")
        if isinstance(err_data, Mapping) and err_data.get("should_retry") is False:
            is_short_concurrency = (
                err_data.get("retry_condition") == "available_concurrency"
                and retry_after is not None
                and 0 < retry_after <= _MAX_AUTO_RETRY_AFTER
            )
            if not is_short_concurrency:
                return False
    return True


def _retry_delay(attempt: int, response: httpx.Response | None = None) -> float:
    if response is not None:
        retry_after = parse_retry_after(response.headers.get("retry-after"))
        if retry_after is not None and 0 < retry_after <= _MAX_AUTO_RETRY_AFTER:
            return retry_after
    base: float = min(0.5 * (2.0**attempt), 8.0)
    return base * (1.0 - 0.25 * random.random())


class AsyncContextDevScraper:
    """Async Context.dev ``/web/scrape`` client with strict credential isolation."""

    def __init__(
        self,
        *,
        auth_mode: AuthMode = "anonymous",
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        block_private_urls: bool = True,
        credential_store: CredentialStore | None = None,
        oauth_token_url: str = DEFAULT_TOKEN_URL,
        oauth_revocation_url: str = DEFAULT_REVOCATION_URL,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if auth_mode not in ("anonymous", "api_key", "oauth", "auto"):
            raise ValueError(f"Unsupported auth_mode: {auth_mode!r}")

        self._owns_client: bool = http_client is None
        self._client: httpx.AsyncClient = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=15.0),
            follow_redirects=True,
        )

        resolved_key: str | None = None
        token_manager: OAuthTokenManager | None = None
        effective_mode: EffectiveAuthMode

        if auth_mode == "anonymous":
            if api_key is not None and api_key != "":
                raise ValueError(
                    "api_key cannot be set when auth_mode='anonymous'. "
                    "Use auth_mode='api_key', 'oauth', or 'auto'."
                )
            effective_mode = "anonymous"
        elif auth_mode == "api_key":
            candidate = api_key if api_key is not None else os.environ.get("CONTEXT_DEV_API_KEY")
            if not candidate or not candidate.strip():
                store = credential_store or try_get_default_store()
                candidate = store.get_api_key() if store is not None else None
            if not candidate or not candidate.strip():
                raise ContextDevError(
                    "auth_mode='api_key' requires api_key, CONTEXT_DEV_API_KEY, "
                    "or a stored key via `scrapy-context auth set-key`."
                )
            resolved_key = candidate.strip()
            effective_mode = "api_key"
        elif auth_mode == "oauth":
            store = credential_store or try_get_default_store()
            if store is None:
                raise ContextDevError(
                    "auth_mode='oauth' requires a secure keyring backend. "
                    "Install `pip install 'scrapy-context-dev[auth]'` and run "
                    "`scrapy-context auth login`."
                )
            token_manager = OAuthTokenManager(
                store,
                token_url=oauth_token_url,
                revocation_url=oauth_revocation_url,
                http_client=self._client,
            )
            effective_mode = "oauth"
        else:  # auto: explicit api_key -> env -> stored api_key -> stored oauth -> anonymous
            candidate = api_key if api_key is not None else os.environ.get("CONTEXT_DEV_API_KEY")
            if candidate and candidate.strip():
                resolved_key = candidate.strip()
                effective_mode = "api_key"
            else:
                store = credential_store or try_get_default_store()
                stored_key = store.get_api_key() if store is not None else None
                if stored_key:
                    resolved_key = stored_key
                    effective_mode = "api_key"
                elif store is not None and store.get_oauth_session() is not None:
                    token_manager = OAuthTokenManager(
                        store,
                        token_url=oauth_token_url,
                        revocation_url=oauth_revocation_url,
                        http_client=self._client,
                    )
                    effective_mode = "oauth"
                else:
                    effective_mode = "anonymous"

        self.auth_mode: AuthMode = auth_mode
        self.effective_auth_mode: EffectiveAuthMode = effective_mode
        self._api_key: str | None = resolved_key
        self._token_manager: OAuthTokenManager | None = token_manager
        self.base_url: str = base_url.rstrip("/")
        self.max_retries: int = max(0, max_retries)
        self.block_private_urls: bool = block_private_urls

    async def _build_headers(self, *, force_oauth_refresh: bool = False) -> dict[str, str]:
        try:
            pkg_ver = _pkg_version("scrapy-context-dev")
        except PackageNotFoundError:
            pkg_ver = "0.0.0"
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": f"scrapy-context-dev/{pkg_ver}",
        }
        if self.effective_auth_mode == "api_key" and self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key}"
        elif self.effective_auth_mode == "oauth" and self._token_manager is not None:
            token = await self._token_manager.get_access_token(force_refresh=force_oauth_refresh)
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def scrape(
        self,
        url: str,
        *,
        include_markdown: bool = False,
        main_content_only: bool | None = None,
        extra_params: Mapping[str, Any] | None = None,
        request_timeout: float | None = None,
        max_response_bytes: int | None = None,
    ) -> tuple[str, ContextDevMetadata]:
        """Scrape ``url`` via Context.dev and return ``(rendered_html, metadata)``."""
        validate_target_url(url, block_private_urls=self.block_private_urls)

        formats: dict[str, Any] = {"html": True}
        if include_markdown:
            formats["markdown"] = True

        payload: dict[str, Any] = {"url": url, "formats": formats}
        if main_content_only is not None:
            payload["sharedParams"] = {"mainContentOnly": main_content_only}
        if extra_params:
            for key, value in extra_params.items():
                if key == "formats" and isinstance(value, Mapping):
                    payload["formats"] = {**formats, **value}
                elif key == "sharedParams" and isinstance(value, Mapping):
                    existing = payload.get("sharedParams")
                    merged = {**(existing if isinstance(existing, Mapping) else {}), **value}
                    payload["sharedParams"] = merged
                else:
                    payload[key] = value

        endpoint = f"{self.base_url}/web/scrape"
        headers = await self._build_headers()
        oauth_refreshed_on_401 = False

        attempt = 0
        while True:
            post_kwargs: dict[str, Any] = {"json": payload, "headers": headers}
            if request_timeout is not None:
                connect_t = min(15.0, request_timeout)
                post_kwargs["timeout"] = httpx.Timeout(request_timeout, connect=connect_t)
            try:
                response = await self._client.post(endpoint, **post_kwargs)
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt < self.max_retries:
                    await asyncio.sleep(_retry_delay(attempt))
                    attempt += 1
                    continue
                raise

            if response.status_code < 400:
                break

            # On 401 in OAuth mode: force a single refresh & retry once (never fall back to anon)
            if (
                response.status_code == 401
                and self.effective_auth_mode == "oauth"
                and not oauth_refreshed_on_401
            ):
                oauth_refreshed_on_401 = True
                headers = await self._build_headers(force_oauth_refresh=True)
                continue

            if attempt < self.max_retries and _should_retry(response):
                await asyncio.sleep(_retry_delay(attempt, response))
                attempt += 1
                continue
            self._raise_api_error(response, retries_taken=attempt)

        rate_limit = RateLimitInfo.from_headers(response.headers)
        data = response.json()
        if not isinstance(data, Mapping):
            raise ContextDevError("Unexpected non-object JSON response from Context.dev.")

        html_obj = data.get("html")
        if not isinstance(html_obj, Mapping) or html_obj.get("success") is not True:
            err_code = html_obj.get("error_code") if isinstance(html_obj, Mapping) else None
            raw_err_msg = html_obj.get("message") if isinstance(html_obj, Mapping) else None
            err_msg: str = (
                raw_err_msg
                if isinstance(raw_err_msg, str)
                else "Context.dev failed to render HTML for target URL."
            )
            raise ContextDevTargetError(
                err_msg,
                url=str(data.get("url") or url),
                error_code=str(err_code) if err_code is not None else None,
                request_id=str(data.get("request_id") or rate_limit.request_id or "") or None,
                retries_taken=attempt,
            )

        html_text = html_obj.get("data")
        if not isinstance(html_text, str):
            raise ContextDevTargetError(
                "Context.dev returned empty HTML data.",
                url=str(data.get("url") or url),
                request_id=str(data.get("request_id") or rate_limit.request_id or "") or None,
                retries_taken=attempt,
            )

        if max_response_bytes is not None and max_response_bytes > 0:
            encoded_len = len(html_text.encode("utf-8"))
            if encoded_len > max_response_bytes:
                raise ContextDevResponseTooLargeError(
                    f"Rendered HTML size ({encoded_len} bytes) exceeds "
                    f"DOWNLOAD_MAXSIZE ({max_response_bytes} bytes)."
                )

        cache_meta = data.get("cache_metadata")
        key_meta = data.get("key_metadata")
        md_obj = data.get("markdown")
        page_meta = data.get("metadata")
        known_top_keys = {
            "url",
            "request_id",
            "html",
            "markdown",
            "metadata",
            "cache_metadata",
            "key_metadata",
            "success",
        }
        extra_formats = {
            k: v for k, v in data.items() if k not in known_top_keys and v is not None
        }

        metadata = ContextDevMetadata(
            request_id=str(data.get("request_id") or rate_limit.request_id or "") or None,
            final_url=str(data.get("url") or url),
            auth_mode_used=self.effective_auth_mode,
            cache_status=(
                str(cache_meta.get("status"))
                if isinstance(cache_meta, Mapping) and cache_meta.get("status") is not None
                else None
            ),
            cache_age_ms=(
                int(cache_meta["age_ms"])
                if isinstance(cache_meta, Mapping) and isinstance(cache_meta.get("age_ms"), int)
                else None
            ),
            rate_limit=rate_limit,
            provider_status_code=response.status_code,
            target_status_code=None,
            status_is_synthetic=True,
            retries_taken=attempt,
            credits_consumed=(
                int(key_meta["credits_consumed"])
                if isinstance(key_meta, Mapping)
                and isinstance(key_meta.get("credits_consumed"), int)
                else None
            ),
            credits_remaining=(
                int(key_meta["credits_remaining"])
                if isinstance(key_meta, Mapping)
                and isinstance(key_meta.get("credits_remaining"), int)
                else None
            ),
            markdown=(
                md_obj.get("data")
                if isinstance(md_obj, Mapping) and isinstance(md_obj.get("data"), str)
                else None
            ),
            page_metadata=page_meta if isinstance(page_meta, Mapping) else None,
            extra_formats=extra_formats or None,
        )
        return html_text, metadata

    def _raise_api_error(self, response: httpx.Response, *, retries_taken: int) -> None:
        rate_limit = RateLimitInfo.from_headers(response.headers)
        try:
            body: Any = response.json()
        except Exception:
            body = None

        body_map = body if isinstance(body, Mapping) else {}
        error_code = body_map.get("error_code")
        request_id = body_map.get("request_id") or rate_limit.request_id
        signup_url = body_map.get("signup_url")
        error_data = body_map.get("error_data")
        raw_message = body_map.get("message")
        message = (
            raw_message
            if isinstance(raw_message, str)
            else f"Context.dev API error (HTTP {response.status_code}, error_code={error_code})"
        )
        raise ContextDevAPIError(
            message,
            status_code=response.status_code,
            error_code=str(error_code) if isinstance(error_code, str) else None,
            request_id=str(request_id) if isinstance(request_id, str) else None,
            signup_url=str(signup_url) if isinstance(signup_url, str) else None,
            error_data=error_data if isinstance(error_data, Mapping) else None,
            rate_limit=rate_limit,
            retries_taken=retries_taken,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
