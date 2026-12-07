"""Tests for opt-in structured folder export, extra_formats, and CLI `scrape` command."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
import scrapy
from scrapy.crawler import AsyncCrawlerRunner

from scrapy_context_dev import (
    AsyncContextDevScraper,
    ContextDevMetadata,
    MemoryCredentialStore,
    RateLimitInfo,
    save_scrape_bundle,
)
from scrapy_context_dev.cli import main as cli_main

SCRAPE_URL = "https://api.context.dev/v1/web/scrape"


def test_save_scrape_bundle_creates_structured_folder_and_sanitizes_path(tmp_path: Path) -> None:
    meta = ContextDevMetadata(
        request_id="req-export-1",
        final_url="https://quotes.toscrape.com/js/../../secret?a=1",
        auth_mode_used="anonymous",
        cache_status="MISS",
        cache_age_ms=0,
        rate_limit=RateLimitInfo(limit=200, remaining=199),
        markdown="# Quotes\n\nRendered quote",
        page_metadata={"title": "Quotes to Scrape"},
        extra_formats={"links": {"success": True, "data": ["https://quotes.toscrape.com/"]}},
    )
    ts = datetime(2026, 12, 7, 10, 30, 0, tzinfo=UTC)
    bundle_dir = save_scrape_bundle(
        tmp_path,
        url="https://quotes.toscrape.com/js/",
        html="<html><body><div class='quote'>Hello</div></body></html>",
        metadata=meta,
        timestamp=ts,
    )

    assert bundle_dir.is_dir()
    assert bundle_dir.resolve().is_relative_to(tmp_path.resolve())
    assert bundle_dir.parent.name == "quotes.toscrape.com"
    assert (bundle_dir / "page.html").read_text(encoding="utf-8").startswith("<html>")
    assert (bundle_dir / "page.md").read_text(encoding="utf-8") == "# Quotes\n\nRendered quote"
    extra = json.loads((bundle_dir / "extra_formats.json").read_text(encoding="utf-8"))
    assert "links" in extra

    saved_meta = json.loads((bundle_dir / "metadata.json").read_text(encoding="utf-8"))
    assert saved_meta["request_id"] == "req-export-1"
    assert saved_meta["extra_formats_keys"] == ["links"]
    assert set(saved_meta["files"]) == {
        "page.html",
        "page.md",
        "extra_formats.json",
        "metadata.json",
    }

    # Second write at identical timestamp must not overwrite existing directory
    second_dir = save_scrape_bundle(
        tmp_path,
        url="https://quotes.toscrape.com/js/",
        html="<html>second</html>",
        metadata=meta,
        timestamp=ts,
    )
    assert second_dir != bundle_dir
    assert second_dir.exists()


@pytest.mark.asyncio
async def test_client_captures_extra_formats() -> None:
    with respx.mock:
        respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "url": "https://www.context.dev/",
                    "request_id": "req-extra-1",
                    "html": {"requested": True, "success": True, "data": "<h1>Context</h1>"},
                    "markdown": {"requested": True, "success": True, "data": "# Context"},
                    "links": {"requested": True, "success": True, "data": ["https://docs.context.dev"]},
                },
            )
        )
        scraper = AsyncContextDevScraper(auth_mode="anonymous", max_retries=0)
        html, meta = await scraper.scrape(
            "https://www.context.dev/",
            include_markdown=True,
            extra_params={"formats": {"links": True}},
        )
        await scraper.aclose()

    assert "<h1>Context</h1>" in html
    assert meta.markdown == "# Context"
    assert meta.extra_formats is not None
    assert "links" in meta.extra_formats


@pytest.mark.asyncio
async def test_handler_opt_in_save_dir_exports_bundle(tmp_path: Path) -> None:
    captured: list[dict[str, object]] = []

    class ExportSpider(scrapy.Spider):
        name = "export_spider"

        async def start(self) -> object:
            yield scrapy.Request(
                "https://quotes.toscrape.com/js/",
                meta={
                    "download_handler": "context_dev",
                    "context_dev_include_markdown": True,
                },
                callback=self.parse,
            )

        def parse(self, response: scrapy.http.Response) -> None:
            captured.append(
                {
                    "quote": response.css(".quote::text").get(),
                    "saved_path": response.meta.get("context_dev_saved_path"),
                }
            )

    with respx.mock:
        respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "url": "https://quotes.toscrape.com/js/",
                    "request_id": "req-handler-save",
                    "html": {
                        "requested": True,
                        "success": True,
                        "data": "<html><body><div class='quote'>Rendered!</div></body></html>",
                    },
                    "markdown": {"requested": True, "success": True, "data": "Rendered!"},
                },
            )
        )
        runner = AsyncCrawlerRunner(
            settings={
                "TWISTED_REACTOR_ENABLED": False,
                "DOWNLOAD_HANDLERS_BY_NAME": {
                    "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
                },
                "CONTEXT_DEV_AUTH_MODE": "anonymous",
                "CONTEXT_DEV_SAVE_DIR": str(tmp_path),
                "LOG_LEVEL": "ERROR",
            }
        )
        await runner.crawl(ExportSpider)

    assert len(captured) == 1
    assert captured[0]["quote"] == "Rendered!"
    saved_dir = Path(str(captured[0]["saved_path"]))
    assert saved_dir.is_dir()
    assert (saved_dir / "page.html").exists()
    assert (saved_dir / "page.md").exists()
    assert (saved_dir / "metadata.json").exists()


def test_cli_scrape_saves_structured_folder_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = MemoryCredentialStore()
    with respx.mock:
        respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                headers={"X-RateLimit-Limit": "200", "X-RateLimit-Remaining": "194"},
                json={
                    "url": "https://www.context.dev/",
                    "request_id": "req-cli-scrape",
                    "html": {"requested": True, "success": True, "data": "<h1>Context.dev</h1>"},
                    "markdown": {"requested": True, "success": True, "data": "# Context.dev"},
                },
            )
        )
        rc = cli_main(
            [
                "scrape",
                "https://www.context.dev/",
                "--out",
                str(tmp_path),
                "--markdown",
                "--mode",
                "anonymous",
                "--json",
            ],
            store=store,
        )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    saved_dir = Path(payload["saved_dir"])
    assert saved_dir.is_dir()
    assert payload["markdown_chars"] == len("# Context.dev")
    assert (saved_dir / "page.html").exists()
    assert (saved_dir / "page.md").exists()
    assert (saved_dir / "metadata.json").exists()
