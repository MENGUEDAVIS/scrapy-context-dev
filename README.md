# scrapy-context-dev

<p align="center">
  <img src="https://raw.githubusercontent.com/MENGUEDAVIS/scrapy-context-dev/main/docs/assets/banner.svg" alt="scrapy-context-dev — Keyless & OAuth Web Extraction for Scrapy 2.20+" width="100%" />
</p>

<p align="center">
  <img src="https://img.shields.io/pypi/v/scrapy-context-dev?color=2563EB&logo=pypi&logoColor=white" alt="PyPI version" />
  <a href="https://github.com/MENGUEDAVIS/scrapy-context-dev/actions/workflows/ci.yml">
    <img src="https://github.com/MENGUEDAVIS/scrapy-context-dev/actions/workflows/ci.yml/badge.svg" alt="CI" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-2563EB?logo=python&logoColor=white" alt="Python 3.11–3.14" />
  <img src="https://img.shields.io/badge/Scrapy-2.20%2B-0EA5E9" alt="Scrapy 2.20+" />
  <img src="https://img.shields.io/badge/License-Apache--2.0-0F172A" alt="License Apache-2.0" />
</p>

<p align="center">
  <strong>JavaScript rendering, structured web extraction, and progressive authentication for Scrapy.</strong>
</p>

Modern websites often load their useful content through JavaScript, so Scrapy's native HTTP downloader can receive an incomplete page. Running and maintaining a local browser adds another operational dependency. `scrapy-context-dev` connects existing Scrapy requests to [Context.dev](https://www.context.dev/), a hosted web extraction API that can render pages and return HTML, Markdown, screenshots, and structured results.

It is an independent Web Intelligence Lab project, not an official Scrapy or Context.dev package.

<p align="center">
  <a href="#-60-second-quickstart-zero-account">Quickstart</a> ·
  <a href="docs/CLI.md">CLI Reference</a> ·
  <a href="docs/SETTINGS.md">Settings & Stats</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture & Benchmark</a> ·
  <a href="docs/DEPLOYMENT.md">CI & Docker</a> ·
  <a href="README.fr.md">🇫🇷 Version française</a>
</p>

> **Independent Community Project:** `scrapy-context-dev` is an independent open-source package built under **Web Intelligence Lab**. It is **not** officially maintained by Context.dev or the Scrapy core team. The maintainer (Jerry Davis NDJANA MENGUE) is a Context.dev ambassador; this project stays technically neutral and documents both strengths and trade-offs honestly.

---

## Install and run one extraction

The latest published release is `0.2.2` (PyPI, 2026-12-07).

```bash
python -m pip install scrapy-context-dev
scrapy-context scrape https://quotes.toscrape.com/js/ --out ./scraped --formats html,markdown --mode anonymous
```

This uses the published CLI and writes a structured result under `./scraped`. Anonymous access is subject to Context.dev's network and daily quota policies. If it is unavailable, use `scrapy-context auth login` with the `[auth]` extra or set `CONTEXT_DEV_API_KEY`.

## ✨ Why `scrapy-context-dev`?

- 🎯 **100% Opt-In (`DOWNLOAD_HANDLERS_BY_NAME`)** — Keep Scrapy's blazing-fast native HTTP downloader for static pages, and route only the tricky URLs through Context.dev via `meta={"download_handler": "context_dev"}`.
- ⚡ **Zero-Account Keyless Onboarding** — Try it immediately with `anonymous` mode (no signup, no API key, never billed).
- 🔐 **Progressive Authentication (`anonymous` → `oauth` / `api_key` / `auto`)** — Connect your workspace in one command (`scrapy-context auth login`, RFC 8252 PKCE `S256` + OS keyring) or drop in `CONTEXT_DEV_API_KEY` in CI/Docker — **zero spider rewrite**.
- 🧭 **Scrapy 2.20+ Native Asyncio** — Works seamlessly with pure `asyncio` (`TWISTED_REACTOR_ENABLED = False` + `AsyncCrawlerRunner`) and `AsyncioSelectorReactor`.
- 🛡️ **Security & Honest HTTP Semantics** — Never forwards Scrapy cookies/auth headers to Context.dev, blocks private/loopback/SSRF targets client-side by default, honors `DOWNLOAD_MAXSIZE`, and never fabricates target HTTP headers or hides target failures.
- 🚦 **Smart Rate-Limit Retries** — Respects `x-should-retry`, `Retry-After <= 60s`, and never wastes loops on `429 KEYLESS_LIMIT_REACHED` or `402 USAGE_EXCEEDED`.

