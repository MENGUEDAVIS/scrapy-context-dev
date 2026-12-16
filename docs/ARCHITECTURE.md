# Architecture, HTTP Semantics & Benchmark

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


## 1. Request Flow

The handler posts directly to `/v1/web/scrape` with HTTPX. It does not depend on
the Context.dev Python SDK. As of [December 16, 2026](https://docs.context.dev/changelog),
the API can return `changes` and `network` even when neither was requested.
Check `requested` before using entries in `metadata.extra_formats`. The handler
rejects both names in `formats` and has no credit estimates for them. It reads Markdown
from `markdown.data` without exposing `markdown.source` separately.

```mermaid
flowchart LR
    Spider["Scrapy 2.20+ Spider"] -->|"meta={'download_handler': 'context_dev'}"| Handler["ContextDevDownloadHandler"]
    Spider -->|"Default request (no meta)"| Native["Native Scrapy HTTP Handler"]
    Handler --> Guard["URL / Method / SSRF Guard"]
    Guard --> Client["AsyncContextDevScraper (httpx)"]
    Client -->|"anonymous / api_key / oauth"| API["Context.dev /v1/web/scrape"]
    Client -.->|"OAuth refresh (cross-process lock)"| Keyring["OS Keyring (Keychain / Locker / SecretService)"]
    API -->|"Rendered HTML + metadata"| Handler
    Handler -->|"HtmlResponse + ContextDevMetadata"| Spider
```

## 2. Honest HTTP Semantics
- **GET-only:** Non-`GET` methods and non-empty request bodies raise `ContextDevUnsupportedRequestError`.
- **Synthetic status:** Context.dev `/v1/web/scrape` does not expose raw target HTTP response headers or status codes. Successful HTML extractions return `HtmlResponse(status=200)` with `meta.status_is_synthetic = True`, `meta.target_status_code = None`, and flag `context_dev_synthetic_status`.
- **Honest target failures:** When Context.dev returns HTTP 200 with `html.success == false` (e.g., `WEBSITE_NOT_FOUND`, `WEBSITE_BLOCKED`), the handler raises `ContextDevTargetError` instead of returning an empty `200 OK` page.
- **Quota is not an empty page:** `429 KEYLESS_LIMIT_REACHED` raises `ContextDevAPIError` before any `HtmlResponse` is built, so the spider `errback` runs and `parse` does not. A rendered page with zero selector matches is a successful callback and an empty extraction. Offline fixtures `tests/fixtures/rendered_zero_matches.html` and `tests/fixtures/keyless_limit_reached.json` lock that split in `test_zero_matches_reach_parse_keyless_limit_reaches_errback`.
- **No cookie/secret forwarding:** Scrapy `Cookie`, `Authorization`, and `Proxy-Authorization` headers are never forwarded to Context.dev.

## 3. Reproducible Benchmark (Static HTML — Honest Trade-Offs)
Measured with Scrapy `2.20.0` (`TWISTED_REACTOR_ENABLED=False`, `CONCURRENT_REQUESTS=1`, keyless mode):

| Target | Scrapy Native | `scrapy-context-dev` (keyless) | Selectors & Links |
|---|---:|---:|---|
| `https://example.com/` | **1588 ms** (577 B) | 3132 ms (2373 B, cache hit) | `Example Domain` |
| `https://httpbin.org/html` | **3124 ms** (3741 B) | 3590 ms (3741 B, cache hit) | Identical |
| `https://www.iana.org/domains/reserved` | **3951 ms** (8425 B) | 4962 ms (8846 B, cache miss) | 60/60 links identical |

**Takeaway:** Keep native Scrapy for fast static HTML; selectively opt in (`meta={"download_handler": "context_dev"}`) when you need remote browser rendering or LLM-ready Markdown without managing local Playwright/Chromium binaries.
