# CLI Reference (`scrapy-context`)

> **Context.dev supports this work** through its ambassador program. These tools call Context.dev when a page needs a rendered browser, Markdown, or structured extraction. New Context.dev accounts get **25% off for 6 months** with the code `DAVIS25OFF` or [this link](https://link.context.dev/davis-jerry).


`scrapy-context-dev` ships with a zero-extra-dependency CLI (`scrapy-context`) built on Python's standard library (`argparse` + `getpass`).

## Global Options

```bash
scrapy-context --version      # Print installed package version
scrapy-context --no-color ... # Disable ANSI colors (also honors NO_COLOR=1)
scrapy-context --help         # Show top-level help and examples
```

## Commands

| Command | Purpose | Requires `[auth]`? | Consumes credits? |
|---|---|---:|---:|
| `scrapy-context version` | Print installed package version | No | No |
| `scrapy-context doctor [--json]` | Diagnose Python, Scrapy, `httpx`, keyring, and auth state | No | No |
| `scrapy-context capabilities [--json]` | Show officially supported `/v1/web/scrape` formats, auth rules, and credit estimates | No | No |
| `scrapy-context test [--url URL] [--mode MODE]` | Run a single scrape smoke test and display rate-limit headers | Only for `oauth` | `0` in `anonymous`; `1` when authenticated |
| `scrapy-context scrape URL [--formats ...] [--markdown] [--screenshot] [--images] [--bytes] [--schema FILE] [--highlights-query Q] [--max-credits N] [--dry-run-estimate] [--out DIR] [--mode MODE] [--json]` | Scrape a URL and save a structured bundle (HTML, Markdown, binary screenshot/bytes, structured JSON, SHA-256 `metadata.json`) | Only for `oauth` | `0` in `anonymous`; `1` base (`+4` JSON, `+1` highlights/product) |
| `scrapy-context auth login [--client-id ID] [--scope SCOPES] [--timeout SEC] [--no-browser]` | Connect your Context.dev account via browser OAuth 2.0 PKCE (`S256`) | Yes | No |
| `scrapy-context auth logout [--force-local]` | Revoke the active OAuth refresh token remotely and clear local storage | Yes | No |
| `scrapy-context auth status [--json]` | Display active auth state (never prints tokens or keys) | No | No |
| `scrapy-context auth set-key` | Store an API key securely via hidden `getpass` prompt | Yes | No |
| `scrapy-context auth remove-key` | Remove a stored API key from the OS keyring | Yes | No |
| `scrapy-context auth doctor [--json]` | Alias for `scrapy-context doctor` | No | No |
| `scrapy-context usage [--mode MODE] [--json]` | Query `GET /v1/org/usage` (requires API key or OAuth `logs:read`) | Only for `oauth` | No (`0`) |

## Practical Examples

### 1. First extraction without an account (and save a structured folder)
```bash
scrapy-context test --mode anonymous --url https://example.com
scrapy-context scrape https://quotes.toscrape.com/js/ --out ./scraped --markdown --mode anonymous
```
This creates:
```text
scraped/quotes.toscrape.com/20261207-104500_js/
├── page.html
├── page.md
└── metadata.json
```

A `KEYLESS_LIMIT_REACHED` response does not create that folder. The command prints the API error on stderr and exits `1`. An empty selector result is a different outcome: it only happens after a successful render, inside a spider `parse` callback.

### 2. Interactive OAuth login (uses built-in public `client_id`)
```bash
pip install "scrapy-context-dev[auth]"
scrapy-context auth login
scrapy-context auth status --json
```

### 3. Advanced authenticated extraction with dry-run cost estimate
```bash
# Inspect all supported /v1/web/scrape formats & costs
scrapy-context capabilities

# Estimate credits without sending a network request
scrapy-context scrape https://quotes.toscrape.com/js/ \
  --markdown --screenshot --schema ./schema.json --mode auto --dry-run-estimate

# Execute with explicit per-request credit cap
scrapy-context scrape https://quotes.toscrape.com/js/ \
  --markdown --screenshot --schema ./schema.json --max-credits 5 --out ./scraped
```

### 4. Headless / CI diagnostics
```bash
NO_COLOR=1 scrapy-context doctor --json
```

## Exit Codes
- `0`: Success.
- `1`: Runtime, API, authentication, or keyring error.
- `2`: Invalid CLI usage or empty manual input.
