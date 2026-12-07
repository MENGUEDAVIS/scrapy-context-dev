# Changelog

## [0.1.0] - Unreleased
### Added
- `ContextDevDownloadHandler` for Scrapy 2.20+ (`DOWNLOAD_HANDLERS_BY_NAME` opt-in).
- Pure asyncio (`TWISTED_REACTOR_ENABLED=False` + `AsyncCrawlerRunner`) and `AsyncioSelectorReactor` support, with explicit `ContextDevConfigurationError` on incompatible reactors.
- Three explicit auth modes: `anonymous` (keyless, env-isolated), `api_key`, and `auto` (no silent fallback on 401/402).
- Rate-limit-aware retry handling (`KEYLESS_LIMIT_REACHED`, `Retry-After > 60s`, `x-should-retry` precedence, `ConcurrencyErrorData`).
- Client-side URL/SSRF hygiene (`validate_target_url`), `DOWNLOAD_MAXSIZE` enforcement, strict GET-only validation, and Scrapy stats observability.
