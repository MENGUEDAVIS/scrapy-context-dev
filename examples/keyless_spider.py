"""Runnable keyless Scrapy 2.20 spider example (no account required).

``parse`` runs only after a successful render. A page with zero selector
matches is still a successful parse. ``KEYLESS_LIMIT_REACHED`` is a quota
failure and is reported from ``on_error`` instead of looking like an empty page.
"""

from __future__ import annotations

import asyncio
from typing import Any

import scrapy
from scrapy.crawler import AsyncCrawlerRunner

from scrapy_context_dev import ContextDevAPIError


class KeylessExampleSpider(scrapy.Spider):
    name = "keyless_example"

    async def start(self) -> Any:
        yield scrapy.Request(
            "https://example.com",
            meta={"download_handler": "context_dev"},
            callback=self.parse,
            errback=self.on_error,
        )

    def parse(self, response: scrapy.http.Response) -> None:
        meta = response.meta["context_dev_response"]
        print("Title:", response.css("title::text").get())
        print("Final URL:", response.url)
        print("Remaining keyless quota:", meta.rate_limit.remaining, "/", meta.rate_limit.limit)

    def on_error(self, failure: Any) -> None:
        exc = failure.value
        if isinstance(exc, ContextDevAPIError) and exc.error_code == "KEYLESS_LIMIT_REACHED":
            print(
                "KEYLESS_LIMIT_REACHED: anonymous quota is exhausted. "
                "This is not an empty page. "
                f"request_id={exc.request_id} signup_url={exc.signup_url}"
            )
            return
        if isinstance(exc, ContextDevAPIError):
            print(f"API error HTTP {exc.status_code} ({exc.error_code}): {exc}")
            return
        print(f"Request failed: {exc!r}")


async def main() -> None:
    runner = AsyncCrawlerRunner(
        settings={
            "TWISTED_REACTOR_ENABLED": False,
            "LOG_LEVEL": "WARNING",
            "DOWNLOAD_HANDLERS_BY_NAME": {
                "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
            },
            "CONTEXT_DEV_AUTH_MODE": "anonymous",
        }
    )
    await runner.crawl(KeylessExampleSpider)


if __name__ == "__main__":
    asyncio.run(main())