---

## 🚀 60-Second Quickstart (Zero Account)

```bash
pip install scrapy-context-dev
scrapy-context test
# Or scrape a live JS-rendered page straight into a structured folder:
scrapy-context scrape https://quotes.toscrape.com/js/ --out ./scraped --markdown --mode anonymous
```

> **Keyless note:** Anonymous keyless access is subject to Context.dev's IP, VPN/proxy (e.g., Cloudflare WARP), and daily quota policies (`KEYLESS_UNAVAILABLE` / `KEYLESS_LIMIT_REACHED`). If restricted on your network, switch to your own account in 10 seconds with `scrapy-context auth login` or `CONTEXT_DEV_API_KEY`.
>
> **Empty page vs quota:** a rendered page with zero selector matches still calls `parse`. `429 KEYLESS_LIMIT_REACHED` raises `ContextDevAPIError` and calls `errback`. It is not delivered as an empty `HtmlResponse`. See `examples/keyless_spider.py`.

## What the JavaScript experiment shows

The same CSS selector, `.quote`, behaves differently when the page is rendered before Scrapy parses it:

| Run | Request path | `.quote` matches | Evidence |
| --- | --- | ---: | --- |
| Native Scrapy | `https://quotes.toscrape.com/js/` over HTTP | **0** | Experiment recorded 2026-12-07 |
| `scrapy-context-dev` | Same URL through Context.dev | **10** | Experiment recorded 2026-12-07 |

The experiment used Scrapy `2.20.0`, equivalent selectors, anonymous mode, and the live JS extraction example. It demonstrates why remote rendering can help on JavaScript pages; it is not evidence that remote rendering is faster or better for every site. Native Scrapy remains the right choice for static HTML.

**Validation status, 2026-12-11:** the audit rerun was **BLOCKED** by the sandbox's outbound DNS restrictions. See [README_AUDIT.md](README_AUDIT.md) for the command, environment, limitation, and source evidence. Re-run the live comparison before merging documentation that changes these numbers.

### Option 1 — Existing Scrapy 2.20+ Project (`settings.py` + `scrapy crawl`)

Add 3 lines to your project's `settings.py` — no spider rewrite needed:

```python
# settings.py
DOWNLOAD_HANDLERS_BY_NAME = {
    "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
}
```

Then opt in per request inside any spider:

```python
yield scrapy.Request(
    "https://example.com",
    meta={
        "download_handler": "context_dev",
        "context_dev_include_markdown": True,  # optional: also populates meta.markdown
    },
    callback=self.parse,
)
```

### Option 2 — Standalone Pure-Asyncio Script (`AsyncCrawlerRunner`)

```python
import asyncio
import scrapy
from scrapy.crawler import AsyncCrawlerRunner


from scrapy_context_dev import ContextDevAPIError


class KeylessSpider(scrapy.Spider):
    name = "keyless_demo"

    async def start(self):
        # Routed through Context.dev (keyless)
        yield scrapy.Request(
            "https://example.com",
            meta={"download_handler": "context_dev"},
            callback=self.parse,
            errback=self.on_error,
        )

    def parse(self, response):
        meta = response.meta["context_dev_response"]
        print({
            "title": response.css("title::text").get(),
            "first_link": response.urljoin(response.css("a::attr(href)").get() or ""),
            "request_id": meta.request_id,
            "quota_remaining": meta.rate_limit.remaining,
        })

    def on_error(self, failure):
        exc = failure.value
        if isinstance(exc, ContextDevAPIError) and exc.error_code == "KEYLESS_LIMIT_REACHED":
            print("KEYLESS_LIMIT_REACHED is a quota failure, not an empty page:", exc)
            return
        print("Request failed:", exc)


async def main():
    runner = AsyncCrawlerRunner(
        settings={
            "TWISTED_REACTOR_ENABLED": False,
            "DOWNLOAD_HANDLERS_BY_NAME": {
                "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
            },
            "CONTEXT_DEV_AUTH_MODE": "anonymous",
        }
    )
    await runner.crawl(KeylessSpider)


asyncio.run(main())
```

