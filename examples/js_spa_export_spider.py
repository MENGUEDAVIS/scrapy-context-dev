"""Live JS-rendered SPA comparison & structured folder export example.

Demonstrates:
- Native Scrapy returns 0 quotes on ``https://quotes.toscrape.com/js/`` (client-side JS).
- ``ContextDevDownloadHandler`` renders the DOM (10 quotes), extracts Markdown, and
  automatically saves a structured bundle (``page.html``, ``page.md``, ``metadata.json``)
  into ``./scraped_output/<domain>/<timestamp>_<slug>/`` when ``CONTEXT_DEV_SAVE_DIR`` is set.
- A rendered page that really has zero ``.quote`` matches still calls ``parse_rendered``
  and reports ``0``. ``KEYLESS_LIMIT_REACHED`` calls ``on_context_error`` and is not
  reported as that empty result. Offline proof lives in
  ``tests/fixtures/rendered_zero_matches.html``,
  ``tests/fixtures/keyless_limit_reached.json``, and
  ``test_zero_matches_reach_parse_keyless_limit_reaches_errback``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import scrapy
from scrapy.crawler import AsyncCrawlerRunner
from scrapy.http import Response

from scrapy_context_dev import ContextDevAPIError


class JsSpaExportSpider(scrapy.Spider):
    name = "js_spa_export"

    async def start(self) -> AsyncIterator[scrapy.Request]:
        url = "https://quotes.toscrape.com/js/"
        # 1. Native Scrapy HTTP request (no JS execution)
        yield scrapy.Request(url, callback=self.parse_native)
        # 2. Opt-in Context.dev request (JS rendered + Markdown + auto folder export)
        yield scrapy.Request(
            url,
            meta={
                "download_handler": "context_dev",
                "context_dev_include_markdown": True,
            },
            callback=self.parse_rendered,
            errback=self.on_context_error,
        )

    def parse_native(self, response: Response) -> None:
        quotes = response.css(".quote .text::text").getall()
        self.logger.info("Native Scrapy -> %d quotes found", len(quotes))

    def parse_rendered(self, response: Response) -> dict[str, Any]:
        meta = response.meta["context_dev_response"]
        quotes = response.css(".quote .text::text").getall()
        saved_path = response.meta.get("context_dev_saved_path")
        self.logger.info(
            "Context.dev -> %d quotes found | saved bundle: %s",
            len(quotes),
            saved_path,
        )
        return {
            "url": response.url,
            "quotes_count": len(quotes),
            "first_quote": quotes[0] if quotes else None,
            "markdown_chars": len(meta.markdown or ""),
            "saved_path": saved_path,
            "empty_catalog": len(quotes) == 0,
        }

    def on_context_error(self, failure: Any) -> None:
        exc = failure.value
        request = getattr(failure, "request", None)
        url = request.url if request is not None else "?"
        if isinstance(exc, ContextDevAPIError) and exc.error_code == "KEYLESS_LIMIT_REACHED":
            self.logger.error(
                "Context.dev KEYLESS_LIMIT_REACHED for %s. Not an empty catalog. request_id=%s",
                url,
                exc.request_id,
            )
            return
        self.logger.error("Context.dev request failed for %s: %s", url, exc)


async def main() -> None:
    runner = AsyncCrawlerRunner(
        settings={
            "TWISTED_REACTOR_ENABLED": False,
            "DOWNLOAD_HANDLERS_BY_NAME": {
                "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
            },
            "CONTEXT_DEV_AUTH_MODE": "anonymous",
            "CONTEXT_DEV_SAVE_DIR": "./scraped_output",
        }
    )
    await runner.crawl(JsSpaExportSpider)


if __name__ == "__main__":
    asyncio.run(main())
