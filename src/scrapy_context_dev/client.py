"""Async HTTP client for Context.dev /v1/web/scrape supporting four auth modes:
``anonymous``, ``api_key``, ``oauth``, and ``auto``.
"""

from __future__ import annotations

import asyncio
import os
import random
from collections.abc import Iterable, Mapping
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from typing import Any

import httpx

from .capabilities import (
    CreditBudgetTracker,
    CreditReservation,
    estimate_scrape_credits,
    normalize_formats,
)
from .models import (
    AuthMode,
    ContextDevAPIError,
    ContextDevError,
    ContextDevMetadata,
    ContextDevResponseTooLargeError,
    ContextDevTargetError,
    EffectiveAuthMode,
    FormatOutcome,
    RateLimitInfo,
    parse_retry_after,
    validate_json_schema,
    validate_service_url,
    validate_target_url,
)
from .oauth import DEFAULT_REVOCATION_URL, DEFAULT_TOKEN_URL, OAuthTokenManager
from .storage import CredentialStore, try_get_default_store

DEFAULT_BASE_URL = "https://api.context.dev/v1"
DEFAULT_TIMEOUT = 120.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_MAX_JSON_PAYLOAD_BYTES = 80 * 1024 * 1024  # 80 MiB JSON memory guard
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

        validated_base = validate_service_url(base_url, label="CONTEXT_DEV_BASE_URL")
        validated_token_url = validate_service_url(oauth_token_url, label="oauth_token_url")
        validated_revocation_url = validate_service_url(
            oauth_revocation_url, label="oauth_revocation_url"
        )

        self._owns_client: bool = http_client is None
        self._client: httpx.AsyncClient = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=15.0),
            follow_redirects=False,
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
                token_url=validated_token_url,
                revocation_url=validated_revocation_url,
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
        self.base_url: str = validated_base.rstrip("/")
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
        formats: Iterable[str] | Mapping[str, Any] | None = None,
        screenshot_params: Mapping[str, Any] | None = None,
        json_schema: Mapping[str, Any] | None = None,
        json_instructions: str | None = None,
        highlights_query: str | None = None,
        extra_params: Mapping[str, Any] | None = None,
        request_timeout: float | None = None,
        max_response_bytes: int | None = None,
        require_html: bool = True,
        budget_tracker: CreditBudgetTracker | None = None,
    ) -> tuple[str, ContextDevMetadata]:
        """Scrape ``url`` via Context.dev and return ``(rendered_html, metadata)``."""
        validate_target_url(url, block_private_urls=self.block_private_urls)

        selected_formats: dict[str, bool] = (
            normalize_formats(formats) if formats is not None else {"html": True}
        )
        if require_html:
            selected_formats["html"] = True
        if include_markdown:
            selected_formats["markdown"] = True
        if screenshot_params is not None:
            selected_formats["screenshot"] = True
        if json_schema is not None:
            selected_formats["json"] = True
        if highlights_query is not None:
            selected_formats["highlights"] = True

        payload: dict[str, Any] = {"url": url, "formats": dict(selected_formats)}
        if main_content_only is not None:
            payload["sharedParams"] = {"mainContentOnly": main_content_only}
        if screenshot_params is not None:
            payload["screenshotParams"] = dict(screenshot_params)
        if json_schema is not None:
            validated_schema = validate_json_schema(json_schema)
            json_params: dict[str, Any] = {"schema": validated_schema}
            if json_instructions is not None and json_instructions.strip():
                json_params["instructions"] = json_instructions.strip()
            payload["jsonParams"] = json_params
        if highlights_query is not None and highlights_query.strip():
            payload["highlightsParams"] = {"query": highlights_query.strip()}

        if extra_params:
            for key, value in extra_params.items():
                if key == "formats" and isinstance(value, Mapping):
                    payload["formats"] = {**payload["formats"], **value}
                elif key == "sharedParams" and isinstance(value, Mapping):
                    existing = payload.get("sharedParams")
                    merged = {**(existing if isinstance(existing, Mapping) else {}), **value}
                    payload["sharedParams"] = merged
                elif key == "jsonParams" and isinstance(value, Mapping):
                    if "schema" in value and isinstance(value["schema"], Mapping):
                        validate_json_schema(value["schema"])
                    payload["jsonParams"] = dict(value)
                else:
                    payload[key] = value

        shared_obj = payload.get("sharedParams")
        has_actions = bool(isinstance(shared_obj, Mapping) and shared_obj.get("actions"))
        has_pdf_ocr = bool(
            isinstance(shared_obj, Mapping)
            and isinstance(shared_obj.get("parsers"), Mapping)
            and isinstance(shared_obj["parsers"].get("pdf"), Mapping)
            and shared_obj["parsers"]["pdf"].get("ocr") == "auto"
        )
        estimate = estimate_scrape_credits(
            self.effective_auth_mode,
            payload["formats"],
            has_actions=has_actions,
            has_pdf_ocr=has_pdf_ocr,
        )
        reservation: CreditReservation | None = (
            budget_tracker.reserve_before_request(estimate)
            if budget_tracker is not None
            else None
        )

        endpoint = f"{self.base_url}/web/scrape"
        try:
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

                # On 401 in OAuth mode: force a single refresh & retry once (never fall back)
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

            # Guard RAM before JSON parsing
            content_len_hdr = response.headers.get("content-length")
            if content_len_hdr and content_len_hdr.strip().isdigit():
                if int(content_len_hdr.strip()) > DEFAULT_MAX_JSON_PAYLOAD_BYTES:
                    raise ContextDevResponseTooLargeError(
                        "Context.dev JSON response Content-Length exceeds maximum safe size "
                        f"({DEFAULT_MAX_JSON_PAYLOAD_BYTES} bytes)."
                    )
            if len(response.content) > DEFAULT_MAX_JSON_PAYLOAD_BYTES:
                raise ContextDevResponseTooLargeError(
                    f"Context.dev JSON response ({len(response.content)} bytes) exceeds "
                    f"maximum safe size ({DEFAULT_MAX_JSON_PAYLOAD_BYTES} bytes)."
                )
        except BaseException:
            if budget_tracker is not None and reservation is not None:
                budget_tracker.release_reservation(reservation)
            raise

        rate_limit = RateLimitInfo.from_headers(response.headers)
        data = response.json()
        if not isinstance(data, Mapping):
            raise ContextDevError("Unexpected non-object JSON response from Context.dev.")

        html_requested = bool(payload["formats"].get("html"))
        html_obj = data.get("html")
        html_text = ""
        if html_requested:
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
            raw_html = html_obj.get("data")
            if not isinstance(raw_html, str):
                raise ContextDevTargetError(
                    "Context.dev returned empty HTML data.",
                    url=str(data.get("url") or url),
                    request_id=str(data.get("request_id") or rate_limit.request_id or "") or None,
                    retries_taken=attempt,
                )
            html_text = raw_html
            if max_response_bytes is not None and max_response_bytes > 0:
                encoded_len = len(html_text.encode("utf-8"))
                if encoded_len > max_response_bytes:
                    raise ContextDevResponseTooLargeError(
                        f"Rendered HTML size ({encoded_len} bytes) exceeds "
                        f"DOWNLOAD_MAXSIZE ({max_response_bytes} bytes)."
                    )
        elif isinstance(html_obj, Mapping) and isinstance(html_obj.get("data"), str):
            html_text = html_obj["data"]

        def _parse_outcome(fmt_name: str, obj: Any) -> FormatOutcome | None:
            if not isinstance(obj, Mapping):
                return None
            return FormatOutcome(
                name=fmt_name,
                requested=bool(obj.get("requested", False)),
                success=obj.get("success") if isinstance(obj.get("success"), bool) else None,
                is_truncated=bool(obj.get("isTruncated", False)),
                error_code=(
                    str(obj["error_code"]) if isinstance(obj.get("error_code"), str) else None
                ),
                message=str(obj["message"]) if isinstance(obj.get("message"), str) else None,
            )

        format_outcomes: dict[str, FormatOutcome] = {}
        for fmt_key, resp_key in (
            ("html", "html"),
            ("markdown", "markdown"),
            ("screenshot", "screenshot"),
            ("bytes", "bytes"),
            ("json", "json"),
            ("images", "images"),
            ("highlights", "highlights"),
            ("parse", "parsed"),
            ("product", "product"),
        ):
            outcome = _parse_outcome(fmt_key, data.get(resp_key))
            if outcome is not None and outcome.requested:
                format_outcomes[fmt_key] = outcome

        cache_meta = data.get("cache_metadata")
        key_meta = data.get("key_metadata")
        md_obj = data.get("markdown")
        shot_obj = data.get("screenshot")
        bytes_obj = data.get("bytes")
        json_obj = data.get("json")
        images_obj = data.get("images")
        highlights_obj = data.get("highlights")
        parsed_obj = data.get("parsed")
        product_obj = data.get("product")
        page_meta = data.get("metadata")

        bytes_data = (
            bytes_obj.get("data")
            if isinstance(bytes_obj, Mapping) and bytes_obj.get("success") is True
            else None
        )
        extracted_json = (
            json_obj.get("data")
            if isinstance(json_obj, Mapping)
            and json_obj.get("success") is True
            and isinstance(json_obj.get("data"), Mapping)
            else None
        )
        images_list = (
            tuple(item for item in images_obj.get("data", []) if isinstance(item, Mapping))
            if isinstance(images_obj, Mapping)
            and images_obj.get("success") is True
            and isinstance(images_obj.get("data"), list)
            else None
        )
        highlights_list = (
            tuple(str(item) for item in highlights_obj.get("data", []) if isinstance(item, str))
            if isinstance(highlights_obj, Mapping)
            and highlights_obj.get("success") is True
            and isinstance(highlights_obj.get("data"), list)
            else None
        )
        parsed_data = (
            parsed_obj.get("data")
            if isinstance(parsed_obj, Mapping) and parsed_obj.get("success") is True
            else None
        )
        product_data = (
            product_obj.get("data")
            if isinstance(product_obj, Mapping)
            and product_obj.get("success") is True
            and isinstance(product_obj.get("data"), Mapping)
            else None
        )

        known_top_keys = {
            "url",
            "request_id",
            "html",
            "markdown",
            "screenshot",
            "bytes",
            "json",
            "images",
            "highlights",
            "parsed",
            "product",
            "metadata",
            "cache_metadata",
            "key_metadata",
            "profile",
            "isPartial",
            "success",
        }
        extra_formats = {
            k: v for k, v in data.items() if k not in known_top_keys and v is not None
        }

        credits_consumed = (
            int(key_meta["credits_consumed"])
            if isinstance(key_meta, Mapping)
            and isinstance(key_meta.get("credits_consumed"), int)
            else None
        )
        if budget_tracker is not None and reservation is not None:
            actual_for_budget = (
                credits_consumed if credits_consumed is not None else rate_limit.credits_used
            )
            budget_tracker.settle_reservation(reservation, actual_credits=actual_for_budget)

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
            credits_consumed=credits_consumed,
            credits_remaining=(
                int(key_meta["credits_remaining"])
                if isinstance(key_meta, Mapping)
                and isinstance(key_meta.get("credits_remaining"), int)
                else None
            ),
            markdown=(
                md_obj.get("data")
                if isinstance(md_obj, Mapping)
                and md_obj.get("success") is True
                and isinstance(md_obj.get("data"), str)
                else None
            ),
            page_metadata=page_meta if isinstance(page_meta, Mapping) else None,
            extra_formats=extra_formats or None,
            screenshot_data_url=(
                shot_obj.get("data")
                if isinstance(shot_obj, Mapping)
                and shot_obj.get("success") is True
                and isinstance(shot_obj.get("data"), str)
                else None
            ),
            bytes_content_type=(
                str(bytes_data["contentType"])
                if isinstance(bytes_data, Mapping)
                and isinstance(bytes_data.get("contentType"), str)
                else None
            ),
            bytes_base64=(
                str(bytes_data["base64"])
                if isinstance(bytes_data, Mapping) and isinstance(bytes_data.get("base64"), str)
                else None
            ),
            extracted_json=extracted_json,
            json_outcome=format_outcomes.get("json"),
            images=images_list,
            highlights=highlights_list,
            parsed=parsed_data,
            product=product_data,
            is_partial=bool(data.get("isPartial", False)),
            format_outcomes=format_outcomes or None,
            estimated_credits=estimate.estimated_min_credits,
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
