# Security Policy

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


## Supported Versions
Only the latest `0.x` release is supported with security updates.

## Security Boundaries
- **Client-side protections in `scrapy-context-dev`:**
  - Never forwards Scrapy `Cookie`, `Authorization`, or `Proxy-Authorization` headers to Context.dev.
  - Rejects non-HTTP(S) schemes, URLs with embedded credentials (`user:pass@host`), and private/loopback/link-local IP addresses by default (`CONTEXT_DEV_BLOCK_PRIVATE_URLS=True`).
  - Strips `Authorization` on cross-origin redirects (`httpx` default) and never logs API keys.
  - Enforces `DOWNLOAD_MAXSIZE` to guard local memory.
- **Remote protections outside this package's control:**
  - DNS resolution, target redirects, and remote fetching happen inside Context.dev's infrastructure. Do not assume this package controls remote DNS rebinding or upstream proxy behavior.

## Reporting a Vulnerability
Please report security issues privately via [GitHub Security Advisories](https://github.com/MENGUEDAVIS/scrapy-context-dev/security/advisories/new) or by contacting `davis@neftransit.net`. Do not open public issues for undisclosed vulnerabilities.
For issues affecting Context.dev's hosted API, contact `hello@context.dev`.