---

## 🔑 Upgrade to Your Account (No Spider Rewrite)

### Option A — Interactive Browser Login (Local Dev)
```bash
pip install "scrapy-context-dev[auth]"
scrapy-context auth login      # Opens browser, PKCE S256, stores token in OS Keychain/Locker/SecretService
scrapy-context auth status
```
Then set `CONTEXT_DEV_AUTH_MODE = "oauth"` (or `"auto"`). Authenticated requests use your workspace credits.

### Option B — Headless / CI / Docker (Zero Browser, Zero Keyring)
```bash
pip install scrapy-context-dev
export CONTEXT_DEV_API_KEY="ctxt_secret_..."
```
Then set `CONTEXT_DEV_AUTH_MODE = "api_key"`. See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

### Authentication Modes at a Glance

| Mode | Credential Source | Browser / Keyring Needed? | Silent Fallback to Anonymous? |
|---|---|---|---|
| `"anonymous"` *(default)* | None (strictly isolated from env & keyring) | No | N/A |
| `"api_key"` | Setting → `CONTEXT_DEV_API_KEY` → stored key | No (unless stored) | **Never** |
| `"oauth"` | OS keyring session via `scrapy-context auth login` | Yes (`[auth]`) | **Never** |
| `"auto"` | Setting → env → stored key → stored OAuth → `anonymous` | Optional | **Never** after auth failure |

---

## 📚 Documentation

## CLI, advanced formats, and use cases

The published `0.2.2` CLI exposes `version`, `doctor`, `capabilities`, `test`, `scrape`, `usage`, and `auth`. `scrape` can save rendered HTML, Markdown, screenshots, original bytes, image metadata, structured JSON, highlights, and export metadata with SHA-256 checksums. Use `--dry-run-estimate`, `--max-credits`, `CONTEXT_DEV_MAX_CREDITS_PER_REQUEST`, and `CONTEXT_DEV_MAX_CREDITS_PER_CRAWL` to control client-side budgets.

These primitives can support web intelligence, competitive intelligence, job listing extraction, RAG ingestion, dynamic websites, and evidence or archival workflows. The package provides retrieval, rendering, extraction, authentication, and export handling; your application still owns crawling policy, deduplication, retention, schema design, fact validation, and legal or robots.txt decisions.

Credit ceilings are estimates and preflight controls, not billing guarantees. Context.dev's returned usage and account limits remain authoritative.

### Ambassador disclosure

The maintainer is a Context.dev ambassador and may receive compensation or account benefits from qualifying referrals. New accounts may receive 25% off for six months with code `DAVIS25OFF` or [this referral link](https://link.context.dev/davis-jerry). The offer is separate from this independent package and does not imply official Context.dev or Scrapy maintenance.

- 📘 **[CLI Reference](docs/CLI.md)** — All `scrapy-context` commands (`capabilities`, `scrape`, `test`, `auth`, `doctor`, `usage`, `--json`, `NO_COLOR`).
- ⚙️ **[Settings, `request.meta` & Stats](docs/SETTINGS.md)** — Complete configuration, binary export, structured JSON, credit budget controls, and observability reference.
- 🏗️ **[Architecture, HTTP Semantics & Benchmark](docs/ARCHITECTURE.md)** — Mermaid flow diagram, synthetic status contract, and honest native vs Context.dev benchmark.
- 🐳 **[CI/CD & Docker Deployment](docs/DEPLOYMENT.md)** — Headless production setup.
- 🔄 **[Migration Guide (v0.1.x → v0.2.0)](docs/MIGRATION.md)** & **[Troubleshooting](docs/TROUBLESHOOTING.md)**
- 🔒 **[Security Policy](SECURITY.md)** & **[Privacy Policy](PRIVACY.md)** — Local vs remote security boundaries, binary artifact validation, and zero-telemetry guarantee.
- 🧪 **[Runnable Examples](examples/)** — Keyless spider with a `KEYLESS_LIMIT_REACHED` errback, JS SPA export spider, advanced screenshot + JSON schema + budget spider, and OAuth + errback spider.
- 🇫🇷 **[Documentation en français](README.fr.md)** — Guide complet en français.

---

## 🤝 Contributing & License

Contributions are welcome! Read [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).  
Licensed under the **Apache License 2.0** — see [LICENSE](LICENSE).
