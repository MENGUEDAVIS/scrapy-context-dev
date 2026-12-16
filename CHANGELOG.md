# Changelog

## [Unreleased]

## [0.2.3] - 2026-12-16
### Changed
- Keep quota errors separate from empty results in the example spiders and quickstart.
- Verify HTML and Markdown parsing when Context.dev includes inactive Changes and Network fields. Both formats remain outside the handler’s supported outputs.
- Refresh installation guidance, package metadata and English and French documentation.

### Added
- Offline fixtures for the zero-match comparison: `tests/fixtures/rendered_zero_matches.html` (a rendered page with no `.quote` matches) and `tests/fixtures/keyless_limit_reached.json`.
- `test_zero_matches_reach_parse_keyless_limit_reaches_errback`: a successful empty catalog reaches `parse` with `quotes == 0`, while `429 KEYLESS_LIMIT_REACHED` reaches the errback once and is not counted as that empty result.

### Changed
- `examples/keyless_spider.py`, `examples/js_spa_export_spider.py`, and the README quickstart now attach an errback that reports `KEYLESS_LIMIT_REACHED` as a quota failure.

## [0.2.2] - 2026-12-07
### Fixed
- Gracefully translate OS keyring lock/access errors (`keyring.errors.KeyringError` / `KeyringLocked`, e.g. macOS Keychain `-128`) into `CredentialStorageUnavailableError` instead of raw tracebacks.
- `scrapy-context doctor` and `scrapy-context auth status` now report `keyring_locked: true` cleanly with an actionable hint when the OS keychain is locked or denies access.

## [0.2.1] - 2026-12-07
### Security
- **Eliminated concurrent budget TOCTOU race:** `CreditBudgetTracker` now reserves in-flight credits and authenticated request slots synchronously before awaiting network I/O (`reserve_before_request`, `settle_reservation`, `release_reservation`).
- **Enforced HTTPS and disabled redirects for credentialed clients:** `validate_service_url()` rejects non-HTTPS API/OAuth URLs (outside loopback test hosts) and `follow_redirects=False` is explicitly locked on all internal `httpx` clients.
- **Non-blocking async OAuth refresh lock:** replaced blocking `time.sleep` + `threading.Lock` across `await` with `async_cross_process_refresh_lock()` in `OAuthTokenManager`.
- **Hardened SSRF URL guard:** `validate_target_url()` now detects and rejects non-canonical IPv4 encodings (decimal `2130706433`, hex `0x7f000001`, octal `0177.0.0.1`, shorthand `127.1`) and IPv4-mapped IPv6 addresses (`::ffff:127.0.0.1`).
- **OAuth loopback DNS-rebinding & socket timeout hardening:** loopback server verifies exact `Host` header (`127.0.0.1:<port>`) and enforces a 5s socket timeout.
- **Stricter keyring validation:** `_is_backend_secure()` whitelists OS-native encrypted backends and checks the highest-priority child of `ChainerBackend`.
- **Memory DoS guard before JSON parsing:** enforces `DEFAULT_MAX_JSON_PAYLOAD_BYTES` (80 MiB) before `response.json()`.
- **Neutralized active SVG export:** `image/svg+xml` bytes payloads are saved as `.bin` instead of executable `.svg`.

### Added
- `scrapy-context doctor` now reports OpenSSL version, TLS 1.3 availability, and hybrid post-quantum KEM (`X25519MLKEM768` / OpenSSL >= 3.5) support.

## [0.2.0] - 2026-12-07
### Added
- Official `/v1/web/scrape` capability catalog (`SCRAPE_CAPABILITIES`, `normalize_formats`, `scrapy-context capabilities [--json]`) aligned with Context.dev OpenAPI 3.1.0 (9 formats: `html`, `markdown`, `screenshot`, `bytes`, `json`, `images`, `highlights`, `parse`, `product`).
- Secure binary artifact pipeline (`artifacts.py`, `decode_screenshot_data_url`, `decode_bytes_payload`) with strict MIME whitelist, magic-byte validation (`PNG`/`JPEG`/`WebP`/`PDF`), bounded base64 decoding (`CONTEXT_DEV_MAX_ARTIFACT_BYTES`, default 25 MiB), atomic writes (`os.replace`), anti-symlink/anti-traversal guards, and SHA-256 checksums in `metadata.json`.
- Structured JSON extraction (`meta["context_dev_json_schema"]`, `meta["context_dev_json_instructions"]`, `--schema`, `--instructions`) with pre-flight 50 KB top-level object validation (`validate_json_schema`) and `FormatOutcome` distinguishing successful empty `{}` results from extraction failures or truncation (`is_truncated`).
- Explicit client-side credit budget controls (`CreditBudgetTracker`, `estimate_scrape_credits`, `ContextDevBudgetExceededError`, `CONTEXT_DEV_MAX_CREDITS_PER_REQUEST`, `CONTEXT_DEV_MAX_CREDITS_PER_CRAWL`, `CONTEXT_DEV_MAX_AUTH_REQUESTS`, `CONTEXT_DEV_WARN_ON_PAID_FORMATS`, and CLI `--max-credits` / `--dry-run-estimate`).
- Extended CLI `scrapy-context scrape` flags (`--formats`, `--screenshot`, `--screenshot-full-page`, `--screenshot-format`, `--images`, `--bytes`, `--schema`, `--instructions`, `--highlights-query`, `--max-credits`, `--dry-run-estimate`) and `examples/advanced_extraction_spider.py`.

## [0.1.1] - 2026-12-07
### Added
- Opt-in structured folder export (`CONTEXT_DEV_SAVE_DIR` setting, `meta["context_dev_save_dir"]`, `save_scrape_bundle()`, and `response.meta["context_dev_saved_path"]`) writing `<dir>/<domain>/<timestamp>_<slug>/{page.html, page.md, metadata.json, extra_formats.json}`.
- New CLI command `scrapy-context scrape <url> --out ./scraped [--markdown] [--mode ...] [--json]`.
- `ContextDevMetadata.extra_formats` to expose additional `/v1/web/scrape` format outputs requested via `context_dev_options`.
- Runnable live JS SPA comparison & export example (`examples/js_spa_export_spider.py`).

### Fixed
- Replace deprecated `scrapy.utils.reactor.is_asyncio_reactor_installed()` with `scrapy.utils.asyncio.is_asyncio_available()` in `ContextDevDownloadHandler`, eliminating `ScrapyDeprecationWarning` under `CrawlerProcess` / `scrapy crawl` on Scrapy 2.20+.
- Show an actionable authentication hint (`scrapy-context auth login` or `CONTEXT_DEV_API_KEY`) in `scrapy-context test` and `scrapy-context scrape` when Context.dev returns `KEYLESS_UNAVAILABLE`, `KEYLESS_LIMIT_REACHED`, or `KEYLESS_OPTION_REQUIRES_KEY`.
- Dynamic `User-Agent` header version sourced from installed package metadata.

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
