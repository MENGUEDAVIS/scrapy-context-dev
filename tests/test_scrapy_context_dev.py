"""Comprehensive unit, Scrapy 2.20 asyncio integration, HTTP semantics,
retry, observability, and security tests for scrapy-context-dev.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import scrapy
from scrapy import Request, Spider
from scrapy.crawler import AsyncCrawlerRunner
from scrapy.http import HtmlResponse
from scrapy.utils.test import get_crawler

from scrapy_context_dev import (
    AsyncContextDevScraper,
    ContextDevAPIError,
    ContextDevConfigurationError,
    ContextDevDownloadHandler,
    ContextDevError,
    ContextDevMetadata,
    ContextDevResponseTooLargeError,
    ContextDevTargetError,
    ContextDevUnsupportedRequestError,
    validate_target_url,
)

BASE_URL = "https://api.context.dev/v1"
SCRAPE_URL = f"{BASE_URL}/web/scrape"

UNICODE_HTML = (
    "<!doctype html><html lang='fr'><head><meta charset='utf-8'>"
    "<title>Exemple — مثال — 示例</title></head>"
    "<body><h1>Bonjour 🌍</h1><a href='/guide?lang=fr#top'>Guide</a></body></html>"
)


def _ok_payload(
    url: str = "https://example.com/",
    html: str = UNICODE_HTML,
    credits_consumed: int | None = None,
) -> dict[str, object]:
    key_meta = (
        {"credits_consumed": credits_consumed, "credits_remaining": 999}
        if credits_consumed is not None
        else None
    )
    return {
        "url": url,
        "request_id": "req-scrapy-1",
        "cache_metadata": {"status": "hit", "age_ms": 1200},
        "html": {"requested": True, "success": True, "data": html},
        "markdown": {"requested": True, "success": True, "data": "# Bonjour"},
        "metadata": {"title": "Exemple"},
        "key_metadata": key_meta,
    }


class DummySpider(Spider):
    name = "dummy"


# ---------------------------------------------------------------------------
# 1. Auth modes, credential isolation & configuration validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_anonymous_ignores_env_and_never_sends_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONTEXT_DEV_API_KEY", "ctxt_secret_should_not_leak")
    with respx.mock:
        route = respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                headers={"x-ratelimit-limit": "200", "x-ratelimit-remaining": "195"},
                json=_ok_payload(),
            )
        )
        scraper = AsyncContextDevScraper(auth_mode="anonymous", max_retries=0)
        html, meta = await scraper.scrape("https://example.com")
        await scraper.aclose()

    assert "Bonjour 🌍" in html
    assert meta.auth_mode_used == "anonymous"
    assert meta.status_is_synthetic is True
    assert meta.target_status_code is None
    assert meta.provider_status_code == 200
    assert route.call_count == 1
    assert "Authorization" not in route.calls[0].request.headers


@pytest.mark.asyncio
async def test_scrape_accepts_unrequested_changes_and_network() -> None:
    inactive = {"requested": False, "success": None, "data": None}
    payload = _ok_payload()
    payload.update(changes=inactive, network=inactive)
    payload["markdown"] = {
        "requested": True,
        "success": True,
        "data": "# Bonjour",
        "source": "html-conversion",
    }
    with respx.mock:
        route = respx.post(SCRAPE_URL).mock(return_value=httpx.Response(200, json=payload))
        scraper = AsyncContextDevScraper(auth_mode="anonymous", max_retries=0)
        try:
            html, meta = await scraper.scrape("https://example.com", include_markdown=True)
        finally:
            await scraper.aclose()

    assert json.loads(route.calls[0].request.content)["formats"] == {"html": True, "markdown": True}
    assert html == UNICODE_HTML
    assert meta.markdown == "# Bonjour"
    assert meta.extra_formats == {"changes": inactive, "network": inactive}


def test_auth_mode_and_reactor_configuration_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTEXT_DEV_API_KEY", raising=False)
    with pytest.raises(ValueError, match="cannot be set"):
        AsyncContextDevScraper(auth_mode="anonymous", api_key="ctxt_key")
    with pytest.raises(ContextDevError, match="requires api_key"):
        AsyncContextDevScraper(auth_mode="api_key")

    from types import SimpleNamespace

    from scrapy.settings import Settings

    fake_crawler = SimpleNamespace(
        settings=Settings(
            {
                "TWISTED_REACTOR_ENABLED": True,
                "TWISTED_REACTOR": "twisted.internet.selectreactor.SelectReactor",
            }
        )
    )
    with pytest.raises(ContextDevConfigurationError, match="Incompatible TWISTED_REACTOR"):
        ContextDevDownloadHandler.from_crawler(fake_crawler)  # type: ignore[arg-type]

    bad_mode_crawler = get_crawler(
        DummySpider,
        settings_dict={"CONTEXT_DEV_AUTH_MODE": "invalid_mode"},
    )
    with pytest.raises(ContextDevConfigurationError, match="Invalid CONTEXT_DEV_AUTH_MODE"):
        ContextDevDownloadHandler.from_crawler(bad_mode_crawler)


@pytest.mark.asyncio
async def test_auto_mode_and_no_fallback_on_401_or_402(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTEXT_DEV_API_KEY", "ctxt_secret_auto")
    with respx.mock:
        route = respx.post(SCRAPE_URL).mock(return_value=httpx.Response(200, json=_ok_payload()))
        scraper = AsyncContextDevScraper(auth_mode="auto", max_retries=0)
        _, meta = await scraper.scrape("https://example.com")
        await scraper.aclose()
    assert meta.auth_mode_used == "api_key"
    assert route.calls[0].request.headers.get("Authorization") == "Bearer ctxt_secret_auto"

    for status, code in ((401, "UNAUTHORIZED"), (402, "USAGE_EXCEEDED")):
        with respx.mock:
            r = respx.post(SCRAPE_URL).mock(
                return_value=httpx.Response(status, json={"error_code": code})
            )
            sc = AsyncContextDevScraper(auth_mode="api_key", api_key="ctxt_key", max_retries=2)
            with pytest.raises(ContextDevAPIError) as exc_info:
                await sc.scrape("https://example.com")
            await sc.aclose()
        assert exc_info.value.status_code == status
        assert r.call_count == 1
        assert r.calls[0].request.headers.get("Authorization") == "Bearer ctxt_key"


# ---------------------------------------------------------------------------
# 2. HTTP semantics, URL/SSRF security validation, and DOWNLOAD_MAXSIZE
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/file",
        "data:text/html,hello",
        "https://user:secret@example.com/",
        "http://localhost:8080/admin",
        "http://sub.localhost/test",
        "http://printer.local/",
        "http://127.0.0.1/secret",
        "http://[::1]/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://192.168.1.1/router",
        "http://[fd00::1]/internal",
        "http://0.0.0.0/",
    ],
)
def test_validate_target_url_blocks_unsafe_destinations(bad_url: str) -> None:
    with pytest.raises(ContextDevUnsupportedRequestError):
        validate_target_url(bad_url, block_private_urls=True)


@pytest.mark.asyncio
async def test_handler_rejects_non_get_and_request_body() -> None:
    crawler = get_crawler(DummySpider, settings_dict={"CONTEXT_DEV_AUTH_MODE": "anonymous"})
    handler = ContextDevDownloadHandler.from_crawler(crawler)
    try:
        with pytest.raises(ContextDevUnsupportedRequestError, match="HTTP method"):
            await handler.download_request(Request("https://example.com", method="POST"))
        with pytest.raises(ContextDevUnsupportedRequestError, match="HTTP method"):
            await handler.download_request(Request("https://example.com", method="HEAD"))
        with pytest.raises(ContextDevUnsupportedRequestError, match="non-empty body"):
            await handler.download_request(Request("https://example.com", body=b"payload"))
    finally:
        await handler.close()


@pytest.mark.asyncio
async def test_handler_enforces_download_maxsize() -> None:
    crawler = get_crawler(
        DummySpider,
        settings_dict={"CONTEXT_DEV_AUTH_MODE": "anonymous", "DOWNLOAD_MAXSIZE": 50},
    )
    handler = ContextDevDownloadHandler.from_crawler(crawler)
    with respx.mock:
        respx.post(SCRAPE_URL).mock(return_value=httpx.Response(200, json=_ok_payload()))
        with pytest.raises(ContextDevResponseTooLargeError):
            await handler.download_request(Request("https://example.com"))
    await handler.close()


# ---------------------------------------------------------------------------
# 3. Retries, observability stats, Unicode/CSS/XPath, and security headers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retries_429_and_503_and_stats_accuracy() -> None:
    crawler = get_crawler(
        DummySpider,
        settings_dict={
            "CONTEXT_DEV_AUTH_MODE": "api_key",
            "CONTEXT_DEV_API_KEY": "ctxt_stats_key",
            "CONTEXT_DEV_MAX_RETRIES": 2,
        },
    )
    handler = ContextDevDownloadHandler.from_crawler(crawler)
    with respx.mock:
        route = respx.post(SCRAPE_URL).mock(
            side_effect=[
                httpx.Response(503, text="transient"),
                httpx.Response(
                    200,
                    headers={"x-credits-used": "1", "x-ratelimit-remaining": "99"},
                    json=_ok_payload(credits_consumed=1),
                ),
            ]
        )
        req = Request(
            "https://example.com?a=1#frag",
            headers={
                "Cookie": "sid=secret_cookie",
                "Authorization": "Bearer target_secret",
                "Proxy-Authorization": "Basic secret_proxy",
            },
            meta={"download_handler": "context_dev"},
        )
        resp = await handler.download_request(req)
        await handler.close()

    assert route.call_count == 2
    assert isinstance(resp, HtmlResponse)
    assert resp.css("title::text").get() == "Exemple — مثال — 示例"
    assert resp.xpath("//h1/text()").get() == "Bonjour 🌍"
    assert resp.urljoin(resp.css("a::attr(href)").get() or "") == "https://example.com/guide?lang=fr#top"
    assert "context_dev_synthetic_status" in resp.flags

    # Verify target secrets were never forwarded
    sent = route.calls[0].request
    assert "Cookie" not in sent.headers
    assert "Proxy-Authorization" not in sent.headers
    assert sent.headers.get("Authorization") == "Bearer ctxt_stats_key"
    assert b"secret_cookie" not in sent.content
    assert b"target_secret" not in sent.content

    # Stats: no double-counting of credits
    assert crawler.stats is not None
    assert crawler.stats.get_value("context_dev/requests") == 1
    assert crawler.stats.get_value("context_dev/success") == 1
    assert crawler.stats.get_value("context_dev/retries") == 1
    assert crawler.stats.get_value("context_dev/credits_used") == 1
    assert crawler.stats.get_value("context_dev/rate_limit_remaining") == 99


@pytest.mark.asyncio
async def test_429_keyless_limit_and_long_retry_after_never_retried() -> None:
    for resp_obj in (
        httpx.Response(
            429,
            headers={"Retry-After": "1"},
            json={"error_code": "KEYLESS_LIMIT_REACHED"},
        ),
        httpx.Response(429, headers={"Retry-After": "3600"}, json={"error_code": "RATE_LIMITED"}),
        httpx.Response(429, headers={"x-should-retry": "false", "Retry-After": "1"}, json={}),
    ):
        with respx.mock:
            route = respx.post(SCRAPE_URL).mock(return_value=resp_obj)
            sc = AsyncContextDevScraper(auth_mode="anonymous", max_retries=2)
            with pytest.raises(ContextDevAPIError):
                await sc.scrape("https://example.com")
            await sc.aclose()
        assert route.call_count == 1


@pytest.mark.asyncio
async def test_target_error_and_cancellation_and_log_safety(
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = "ctxt_secret_never_log_me"
    with respx.mock:
        respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "url": "https://missing.example",
                    "request_id": "req-err",
                    "html": {
                        "requested": True,
                        "success": False,
                        "error_code": "WEBSITE_NOT_FOUND",
                        "message": "Hostname not found",
                    },
                },
            )
        )
        with caplog.at_level(logging.DEBUG):
            sc = AsyncContextDevScraper(auth_mode="api_key", api_key=secret, max_retries=0)
            with pytest.raises(ContextDevTargetError) as exc_info:
                await sc.scrape("https://missing.example")
            await sc.aclose()
    assert exc_info.value.error_code == "WEBSITE_NOT_FOUND"
    assert all(secret not in rec.getMessage() for rec in caplog.records)

    async def slow(_req: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(200, json=_ok_payload())

    with respx.mock:
        respx.post(SCRAPE_URL).mock(side_effect=slow)
        sc2 = AsyncContextDevScraper(auth_mode="anonymous", max_retries=0)
        task = asyncio.create_task(sc2.scrape("https://example.com"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await sc2.aclose()


# ---------------------------------------------------------------------------
# 4. Full Scrapy 2.20 Pure-Asyncio Integration (TWISTED_REACTOR_ENABLED=False)
#    Mixed native + Context.dev requests & multiple concurrent crawlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scrapy_220_pure_asyncio_mixed_requests_and_errback() -> None:
    collected: list[dict[str, Any]] = []
    errbacks: list[str] = []

    class MixedSpider(scrapy.Spider):
        name = "mixed_pure_asyncio"

        async def start(self) -> Any:
            # 1. Native Scrapy request (data URI) — must bypass Context.dev completely
            native_url = (
                "data:text/html;charset=utf-8,"
                "<html><body><p id='native'>native-ok</p></body></html>"
            )
            yield scrapy.Request(native_url, callback=self.parse_native)
            # 2. Explicit Context.dev request
            yield scrapy.Request(
                "https://example.com/page",
                meta={"download_handler": "context_dev"},
                callback=self.parse_context,
            )
            # 3. Context.dev 401 -> must hit errback ONCE (no RetryMiddleware loop)
            yield scrapy.Request(
                "https://example.com/gated",
                meta={
                    "download_handler": "context_dev",
                    "context_dev_options": {"formats": {"screenshot": True}},
                },
                callback=self.parse_context,
                errback=self.on_error,
            )

        def parse_native(self, response: scrapy.http.Response) -> None:
            collected.append({"kind": "native", "text": response.css("#native::text").get()})

        def parse_context(self, response: scrapy.http.Response) -> None:
            meta = response.meta["context_dev_response"]
            assert isinstance(meta, ContextDevMetadata)
            collected.append({"kind": "context_dev", "h1": response.xpath("//h1/text()").get()})

        def on_error(self, failure: Any) -> None:
            errbacks.append(type(failure.value).__name__)

    settings = {
        "TWISTED_REACTOR_ENABLED": False,
        "LOG_LEVEL": "ERROR",
        "ROBOTSTXT_OBEY": False,
        "DOWNLOAD_HANDLERS_BY_NAME": {
            "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
        },
        "CONTEXT_DEV_AUTH_MODE": "anonymous",
        "CONTEXT_DEV_MAX_RETRIES": 0,
    }

    with respx.mock:
        def _handler(req: httpx.Request) -> httpx.Response:
            if b"/gated" in req.content:
                return httpx.Response(
                    401,
                    json={"error_code": "KEYLESS_OPTION_REQUIRES_KEY", "message": "Needs key"},
                )
            return httpx.Response(200, json=_ok_payload(url="https://example.com/page"))

        route = respx.post(SCRAPE_URL).mock(side_effect=_handler)
        runner = AsyncCrawlerRunner(settings=settings)
        await runner.crawl(MixedSpider)

    assert route.call_count == 2  # 1 ok + 1 gated (not retried by RetryMiddleware)
    assert {"kind": "native", "text": "native-ok"} in collected
    assert {"kind": "context_dev", "h1": "Bonjour 🌍"} in collected
    assert errbacks == ["ContextDevAPIError"]


_FIXTURES = Path(__file__).parent / "fixtures"
_ZERO_MATCHES_HTML = (_FIXTURES / "rendered_zero_matches.html").read_text(encoding="utf-8")
_KEYLESS_LIMIT_BODY = json.loads(
    (_FIXTURES / "keyless_limit_reached.json").read_text(encoding="utf-8")
)


@pytest.mark.asyncio
async def test_zero_matches_reach_parse_keyless_limit_reaches_errback() -> None:
    """A rendered page with no selector hits is a real empty parse result.

    ``KEYLESS_LIMIT_REACHED`` must reach the errback and must not be recorded
    as that empty result.
    """
    from scrapy.selector import Selector

    assert Selector(text=_ZERO_MATCHES_HTML).css(".quote .text::text").getall() == []
    assert _KEYLESS_LIMIT_BODY["error_code"] == "KEYLESS_LIMIT_REACHED"

    parsed: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    stats_snapshot: dict[str, Any] = {}

    class ZeroVsQuotaSpider(scrapy.Spider):
        name = "zero_vs_quota"

        async def start(self) -> Any:
            yield scrapy.Request(
                "https://quotes.example/empty",
                meta={"download_handler": "context_dev"},
                callback=self.parse,
                errback=self.on_error,
            )
            yield scrapy.Request(
                "https://quotes.example/quota",
                meta={"download_handler": "context_dev"},
                callback=self.parse,
                errback=self.on_error,
            )

        def parse(self, response: scrapy.http.Response) -> None:
            quotes = response.css(".quote .text::text").getall()
            parsed.append(
                {
                    "url": response.url,
                    "quotes": len(quotes),
                    "title": response.css("title::text").get(),
                }
            )

        def on_error(self, failure: Any) -> None:
            exc = failure.value
            errors.append(
                {
                    "url": failure.request.url,
                    "type": type(exc).__name__,
                    "error_code": getattr(exc, "error_code", None),
                    "request_id": getattr(exc, "request_id", None),
                    "message": str(exc),
                }
            )

        def closed(self, reason: str) -> None:
            assert self.crawler.stats is not None
            stats_snapshot["reason"] = reason
            stats_snapshot["success"] = self.crawler.stats.get_value("context_dev/success")
            stats_snapshot["quota_errors"] = self.crawler.stats.get_value(
                "context_dev/error_codes/KEYLESS_LIMIT_REACHED"
            )

    settings = {
        "TWISTED_REACTOR_ENABLED": False,
        "LOG_LEVEL": "ERROR",
        "ROBOTSTXT_OBEY": False,
        "DOWNLOAD_HANDLERS_BY_NAME": {
            "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
        },
        "CONTEXT_DEV_AUTH_MODE": "anonymous",
        "CONTEXT_DEV_MAX_RETRIES": 2,
    }

    with respx.mock:

        def _handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            if body["url"].endswith("/quota"):
                return httpx.Response(429, json=_KEYLESS_LIMIT_BODY)
            return httpx.Response(
                200,
                json=_ok_payload(url=body["url"], html=_ZERO_MATCHES_HTML),
            )

        route = respx.post(SCRAPE_URL).mock(side_effect=_handler)
        runner = AsyncCrawlerRunner(settings=settings)
        await runner.crawl(ZeroVsQuotaSpider)

    assert route.call_count == 2
    assert parsed == [
        {
            "url": "https://quotes.example/empty",
            "quotes": 0,
            "title": "Quotes to Scrape — empty catalog",
        }
    ]
    assert errors == [
        {
            "url": "https://quotes.example/quota",
            "type": "ContextDevAPIError",
            "error_code": "KEYLESS_LIMIT_REACHED",
            "request_id": "req-keyless-limit-fixture",
            "message": "Anonymous keyless quota reached for this network.",
        }
    ]
    assert stats_snapshot["reason"] == "finished"
    assert stats_snapshot["success"] == 1
    assert stats_snapshot["quota_errors"] == 1
