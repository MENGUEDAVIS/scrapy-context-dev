# Troubleshooting Guide

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


## `KEYLESS_UNAVAILABLE` or `KEYLESS_LIMIT_REACHED`
Context.dev applies IP, VPN/proxy (such as Cloudflare WARP), and daily quota limits to anonymous keyless calls.

`KEYLESS_LIMIT_REACHED` is an API failure. The download handler raises `ContextDevAPIError` and Scrapy calls your `errback`. It does not call `parse` with an empty `HtmlResponse`. A page that really rendered with zero selector matches still calls `parse` and can legitimately report `0`.

Wire the errback on every keyless request (`examples/keyless_spider.py`):

```python
from scrapy_context_dev import ContextDevAPIError

def on_error(self, failure):
    exc = failure.value
    if isinstance(exc, ContextDevAPIError) and exc.error_code == "KEYLESS_LIMIT_REACHED":
        self.logger.error(
            "KEYLESS_LIMIT_REACHED for %s (request_id=%s). Not an empty page.",
            failure.request.url,
            exc.request_id,
        )
        return
    self.logger.error("Request failed: %s", exc)
```

- **Fix:** Disable VPN/WARP for keyless testing, or switch to your own account in 10 seconds with `scrapy-context auth login` (`[auth]`) or `export CONTEXT_DEV_API_KEY=...`.
- **CLI:** `scrapy-context test` and `scrapy-context scrape` print the error code and exit `1`. They do not write an empty scrape bundle for this failure.

## `RuntimeError: We expected a Twisted reactor to be installed`
In Scrapy 2.20 pure-asyncio mode, `"TWISTED_REACTOR_ENABLED": False` must be set in `settings.py` or `AsyncCrawlerRunner(settings=...)` — **not** only inside `Spider.custom_settings`.

## `ContextDevBudgetExceededError`
Your pre-flight estimated cost or cumulative crawl credits reached `CONTEXT_DEV_MAX_CREDITS_PER_REQUEST`, `CONTEXT_DEV_MAX_CREDITS_PER_CRAWL`, or `CONTEXT_DEV_MAX_AUTH_REQUESTS`.
- Use `scrapy-context scrape ... --dry-run-estimate` to inspect the estimated cost before running.

## `ContextDevConfigurationError` on JSON Schema
Context.dev `jsonParams.schema` requires a JSON-serializable top-level object (`"type": "object"`) under 50 KB. Wrap arrays inside a top-level object property.

## `ContextDevArtifactError`
A binary artifact (`screenshot` or `bytes`) failed MIME whitelist, magic-byte signature (`PNG`/`JPEG`/`WebP`/`PDF`), `CONTEXT_DEV_MAX_ARTIFACT_BYTES`, or anti-symlink filesystem checks.
