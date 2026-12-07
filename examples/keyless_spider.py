"""Runnable keyless Scrapy 2.20 spider example (no account required)."""

from __future__ import annotations

import asyncio
from typing import Any

import scrapy
from scrapy.crawler import AsyncCrawlerRunner


class KeylessExampleSpider(scrapy.Spider):
    name = "keyless_example"

    async def start(self) -> Any:
        yield scrapy.Request(
            "https://example.com",
            meta={"download_handler": "context_dev"},
            callback=self.parse,
        )

    def parse(self, response: scrapy.http.Response) -> None:
        meta = response.meta["context_dev_response"]
        print("Title:", response.css("title::text").get())
        print("Final URL:", response.url)
        print("Remaining keyless quota:", meta.rate_limit.remaining, "/", meta.rate_limit.limit)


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
