# Scrapy Settings, `request.meta` & Stats Reference

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


## 1. Scrapy Settings

| Setting | Type | Default | Description |
|---|---|---|---|
| `DOWNLOAD_HANDLERS_BY_NAME` | `dict` | `{}` | Register `"context_dev": "scrapy_context_dev.ContextDevDownloadHandler"` for per-request opt-in. |
| `TWISTED_REACTOR_ENABLED` | `bool` | `True` | Set to `False` for Scrapy 2.20+ pure `asyncio` (`AsyncCrawlerRunner`), or keep `True` with `AsyncioSelectorReactor`. |
| `CONTEXT_DEV_AUTH_MODE` | `str` | `"anonymous"` | One of `"anonymous"`, `"api_key"`, `"oauth"`, `"auto"`. |
| `CONTEXT_DEV_API_KEY` | `str \| None` | `None` | Explicit API key (overrides `CONTEXT_DEV_API_KEY` env var in `api_key`/`auto` modes; ignored in `anonymous`). |
| `CONTEXT_DEV_BASE_URL` | `str` | `"https://api.context.dev/v1"` | Context.dev API base URL. |
| `CONTEXT_DEV_TIMEOUT` | `float` | `120.0` | Default request timeout in seconds. |
| `CONTEXT_DEV_MAX_RETRIES` | `int` | `2` | Bounded automatic retries for transient `5xx`/`408`/`409` and short-wait `429` (`Retry-After <= 60s`). |
| `CONTEXT_DEV_INCLUDE_MARKDOWN` | `bool` | `False` | Also request Markdown alongside rendered HTML (`meta.markdown`). |
| `CONTEXT_DEV_MAIN_CONTENT_ONLY` | `bool \| None` | `None` | Forward `sharedParams.mainContentOnly` to Context.dev. |
| `CONTEXT_DEV_BLOCK_PRIVATE_URLS` | `bool` | `True` | Client-side SSRF hygiene blocking `localhost`, `.local`, loopback, link-local, and private IPv4/IPv6 targets. |
| `CONTEXT_DEV_SAVE_DIR` | `str \| None` | `None` | Opt-in base directory to automatically save `<dir>/<domain>/<timestamp>_<slug>/` with SHA-256 manifest. Disabled by default. |
| `CONTEXT_DEV_FORMATS` | `list \| dict \| None` | `None` | Default `/v1/web/scrape` formats (e.g., `["html", "markdown", "screenshot"]`). |
| `CONTEXT_DEV_MAX_ARTIFACT_BYTES` | `int` | `26214400` | Maximum decoded size per binary artifact (default 25 MiB). |
| `CONTEXT_DEV_MAX_CREDITS_PER_REQUEST` | `int \| None` | `None` | Pre-flight client-side credit ceiling per authenticated request (`ContextDevBudgetExceededError`). |
| `CONTEXT_DEV_MAX_CREDITS_PER_CRAWL` | `int \| None` | `None` | Client-side credit ceiling across an entire crawl (actual + projected). |
| `CONTEXT_DEV_MAX_AUTH_REQUESTS` | `int \| None` | `None` | Hard cap on authenticated requests per crawl. |
| `CONTEXT_DEV_WARN_ON_PAID_FORMATS` | `bool` | `True` | Emit a warning log when paid format modifiers (`json` +4, `highlights` +1, `product` +1) are enabled. |
| `DOWNLOAD_MAXSIZE` | `int` | `1073741824` | Standard Scrapy memory guard; raises `ContextDevResponseTooLargeError` if rendered HTML exceeds limit. |

## 2. Per-Request `request.meta` Keys

