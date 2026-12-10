# Deployment Guide (CI/CD, Docker & Headless Servers)

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


In headless environments (GitHub Actions, Docker containers, Kubernetes, Linux servers without D-Bus/SecretService), **do not** install the `[auth]` extra or use interactive OAuth login.

## Recommended Headless Configuration

1. Install the minimal package (no `keyring` required):
   ```bash
   pip install scrapy-context-dev
   ```
2. Provide your API key via an environment secret (see `.env.example`):
   ```bash
   export CONTEXT_DEV_API_KEY="ctxt_secret_..."
   ```
3. Configure Scrapy explicitly:
   ```python
   TWISTED_REACTOR_ENABLED = False  # or AsyncioSelectorReactor
   DOWNLOAD_HANDLERS_BY_NAME = {
       "context_dev": "scrapy_context_dev.ContextDevDownloadHandler",
   }
   CONTEXT_DEV_AUTH_MODE = "api_key"
   ```
4. Verify in CI with zero secrets printed:
   ```bash
   NO_COLOR=1 scrapy-context doctor --json
   ```

## Guarantees in Headless Mode
- Never opens a browser during a crawl.
- Never falls back silently from `api_key` to `anonymous` on `401` or `402`.
- Never writes plaintext credentials to disk.
- Never saves an empty scrape bundle for `KEYLESS_LIMIT_REACHED`. That response is an API error, exit code `1`, and a spider `errback` — not a successful page with zero matches.
