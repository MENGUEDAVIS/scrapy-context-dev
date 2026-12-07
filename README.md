# scrapy-context-dev

Independent, opt-in **Scrapy 2.20+** Download Handler for [Context.dev](https://www.context.dev/) (`/v1/web/scrape`), supporting **keyless (zero-account)** onboarding and seamless transition to authenticated API keys.

> **Disclaimer & Transparency:** `scrapy-context-dev` is an **independent community package** developed as part of the Web Intelligence Lab initiative. It is **not** officially maintained by Context.dev or the Scrapy core team. The maintainer (Jerry Davis NDJANA MENGUE) is a Context.dev ambassador; this package is built independently with strict technical neutrality.  
> **Documentation française :** voir [docs/fr/GUIDE.md](docs/fr/GUIDE.md).

---

## 1. Installation

Requires **Python 3.11+** and **Scrapy 2.20+**:

```bash
pip install scrapy-context-dev
```

## 2. Minimal Configuration (Opt-In Only)

Register the handler via Scrapy 2.20's `DOWNLOAD_HANDLERS_BY_NAME` so default Scrapy HTTP requests remain untouched:

```python
DOWNLOAD_HANDLERS_BY_NAME = {
    "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
}
CONTEXT_DEV_AUTH_MODE = "anonymous"  # "anonymous" | "api_key" | "auto"
```

## 3. Quickstart Without an Account (Keyless) & CSS/XPath

```python
import scrapy

class ExampleKeylessSpider(scrapy.Spider):
    name = "example_keyless"
    custom_settings = {
        "TWISTED_REACTOR_ENABLED": False,  # or AsyncioSelectorReactor (default in Scrapy 2.20)
        "DOWNLOAD_HANDLERS_BY_NAME": {
            "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
        },
        "CONTEXT_DEV_AUTH_MODE": "anonymous",
    }

    async def start(self):
        yield scrapy.Request(
            "https://example.com",
            meta={"download_handler": "context_dev"},
        )

    def parse(self, response):
        meta = response.meta["context_dev_response"]
        yield {
            "url": response.url,
            "title": response.css("title::text").get(),
            "first_link": response.urljoin(response.css("a::attr(href)").get() or ""),
            "request_id": meta.request_id,
            "remaining_quota": meta.rate_limit.remaining,
        }
```

## 4. Mixing Native Scrapy and Context.dev in One Spider

Only requests carrying `meta={"download_handler": "context_dev"}` go through Context.dev. All other requests use Scrapy's native HTTP downloader unchanged (see `examples/mixed_native_and_context_spider.py`).

## 5. Asyncio & Twisted Compatibility

`scrapy-context-dev` works in both official Scrapy 2.20 asyncio modes:
- **Pure asyncio (no Twisted reactor):** `TWISTED_REACTOR_ENABLED = False` with `AsyncCrawlerRunner` / `AsyncCrawlerProcess`.
- **Twisted asyncio reactor (default in Scrapy 2.20):** `TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"`.

Incompatible Twisted reactors raise an explicit `ContextDevConfigurationError`; this package never mutates global reactor state.

## 6. Authentication Modes, CLI (`scrapy-context`) & Seamless Transition

| Mode | Behavior |
|---|---|
| `"anonymous"` *(default)* | Never reads `CONTEXT_DEV_API_KEY` or OS keyring; sends no `Authorization` header. Basic HTML/Markdown options, rate-limited, never billed. |
| `"api_key"` | Uses explicit `api_key`, `CONTEXT_DEV_API_KEY`, or key stored via `scrapy-context auth set-key`. Never falls back to anonymous on `401`/`402`. |
| `"oauth"` | Uses an explicitly authorized OAuth 2.0 PKCE session (`pip install 'scrapy-context-dev[auth]'` + `scrapy-context auth login`). Auto-refreshes rotating tokens atomically; raises `ContextDevReauthRequiredError` if revoked (never opens a browser during a spider). |
| `"auto"` | Deterministic order: explicit `api_key` → `CONTEXT_DEV_API_KEY` → stored API key → stored OAuth session → `anonymous`. Never falls back after an authenticated error. |

**CLI Commands (`scrapy-context`):**
- `scrapy-context auth login [--client-id <ctxt_app_...>] [--scope data:execute] [--no-browser]`
- `scrapy-context auth logout` / `status` / `set-key` (hidden prompt) / `remove-key` / `doctor`
- `scrapy-context usage` / `scrapy-context test --mode anonymous`

To upgrade from keyless to a free Context.dev account (see [Context.dev pricing & credits](https://docs.context.dev/account/credits.md)), authenticate via CLI or set `CONTEXT_DEV_API_KEY` and switch `CONTEXT_DEV_AUTH_MODE` — no spider parsing code changes required.

## 7. Response Metadata, Quotas, Retries & Stats

Every successful response attaches a `ContextDevMetadata` object at `response.meta["context_dev_response"]`:
- `request_id`, `final_url`, `auth_mode_used`, `cache_status`, `cache_age_ms`
- `rate_limit` (`limit`, `remaining`, `reset_at`, `retry_after_seconds`, `mode`, `credits_used`)
- `provider_status_code`, `target_status_code` (`None`), `status_is_synthetic` (`True`), `html_fidelity` (`"rendered_by_context_dev"`)
- `markdown` (when `CONTEXT_DEV_INCLUDE_MARKDOWN=True`), `page_metadata`, `retries_taken`

**Retries (`CONTEXT_DEV_MAX_RETRIES`, default `2`):**
- Obeys `x-should-retry: true|false` first.
- Never retries `429 KEYLESS_LIMIT_REACHED`, `429` with `Retry-After > 60s`, `401`, `402`, or `403`.
- Retries transient `5xx`, `408`, `409`, and short-wait `429` (`Retry-After <= 60s`).
- Does not double-retry through Scrapy's `RetryMiddleware` (`ContextDevAPIError` / `ContextDevTargetError` route directly to errbacks).

**Scrapy Stats:** `context_dev/requests`, `context_dev/success`, `context_dev/errors`, `context_dev/retries`, `context_dev/credits_used`, `context_dev/rate_limit_remaining`.

## 8. HTTP Limitations, Security & Privacy

- **GET-only:** Non-GET methods (`POST`, `HEAD`, etc.) and non-empty request bodies raise `ContextDevUnsupportedRequestError`.
- **Synthetic status & headers:** Context.dev `/v1/web/scrape` does not expose raw target HTTP headers or status codes. `HtmlResponse.status` is a synthetic `200` (`status_is_synthetic=True`, flag `context_dev_synthetic_status`). Failed target extractions (`html.success == false`) raise `ContextDevTargetError`.
- **Privacy & SSRF hygiene:** Scrapy `Cookie`, `Authorization`, and `Proxy-Authorization` headers are **never** forwarded to Context.dev. Non-HTTP(S) schemes, URLs with embedded credentials, and local/private IPs are blocked client-side by default (`CONTEXT_DEV_BLOCK_PRIVATE_URLS=True`). Note that remote DNS resolution and redirects happen inside Context.dev's infrastructure.
- **Memory guard:** Honors `DOWNLOAD_MAXSIZE` (`ContextDevResponseTooLargeError`).

## 9. Troubleshooting & Maintenance

- **`ContextDevConfigurationError`**: Enable `AsyncioSelectorReactor` or `TWISTED_REACTOR_ENABLED = False`.
- **`ContextDevAPIError` (401 `KEYLESS_OPTION_REQUIRES_KEY` / 429 `KEYLESS_LIMIT_REACHED`)**: Inspect `exc.signup_url` and `exc.request_id`; configure an API key.
- See [SECURITY.md](SECURITY.md), [CONTRIBUTING.md](CONTRIBUTING.md), and [CHANGELOG.md](CHANGELOG.md).
