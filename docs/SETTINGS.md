# Scrapy Settings, `request.meta` & Stats Reference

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
| `DOWNLOAD_MAXSIZE` | `int` | `1073741824` | Standard Scrapy memory guard; raises `ContextDevResponseTooLargeError` if rendered HTML exceeds limit. |

## 2. Per-Request `request.meta` Keys

| Key | Direction | Description |
|---|---|---|
| `download_handler` | Input | Set to `"context_dev"` to route this request through `ContextDevDownloadHandler`. |
| `context_dev_include_markdown` | Input | Override `CONTEXT_DEV_INCLUDE_MARKDOWN` for this request. |
| `context_dev_main_content_only` | Input | Override `CONTEXT_DEV_MAIN_CONTENT_ONLY` for this request. |
| `context_dev_options` | Input | Dict of additional Context.dev `/v1/web/scrape` JSON parameters (e.g., `{"formats": {"screenshot": True}}`). |
| `download_timeout` / `download_maxsize` | Input | Standard Scrapy per-request timeout / size limit overrides. |
| `context_dev_response` | Output | `ContextDevMetadata` dataclass attached on every successful `HtmlResponse`. |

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
- `context_dev/success`, `context_dev/errors`
- `context_dev/retries`
- `context_dev/credits_used` (never double-counted)
- `context_dev/rate_limit_remaining`
- `context_dev/api_errors/<status>`, `context_dev/error_codes/<code>`, `context_dev/target_errors`, `context_dev/target_error_codes/<code>`
