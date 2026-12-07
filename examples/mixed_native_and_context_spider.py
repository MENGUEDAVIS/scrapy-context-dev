"""Example combining native Scrapy HTTP and selective Context.dev requests."""

from __future__ import annotations

import asyncio
from typing import Any

import scrapy
from scrapy.crawler import AsyncCrawlerRunner


class MixedSpider(scrapy.Spider):
    name = "mixed_native_and_context"

    async def start(self) -> Any:
        # Static page via native Scrapy HTTP
        yield scrapy.Request("https://example.com", callback=self.parse_native)
        # Selective opt-in via Context.dev
        yield scrapy.Request(
            "https://www.iana.org/domains/reserved",
            meta={"download_handler": "context_dev"},
            callback=self.parse_context,
        )

    def parse_native(self, response: scrapy.http.Response) -> None:
        print("[native]", response.url, response.css("title::text").get())

    def parse_context(self, response: scrapy.http.Response) -> None:
        meta = response.meta["context_dev_response"]
        print("[context.dev]", response.url, response.css("title::text").get(), meta.cache_status)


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
    await runner.crawl(MixedSpider)


if __name__ == "__main__":
    asyncio.run(main())
