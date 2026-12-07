"""Advanced authenticated extraction example (v0.2.0):
screenshot + structured JSON schema + credit budget guard + binary bundle export.

Requires authentication (``CONTEXT_DEV_API_KEY`` or ``scrapy-context auth login``).
Estimated cost: 5 credits per page (1 base + 4 for AI JSON extraction; screenshot included).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import scrapy
from scrapy.crawler import AsyncCrawlerRunner
from scrapy.http import Response

QUOTE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "page_title": {"type": "string"},
        "quotes_count": {"type": "integer"},
        "sample_authors": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["page_title"],
}


class AdvancedExtractionSpider(scrapy.Spider):
    name = "advanced_extraction"

    async def start(self) -> AsyncIterator[scrapy.Request]:
        yield scrapy.Request(
            "https://quotes.toscrape.com/js/",
            meta={
                "download_handler": "context_dev",
                "context_dev_formats": ["html", "markdown", "screenshot", "json"],
                "context_dev_screenshot_params": {"area": "viewport", "format": "png"},
                "context_dev_json_schema": QUOTE_SCHEMA,
                "context_dev_json_instructions": "Extract only facts visible on the page.",
            },
            callback=self.parse,
        )

    def parse(self, response: Response) -> dict[str, Any]:
        meta = response.meta["context_dev_response"]
        return {
            "url": response.url,
            "css_quotes": len(response.css(".quote .text::text").getall()),
            "extracted_json": meta.extracted_json,
            "credits_consumed": meta.credits_consumed,
            "saved_path": response.meta.get("context_dev_saved_path"),
        }


async def main() -> None:
    runner = AsyncCrawlerRunner(
        settings={
            "TWISTED_REACTOR_ENABLED": False,
            "DOWNLOAD_HANDLERS_BY_NAME": {
                "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
            },
            "CONTEXT_DEV_AUTH_MODE": "auto",
            "CONTEXT_DEV_MAX_CREDITS_PER_REQUEST": 5,
            "CONTEXT_DEV_MAX_CREDITS_PER_CRAWL": 10,
            "CONTEXT_DEV_SAVE_DIR": "./scraped_advanced",
        }
    )
    await runner.crawl(AdvancedExtractionSpider)


if __name__ == "__main__":
    asyncio.run(main())
