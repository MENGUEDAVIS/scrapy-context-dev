# Migration Guide (v0.1.x → v0.2.0)

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


`scrapy-context-dev v0.2.0` is **100% backward compatible** with existing `v0.1.0` and `v0.1.1` spiders.

## What stays unchanged
- `DOWNLOAD_HANDLERS_BY_NAME = {"context_dev": "scrapy_context_dev.ContextDevDownloadHandler"}`
- `meta={"download_handler": "context_dev"}` and `CONTEXT_DEV_AUTH_MODE = "anonymous"` default
- `response.meta["context_dev_response"]` (`ContextDevMetadata`) and `CONTEXT_DEV_SAVE_DIR`
- Optional `[auth]` dependency remains optional

## What is new in v0.2.0 (opt-in)
- **Binary artifacts** (`screenshot`, `bytes`): validated via MIME + magic bytes, bounded by `CONTEXT_DEV_MAX_ARTIFACT_BYTES` (25 MiB default), atomically written with SHA-256 checksums in `metadata.json`.
- **Structured JSON extraction**: pass `meta["context_dev_json_schema"]` (validated locally <= 50 KB before any API call) and read `meta.extracted_json` + `meta.json_outcome` (distinguishes successful `{}` from failure or truncation).
- **Credit budget controls**: configure `CONTEXT_DEV_MAX_CREDITS_PER_REQUEST`, `CONTEXT_DEV_MAX_CREDITS_PER_CRAWL`, or `CONTEXT_DEV_MAX_AUTH_REQUESTS` to fail fast with `ContextDevBudgetExceededError`.
- **CLI**: `scrapy-context capabilities` and extended `scrapy-context scrape` (`--formats`, `--screenshot`, `--bytes`, `--images`, `--schema`, `--max-credits`, `--dry-run-estimate`).
