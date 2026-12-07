# Troubleshooting Guide

## `KEYLESS_UNAVAILABLE` or `KEYLESS_LIMIT_REACHED`
Context.dev applies IP, VPN/proxy (such as Cloudflare WARP), and daily quota limits to anonymous keyless calls.
- **Fix:** Disable VPN/WARP for keyless testing, or switch to your own account in 10 seconds with `scrapy-context auth login` (`[auth]`) or `export CONTEXT_DEV_API_KEY=...`.

## `RuntimeError: We expected a Twisted reactor to be installed`
In Scrapy 2.20 pure-asyncio mode, `"TWISTED_REACTOR_ENABLED": False` must be set in `settings.py` or `AsyncCrawlerRunner(settings=...)` — **not** only inside `Spider.custom_settings`.

## `ContextDevBudgetExceededError`
Your pre-flight estimated cost or cumulative crawl credits reached `CONTEXT_DEV_MAX_CREDITS_PER_REQUEST`, `CONTEXT_DEV_MAX_CREDITS_PER_CRAWL`, or `CONTEXT_DEV_MAX_AUTH_REQUESTS`.
- Use `scrapy-context scrape ... --dry-run-estimate` to inspect the estimated cost before running.

## `ContextDevConfigurationError` on JSON Schema
Context.dev `jsonParams.schema` requires a JSON-serializable top-level object (`"type": "object"`) under 50 KB. Wrap arrays inside a top-level object property.

## `ContextDevArtifactError`
A binary artifact (`screenshot` or `bytes`) failed MIME whitelist, magic-byte signature (`PNG`/`JPEG`/`WebP`/`PDF`), `CONTEXT_DEV_MAX_ARTIFACT_BYTES`, or anti-symlink filesystem checks.
