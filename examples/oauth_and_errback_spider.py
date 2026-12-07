"""Example showing OAuth / auto mode with explicit errback handling."""

from __future__ import annotations

import asyncio
from typing import Any

import scrapy
from scrapy.crawler import AsyncCrawlerRunner

from scrapy_context_dev import (
    ContextDevAPIError,
    ContextDevReauthRequiredError,
    ContextDevTargetError,
)


class OAuthErrbackSpider(scrapy.Spider):
    name = "oauth_errback_example"

    async def start(self) -> Any:
        yield scrapy.Request(
            "https://example.com",
            meta={"download_handler": "context_dev"},
            callback=self.parse,
            errback=self.on_error,
        )

    def parse(self, response: scrapy.http.Response) -> None:
        meta = response.meta["context_dev_response"]
        print(
            f"[{meta.auth_mode_used}] {response.url} -> {response.css('title::text').get()!r} "
            f"(credits_used={meta.credits_consumed})"
        )

    def on_error(self, failure: Any) -> None:
        exc = failure.value
        if isinstance(exc, ContextDevReauthRequiredError):
            print("OAuth session expired/revoked. Run: scrapy-context auth login")
        elif isinstance(exc, ContextDevAPIError):
            print(f"API error HTTP {exc.status_code} ({exc.error_code}): {exc}")
        elif isinstance(exc, ContextDevTargetError):
            print(f"Target failed ({exc.error_code}): {exc.url}")
        else:
            print(f"Unexpected error: {exc!r}")


async def main() -> None:
    runner = AsyncCrawlerRunner(
        settings={
            "TWISTED_REACTOR_ENABLED": False,
            "LOG_LEVEL": "WARNING",
            "DOWNLOAD_HANDLERS_BY_NAME": {
                "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
            },
            # Uses API key -> stored OAuth session -> anonymous automatically
            "CONTEXT_DEV_AUTH_MODE": "auto",
        }
    )
    await runner.crawl(OAuthErrbackSpider)


if __name__ == "__main__":
    asyncio.run(main())