| Key | Direction | Description |
|---|---|---|
| `download_handler` | Input | Set to `"context_dev"` to route this request through `ContextDevDownloadHandler`. |
| `context_dev_include_markdown` | Input | Override `CONTEXT_DEV_INCLUDE_MARKDOWN` for this request. |
| `context_dev_main_content_only` | Input | Override `CONTEXT_DEV_MAIN_CONTENT_ONLY` for this request. |
| `context_dev_formats` | Input | List or dict of `/v1/web/scrape` formats for this request (`html`, `markdown`, `screenshot`, `bytes`, `json`, `images`, `highlights`, `parse`, `product`). |
| `context_dev_screenshot_params` | Input | Dict forwarded to `screenshotParams` (`area`: `viewport`/`fullPage`/`{"selector": ...}`, `format`: `png`/`jpeg`/`webp`). |
| `context_dev_json_schema` | Input | Top-level object JSON Schema (`<= 50 KB`) for AI JSON extraction (`+4` credits on success). |
| `context_dev_json_instructions` | Input | Optional string guidance for `context_dev_json_schema`. |
| `context_dev_highlights_query` | Input | Query string for Markdown excerpt extraction (`+1` credit when `>= 1` passage returned). |
| `context_dev_options` | Input | Dict of additional Context.dev `/v1/web/scrape` JSON parameters (pass-through). |
| `context_dev_save_dir` | Input | Override `CONTEXT_DEV_SAVE_DIR` for this request to save a structured bundle on disk. |
| `download_timeout` / `download_maxsize` | Input | Standard Scrapy per-request timeout / size limit overrides. |
| `context_dev_response` | Output | `ContextDevMetadata` dataclass attached on every successful `HtmlResponse`. |
| `context_dev_saved_path` | Output | String path of the created bundle folder when `CONTEXT_DEV_SAVE_DIR` / `context_dev_save_dir` is enabled. |

## 3. Reading `ContextDevMetadata` & Markdown

Every successful `HtmlResponse` returned by `ContextDevDownloadHandler` attaches a typed `ContextDevMetadata` object at `response.meta["context_dev_response"]`:

```python
def parse(self, response):
    meta = response.meta["context_dev_response"]
    yield {
        "title": response.css("title::text").get(),
        "markdown": meta.markdown,                  # populated when context_dev_include_markdown=True
        "auth_mode": meta.auth_mode_used,           # "anonymous" | "api_key" | "oauth"
        "request_id": meta.request_id,
        "credits_used": meta.credits_consumed,      # None in anonymous mode
        "quota_remaining": meta.rate_limit.remaining,
    }
```

> **Scrapy 2.20 Gotcha (`TWISTED_REACTOR_ENABLED`):** When using `AsyncCrawlerRunner` in pure-asyncio mode, pass `"TWISTED_REACTOR_ENABLED": False` in `AsyncCrawlerRunner(settings=...)` or your project's `settings.py` — **not** only in `Spider.custom_settings` (Scrapy checks the reactor before applying spider-level settings).

## 4. Scrapy Stats Counters
- `context_dev/requests`, `context_dev/<mode>_requests`
- `context_dev/success`, `context_dev/errors`, `context_dev/saved_bundles`
- `context_dev/retries`
- `context_dev/credits_used` (never double-counted)
- `context_dev/rate_limit_remaining`
- `context_dev/api_errors/<status>`, `context_dev/error_codes/<code>`, `context_dev/target_errors`, `context_dev/target_error_codes/<code>`

`context_dev/success` increments only after a rendered response is returned to `parse`. `KEYLESS_LIMIT_REACHED` increments `context_dev/errors` and `context_dev/error_codes/KEYLESS_LIMIT_REACHED` instead.

## 5. Empty extraction vs quota failure
Pass `errback` on every Context.dev request. `parse` means the HTML render succeeded. Zero selector matches inside that callback are a real empty catalog. `KEYLESS_LIMIT_REACHED` never arrives there: the handler raises `ContextDevAPIError` and Scrapy calls `errback`. The offline contract is `tests/fixtures/rendered_zero_matches.html` plus `tests/fixtures/keyless_limit_reached.json`.
