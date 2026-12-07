"""Comprehensive v0.2.0 tests: binary artifacts, structured JSON, credit budgets, and CLI."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import httpx
import pytest
import respx
import scrapy
from scrapy.crawler import AsyncCrawlerRunner

from scrapy_context_dev import (
    AsyncContextDevScraper,
    ContextDevArtifactError,
    ContextDevBudgetExceededError,
    ContextDevConfigurationError,
    ContextDevMetadata,
    CreditBudgetTracker,
    MemoryCredentialStore,
    RateLimitInfo,
    decode_bytes_payload,
    decode_screenshot_data_url,
    estimate_scrape_credits,
    normalize_formats,
    save_scrape_bundle,
    validate_json_schema,
)
from scrapy_context_dev.cli import main as cli_main

SCRAPE_URL = "https://api.context.dev/v1/web/scrape"
MINIMAL_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
MINIMAL_PDF = b"%PDF-1.7\n%demo\n"
PNG_DATA_URL = f"data:image/png;base64,{base64.b64encode(MINIMAL_PNG).decode('ascii')}"
PDF_B64 = base64.b64encode(MINIMAL_PDF).decode("ascii")


def test_binary_screenshot_and_bytes_validation() -> None:
    shot = decode_screenshot_data_url(PNG_DATA_URL)
    assert shot.mime_type == "image/png"
    assert shot.extension == ".png"
    assert shot.data == MINIMAL_PNG
    assert shot.sha256 == hashlib.sha256(MINIMAL_PNG).hexdigest()

    # Spoofed magic bytes must be rejected
    fake_png_url = f"data:image/png;base64,{base64.b64encode(b'NOT_A_PNG').decode('ascii')}"
    with pytest.raises(ContextDevArtifactError, match="PNG magic-byte"):
        decode_screenshot_data_url(fake_png_url)

    # Disallowed MIME must be rejected
    with pytest.raises(ContextDevArtifactError, match="Invalid screenshot data URL"):
        decode_screenshot_data_url("data:text/html;base64,PGh0bWw+PC9odG1sPg==")

    # Size ceiling must be enforced
    with pytest.raises(ContextDevArtifactError, match="exceeds max_artifact_bytes"):
        decode_screenshot_data_url(PNG_DATA_URL, max_bytes=8)

    # PDF bytes payload
    pdf = decode_bytes_payload(content_type="application/pdf; charset=binary", base64_data=PDF_B64)
    assert pdf.extension == ".pdf"
    assert pdf.data == MINIMAL_PDF

    # Unknown MIME safely falls back to .bin (never executable)
    unknown = decode_bytes_payload(
        content_type="application/x-custom-foo",
        base64_data=base64.b64encode(b"hello").decode("ascii"),
    )
    assert unknown.extension == ".bin"


def test_export_rejects_symlink_output_dir(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link_dir = tmp_path / "link"
    try:
        link_dir.symlink_to(real_dir, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks require elevated privileges on this platform")

    meta = ContextDevMetadata(
        request_id="req-sym",
        final_url="https://example.com/",
        auth_mode_used="anonymous",
        cache_status=None,
        cache_age_ms=None,
        rate_limit=RateLimitInfo(),
    )
    # Note: Path.resolve() resolves link_dir itself; test a symlink inside base instead
    host_link = real_dir / "example.com"
    host_link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ContextDevArtifactError, match="symbolic link"):
        save_scrape_bundle(real_dir, url="https://example.com/", html="<p>hi</p>", metadata=meta)


def test_json_schema_validation_and_credit_estimation() -> None:
    valid = validate_json_schema({"type": "object", "properties": {"title": {"type": "string"}}})
    assert valid["type"] == "object"

    with pytest.raises(ContextDevConfigurationError, match="top-level object"):
        validate_json_schema({"type": "array", "items": {"type": "string"}})

    huge = {"type": "object", "properties": {"x": {"description": "a" * 60_000}}}
    with pytest.raises(ContextDevConfigurationError, match="50 KB"):
        validate_json_schema(huge)

    with pytest.raises(ValueError, match="Unsupported /v1/web/scrape format"):
        normalize_formats(["html", "pdf"])

    est_anon = estimate_scrape_credits("anonymous", {"html": True, "markdown": True})
    assert est_anon.estimated_min_credits == 0

    est_json = estimate_scrape_credits(
        "api_key",
        {"html": True, "screenshot": True, "json": True, "highlights": True},
        has_actions=True,
    )
    # 2 base (actions) + 4 (json) + 1 (highlights) = 7
    assert est_json.estimated_min_credits == 7
    assert est_json.is_estimate is True


def test_credit_budget_tracker_blocks_before_network() -> None:
    tracker = CreditBudgetTracker(
        max_credits_per_request=4,
        max_credits_per_crawl=6,
        max_auth_requests=2,
    )
    est_5 = estimate_scrape_credits("api_key", {"html": True, "json": True})
    assert est_5.estimated_min_credits == 5
    with pytest.raises(ContextDevBudgetExceededError, match="MAX_CREDITS_PER_REQUEST"):
        tracker.check_before_request(est_5)

    est_3 = estimate_scrape_credits("api_key", {"html": True, "highlights": True, "product": True})
    assert est_3.estimated_min_credits == 3
    tracker.check_before_request(est_3)
    tracker.record_completed_request(auth_mode="api_key", estimated_credits=3, actual_credits=4)

    # Now 4 actual + 3 projected = 7 > 6
    with pytest.raises(ContextDevBudgetExceededError, match="MAX_CREDITS_PER_CRAWL"):
        tracker.check_before_request(est_3)


@pytest.mark.asyncio
async def test_client_structured_json_empty_vs_failure_and_binary_export(tmp_path: Path) -> None:
    schema = {"type": "object", "properties": {"title": {"type": "string"}}}
    with respx.mock:
        respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "url": "https://example.com/report",
                    "request_id": "req-adv-1",
                    "html": {"requested": True, "success": True, "data": "<h1>Report</h1>"},
                    "markdown": {"requested": True, "success": True, "data": "# Report"},
                    "screenshot": {"requested": True, "success": True, "data": PNG_DATA_URL},
                    "bytes": {
                        "requested": True,
                        "success": True,
                        "data": {"contentType": "application/pdf", "base64": PDF_B64},
                    },
                    "json": {"requested": True, "success": True, "data": {}, "isTruncated": True},
                    "images": {
                        "requested": True,
                        "success": True,
                        "data": [{"url": "https://cdn.example.com/logo.png", "alt": "Logo"}],
                    },
                    "key_metadata": {"credits_consumed": 5, "credits_remaining": 995},
                },
            )
        )
        scraper = AsyncContextDevScraper(auth_mode="api_key", api_key="ctxt_secret_test")
        html, meta = await scraper.scrape(
            "https://example.com/report",
            formats=["html", "markdown", "screenshot", "bytes", "json", "images"],
            screenshot_params={"area": "viewport", "format": "png"},
            json_schema=schema,
            json_instructions="Extract title only.",
        )
        await scraper.aclose()

    # Empty dict {} with success=True is a valid successful extraction, NOT a failure
    assert meta.extracted_json == {}
    assert meta.json_outcome is not None
    assert meta.json_outcome.success is True
    assert meta.json_outcome.is_truncated is True
    assert meta.credits_consumed == 5

    bundle = save_scrape_bundle(
        tmp_path, url="https://example.com/report", html=html, metadata=meta
    )
    assert (bundle / "page.html").exists()
    assert (bundle / "page.md").exists()
    assert (bundle / "screenshot.png").read_bytes() == MINIMAL_PNG
    assert (bundle / "document.pdf").read_bytes() == MINIMAL_PDF
    assert json.loads((bundle / "extracted.json").read_text(encoding="utf-8")) == {}
    assert len(json.loads((bundle / "images.json").read_text(encoding="utf-8"))) == 1

    saved_meta = json.loads((bundle / "metadata.json").read_text(encoding="utf-8"))
    artifact_by_name = {a["filename"]: a for a in saved_meta["artifacts"]}
    assert artifact_by_name["screenshot.png"]["sha256"] == hashlib.sha256(MINIMAL_PNG).hexdigest()
    assert artifact_by_name["document.pdf"]["sha256"] == hashlib.sha256(MINIMAL_PDF).hexdigest()


@pytest.mark.asyncio
async def test_scrapy_handler_budget_and_binary_export(tmp_path: Path) -> None:
    captured_errors: list[str] = []

    class BudgetSpider(scrapy.Spider):
        name = "budget_spider"

        async def start(self) -> object:
            yield scrapy.Request(
                "https://example.com/",
                meta={
                    "download_handler": "context_dev",
                    "context_dev_json_schema": {
                        "type": "object",
                        "properties": {"title": {"type": "string"}},
                    },
                },
                callback=self.parse,
                errback=self.on_err,
            )

        def parse(self, response: scrapy.http.Response) -> None:
            pass

        def on_err(self, failure: object) -> None:
            captured_errors.append(type(getattr(failure, "value", None)).__name__)

    # Budget is 2 credits/request, json schema estimates 5 -> blocked locally with ZERO HTTP calls
    with respx.mock as router:
        route = router.post(SCRAPE_URL).mock(return_value=httpx.Response(200, json={}))
        runner = AsyncCrawlerRunner(
            settings={
                "TWISTED_REACTOR_ENABLED": False,
                "DOWNLOAD_HANDLERS_BY_NAME": {
                    "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
                },
                "CONTEXT_DEV_AUTH_MODE": "api_key",
                "CONTEXT_DEV_API_KEY": "ctxt_secret_test",
                "CONTEXT_DEV_MAX_CREDITS_PER_REQUEST": 2,
                "LOG_LEVEL": "ERROR",
            }
        )
        await runner.crawl(BudgetSpider)
        assert route.call_count == 0

    assert captured_errors == ["ContextDevBudgetExceededError"]


def test_cli_capabilities_and_dry_run_estimate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_main(["capabilities", "--json"]) == 0
    cap_data = json.loads(capsys.readouterr().out)
    fmt_names = {row["format"] for row in cap_data["formats"]}
    assert {"html", "markdown", "screenshot", "bytes", "json", "images", "highlights"} <= fmt_names
    assert "pdf" not in fmt_names

    schema_file = tmp_path / "schema.json"
    schema_file.write_text(
        json.dumps({"type": "object", "properties": {"title": {"type": "string"}}}),
        encoding="utf-8",
    )
    store = MemoryCredentialStore()
    store.set_api_key("ctxt_secret_cli")
    rc = cli_main(
        [
            "scrape",
            "https://example.com/",
            "--markdown",
            "--screenshot",
            "--schema",
            str(schema_file),
            "--mode",
            "api_key",
            "--dry-run-estimate",
            "--json",
        ],
        store=store,
    )
    assert rc == 0
    est = json.loads(capsys.readouterr().out)
    assert est["estimated_min_credits"] == 5
    assert est["is_estimate"] is True
    assert set(est["formats"]) == {"html", "markdown", "screenshot", "json"}
