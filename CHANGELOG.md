# Changelog

## [0.1.1] - 2026-12-07
### Fixed
- Replace deprecated `scrapy.utils.reactor.is_asyncio_reactor_installed()` with `is_asyncio_available()` in `ContextDevDownloadHandler`, eliminating `ScrapyDeprecationWarning` under `CrawlerProcess` / `scrapy crawl` on Scrapy 2.20+.
- Show an actionable authentication hint (`scrapy-context auth login` or `CONTEXT_DEV_API_KEY`) in `scrapy-context test` when Context.dev returns `KEYLESS_UNAVAILABLE`, `KEYLESS_LIMIT_REACHED`, or `KEYLESS_OPTION_REQUIRES_KEY`.

### Documentation
- Added a 3-line `settings.py` + `scrapy crawl` quickstart alongside the standalone `AsyncCrawlerRunner` example in `README.md` and `README.fr.md`.
- Documented the Scrapy 2.20 `TWISTED_REACTOR_ENABLED` placement gotcha, Markdown extraction example (`context_dev_include_markdown` + `ContextDevMetadata`), and VPN/anti-abuse keyless availability note.

## [0.1.0] - 2026-12-07
### Added
- `ContextDevDownloadHandler` for Scrapy 2.20+ (`DOWNLOAD_HANDLERS_BY_NAME` opt-in).
- Pure asyncio (`TWISTED_REACTOR_ENABLED=False` + `AsyncCrawlerRunner`) and `AsyncioSelectorReactor` support, with explicit `ContextDevConfigurationError` on incompatible reactors.
- Four explicit auth modes: `anonymous` (keyless, env-isolated), `api_key`, `oauth` (PKCE S256 public CLI flow with rotating refresh tokens and cross-platform file locking), and `auto` (deterministic resolution, no silent fallback on 401/402).
- `scrapy-context` CLI (`auth login/logout/status/set-key/remove-key/doctor`, `usage`, `test`, `--json`, `NO_COLOR`) and optional `[auth]` keyring extra.
- Rate-limit-aware retry handling (`KEYLESS_LIMIT_REACHED`, `Retry-After > 60s`, `x-should-retry` precedence, `ConcurrencyErrorData`).
- Client-side URL/SSRF hygiene (`validate_target_url`), `DOWNLOAD_MAXSIZE` enforcement, strict GET-only validation, and Scrapy stats observability.
