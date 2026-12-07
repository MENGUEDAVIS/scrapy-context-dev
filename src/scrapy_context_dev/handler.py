"""Scrapy 2.20+ Download Handler for Context.dev."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from scrapy import Request
from scrapy.core.downloader.handlers.base import BaseDownloadHandler
from scrapy.crawler import Crawler
from scrapy.http import HtmlResponse, Response
from scrapy.utils.asyncio import is_asyncio_available

from .client import (
    DEFAULT_BASE_URL,
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    AsyncContextDevScraper,
)
from .export import save_scrape_bundle
from .models import (
    AuthMode,
    ContextDevAPIError,
    ContextDevConfigurationError,
    ContextDevTargetError,
    ContextDevUnsupportedRequestError,
)


def _check_asyncio_compatibility(crawler: Crawler) -> None:
    """Ensure Scrapy is running in an asyncio-compatible mode without mutating global state."""
    reactor_enabled = crawler.settings.getbool("TWISTED_REACTOR_ENABLED", True)
    if not reactor_enabled:
        return
    # When Twisted reactor is enabled, httpx.AsyncClient requires AsyncioSelectorReactor
    configured_reactor = str(crawler.settings.get("TWISTED_REACTOR", "") or "")
    if configured_reactor and "AsyncioSelectorReactor" not in configured_reactor:
        raise ContextDevConfigurationError(
            f"Incompatible TWISTED_REACTOR={configured_reactor!r}. "
            "scrapy-context-dev requires either "
            "TWISTED_REACTOR='twisted.internet.asyncioreactor.AsyncioSelectorReactor' "
            "or TWISTED_REACTOR_ENABLED=False (Scrapy 2.20+ pure asyncio mode)."
        )
    try:
        import sys

        if "twisted.internet.reactor" in sys.modules and not is_asyncio_available():
            raise ContextDevConfigurationError(
                "A non-asyncio Twisted reactor is already installed. Configure "
                "TWISTED_REACTOR='twisted.internet.asyncioreactor.AsyncioSelectorReactor' "
                "or TWISTED_REACTOR_ENABLED=False."
            )
    except ContextDevConfigurationError:
        raise
    except Exception:
        # Reactor not installed yet (e.g. unit test with get_crawler)
        return


class ContextDevDownloadHandler(BaseDownloadHandler):
    """Opt-in Scrapy 2.20+ Download Handler backed by Context.dev ``/v1/web/scrape``.

    Recommended activation via ``DOWNLOAD_HANDLERS_BY_NAME``::

        DOWNLOAD_HANDLERS_BY_NAME = {
            "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
        }

    And per-request opt-in::

        scrapy.Request("https://example.com", meta={"download_handler": "context_dev"})
    """

    def __init__(self, crawler: Crawler) -> None:
        super().__init__(crawler)
        _check_asyncio_compatibility(crawler)
        settings = crawler.settings

        auth_mode_raw = str(settings.get("CONTEXT_DEV_AUTH_MODE", "anonymous")).strip()
        if auth_mode_raw not in ("anonymous", "api_key", "oauth", "auto"):
            raise ContextDevConfigurationError(
                f"Invalid CONTEXT_DEV_AUTH_MODE={auth_mode_raw!r}; "
                "expected 'anonymous', 'api_key', 'oauth', or 'auto'."
            )
        auth_mode = cast(AuthMode, auth_mode_raw)
        api_key = settings.get("CONTEXT_DEV_API_KEY")
        base_url = str(settings.get("CONTEXT_DEV_BASE_URL", DEFAULT_BASE_URL))
        timeout = float(settings.getfloat("CONTEXT_DEV_TIMEOUT", DEFAULT_TIMEOUT))
        max_retries = int(settings.getint("CONTEXT_DEV_MAX_RETRIES", DEFAULT_MAX_RETRIES))
        block_private = bool(settings.getbool("CONTEXT_DEV_BLOCK_PRIVATE_URLS", True))

        self._include_markdown: bool = bool(settings.getbool("CONTEXT_DEV_INCLUDE_MARKDOWN", False))
        self._main_content_only: bool | None = (
            settings.getbool("CONTEXT_DEV_MAIN_CONTENT_ONLY")
            if settings.get("CONTEXT_DEV_MAIN_CONTENT_ONLY") is not None
            else None
        )
        self._default_maxsize: int = int(settings.getint("DOWNLOAD_MAXSIZE", 0))
        raw_save_dir = settings.get("CONTEXT_DEV_SAVE_DIR")
        self._save_dir: str | None = (
            str(raw_save_dir).strip() if raw_save_dir and str(raw_save_dir).strip() else None
        )
        self._scraper = AsyncContextDevScraper(
            auth_mode=auth_mode,
            api_key=str(api_key) if api_key is not None else None,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            block_private_urls=block_private,
        )

    async def download_request(self, request: Request) -> Response:
        # Strict HTTP method & body check: /v1/web/scrape only supports GET without body
        if request.method.upper() != "GET":
            raise ContextDevUnsupportedRequestError(
                f"HTTP method {request.method!r} is not supported by Context.dev /v1/web/scrape "
                "(only GET requests are supported)."
            )
        if request.body:
            raise ContextDevUnsupportedRequestError(
                "Requests with a non-empty body are not supported by Context.dev /v1/web/scrape."
            )

        stats = self.crawler.stats
        if stats is not None:
            stats.inc_value("context_dev/requests")
            stats.inc_value(f"context_dev/{self._scraper.effective_auth_mode}_requests")

        req_opts = request.meta.get("context_dev_options")
        extra_params: Mapping[str, Any] | None = req_opts if isinstance(req_opts, Mapping) else None
        include_md = bool(request.meta.get("context_dev_include_markdown", self._include_markdown))
        main_content_only = request.meta.get(
            "context_dev_main_content_only", self._main_content_only
        )
        req_timeout_raw = request.meta.get("download_timeout")
        req_timeout = float(req_timeout_raw) if req_timeout_raw is not None else None
        maxsize_raw = request.meta.get("download_maxsize", self._default_maxsize)
        maxsize = int(maxsize_raw) if maxsize_raw is not None else 0

        try:
            html, meta = await self._scraper.scrape(
                request.url,
                include_markdown=include_md,
                main_content_only=main_content_only,
                extra_params=extra_params,
                request_timeout=req_timeout,
                max_response_bytes=maxsize if maxsize > 0 else None,
            )
        except ContextDevAPIError as exc:
            if stats is not None:
                stats.inc_value("context_dev/errors")
                stats.inc_value(f"context_dev/api_errors/{exc.status_code}")
                if exc.retries_taken:
                    stats.inc_value("context_dev/retries", exc.retries_taken)
                if exc.error_code:
                    stats.inc_value(f"context_dev/error_codes/{exc.error_code}")
            raise
        except ContextDevTargetError as exc:
            if stats is not None:
                stats.inc_value("context_dev/errors")
                stats.inc_value("context_dev/target_errors")
                if exc.retries_taken:
                    stats.inc_value("context_dev/retries", exc.retries_taken)
                if exc.error_code:
                    stats.inc_value(f"context_dev/target_error_codes/{exc.error_code}")
            raise

        if stats is not None:
            stats.inc_value("context_dev/success")
            if meta.retries_taken:
                stats.inc_value("context_dev/retries", meta.retries_taken)
            if meta.credits_consumed is not None and meta.credits_consumed > 0:
                stats.inc_value("context_dev/credits_used", meta.credits_consumed)
            elif meta.rate_limit.credits_used is not None and meta.rate_limit.credits_used > 0:
                stats.inc_value("context_dev/credits_used", meta.rate_limit.credits_used)
            if meta.rate_limit.remaining is not None:
                stats.set_value("context_dev/rate_limit_remaining", meta.rate_limit.remaining)

        flags = [
            "context_dev",
            f"context_dev_auth:{meta.auth_mode_used}",
            "context_dev_synthetic_status",
        ]
        if meta.cache_status:
            flags.append(f"context_dev_cache:{meta.cache_status}")

        request.meta["context_dev_response"] = meta
        save_dir_raw = request.meta.get("context_dev_save_dir", self._save_dir)
        if save_dir_raw and str(save_dir_raw).strip():
            saved_path = save_scrape_bundle(
                str(save_dir_raw).strip(),
                url=request.url,
                html=html,
                metadata=meta,
            )
            request.meta["context_dev_saved_path"] = str(saved_path)
            if stats is not None:
                stats.inc_value("context_dev/saved_bundles")
        return HtmlResponse(
            url=meta.final_url,
            status=200,
            headers={b"Content-Type": b"text/html; charset=utf-8"},
            body=html.encode("utf-8"),
            encoding="utf-8",
            request=request,
            flags=flags,
        )

    async def close(self) -> None:
        await self._scraper.aclose()
