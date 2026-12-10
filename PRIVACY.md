# Privacy Policy — Scrapy Context Integration (`scrapy-context-dev`)

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


**Effective Date:** December 7, 2026

## 1. Independence & Scope
`scrapy-context-dev` ("Scrapy Context Integration") is an independent, open-source Python package maintained under the **Web Intelligence Lab** initiative. It is **not** an official product of Context.dev or the Scrapy core team.

## 2. Telemetry
`scrapy-context-dev` collects **no telemetry, analytics, crash reports, or usage tracking**. All network traffic goes directly between your machine and Context.dev (or the target sites you crawl natively with Scrapy).

## 3. Data Transmitted to Context.dev
When you explicitly route a Scrapy request through `ContextDevDownloadHandler` (`meta={"download_handler": "context_dev"}`):
- The target URL and scrape options you configure are sent to `https://api.context.dev/v1/web/scrape`.
- In authenticated modes (`api_key`, `oauth`, or `auto` with credentials), your Bearer token is sent to Context.dev and usage draws on your workspace credits.
- Scrapy `Cookie`, `Authorization`, and `Proxy-Authorization` request headers are **never** forwarded to Context.dev by this package.
- Do not submit private URLs or URLs containing secrets in query parameters to Context.dev.

Processing of URLs and scraped content on Context.dev's servers is governed by Context.dev's own [Privacy Policy](https://www.context.dev/privacy) and [Terms of Service](https://www.context.dev/term).

## 4. Credential & Token Storage
- When `scrapy-context-dev[auth]` is installed, OAuth tokens and manually saved API keys are stored locally in your operating system's native credential store (macOS Keychain, Windows Credential Locker, or Linux Secret Service).
- This package never writes tokens to unencrypted files by default and never transmits your credentials to any third party other than Context.dev's official OAuth/API endpoints.
- OAuth permissions default to the minimal scope `data:execute`.

## 5. Revocation & Control
You can disconnect at any time via `scrapy-context auth logout` or from your [Context.dev Connected Apps](https://www.context.dev/dashboard/connected-apps) dashboard.

## 6. Logs & Responsibilities
- This package suppresses HTTP callback query logs and avoids logging API keys or OAuth tokens.
- You remain responsible for complying with the terms of service, robots policies, and applicable laws of the websites you crawl.

## 7. Contact
For privacy or support inquiries, please open an issue at https://github.com/MENGUEDAVIS/scrapy-context-dev/issues or contact `davis@neftransit.net` (provisional Web Intelligence Lab maintainer address).
