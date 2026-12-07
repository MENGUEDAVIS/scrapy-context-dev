"""Command-line interface ``scrapy-context`` for progressive authentication,
diagnostics, usage inspection, and smoke testing.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.metadata
import json
import os
import ssl
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import httpx

from .capabilities import (
    CAPABILITY_CONTRACT_DATE,
    SCRAPE_CAPABILITIES,
    CreditBudgetTracker,
    estimate_scrape_credits,
    normalize_formats,
)
from .client import DEFAULT_BASE_URL, AsyncContextDevScraper
from .export import save_scrape_bundle
from .models import (
    AuthMode,
    ContextDevAPIError,
    ContextDevError,
    CredentialStorageUnavailableError,
    validate_json_schema,
)
from .oauth import (
    DEFAULT_OAUTH_CLIENT_ID,
    DEFAULT_OAUTH_SCOPE,
    OAuthConfig,
    OAuthTokenManager,
    run_loopback_login,
)
from .storage import CredentialStore, KeyringCredentialStore, try_get_default_store


def get_package_version() -> str:
    try:
        return importlib.metadata.version("scrapy-context-dev")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def _use_color(no_color_flag: bool) -> bool:
    if no_color_flag or os.environ.get("NO_COLOR") is not None:
        return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


def _fmt(text: str, code: str, *, color: bool) -> str:
    if not color:
        return text
    return f"\033[{code}m{text}\033[0m"


def _require_store(store: CredentialStore | None) -> CredentialStore:
    if store is not None:
        return store
    return KeyringCredentialStore()


def _collect_status(store: CredentialStore | None) -> dict[str, Any]:
    env_key = bool(os.environ.get("CONTEXT_DEV_API_KEY", "").strip())
    active_store = store or try_get_default_store()
    info: dict[str, Any] = {
        "env_api_key_set": env_key,
        "keyring_available": active_store is not None,
        "keyring_backend": active_store.backend_description() if active_store else None,
        "keyring_locked": False,
        "keyring_error": None,
        "stored_api_key": False,
        "oauth_session": None,
        "default_oauth_client_id": DEFAULT_OAUTH_CLIENT_ID,
    }
    if active_store is not None:
        try:
            info["stored_api_key"] = active_store.get_api_key() is not None
            session = active_store.get_oauth_session()
            if session is not None:
                ttl = int(session.expires_at - time.time())
                info["oauth_session"] = {
                    "valid": ttl > 0,
                    "expires_in_seconds": max(0, ttl),
                    "scope": session.scope,
                    "organization_id": session.organization_id,
                    "client_id": session.client_id,
                }
        except CredentialStorageUnavailableError as exc:
            info["keyring_locked"] = True
            info["keyring_error"] = str(exc)
    return info


def _cmd_auth_login(args: argparse.Namespace, store: CredentialStore | None, *, color: bool) -> int:
    client_id = (
        args.client_id
        or os.environ.get("CONTEXT_DEV_OAUTH_CLIENT_ID")
        or DEFAULT_OAUTH_CLIENT_ID
    )
    sec_store = _require_store(store)
    cfg = OAuthConfig(client_id=client_id, scope=args.scope)

    def _show_url(url: str) -> None:
        print("Open this URL in your browser to authorize Context.dev:")
        print(url)

    session = run_loopback_login(
        cfg,
        sec_store,
        timeout_seconds=args.timeout,
        open_browser=not args.no_browser,
        on_authorize_url=_show_url,
    )
    print(_fmt("Connected to Context.dev.", "32;1", color=color))
    print(f"Scope: {session.scope} | Workspace: {session.organization_id or 'selected'}")
    print(f"Credentials stored securely in: {sec_store.backend_description()}")
    print("Note: Authenticated requests use your workspace credits.")
    return 0


def _cmd_auth_logout(
    args: argparse.Namespace, store: CredentialStore | None, *, color: bool
) -> int:
    sec_store = _require_store(store)
    mgr = OAuthTokenManager(sec_store)
    revoked = asyncio.run(mgr.revoke_and_logout(force_local=args.force_local))
    if revoked:
        print(_fmt("Disconnected OAuth session and cleared stored tokens.", "32", color=color))
    else:
        print("No stored OAuth session found.")
    return 0


def _cmd_auth_status(args: argparse.Namespace, store: CredentialStore | None) -> int:
    data = _collect_status(store)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    print(f"Environment CONTEXT_DEV_API_KEY: {'set' if data['env_api_key_set'] else 'not set'}")
    if not data["keyring_available"]:
        print("Secure keyring backend: unavailable (install `scrapy-context-dev[auth]`)")
        return 0
    print(f"Secure keyring backend: {data['keyring_backend']}")
    if data.get("keyring_locked"):
        print(f"Keyring status: locked / access denied ({data['keyring_error']})")
        return 0
    print(f"Stored API key: {'present' if data['stored_api_key'] else 'none'}")
    oa = data["oauth_session"]
    if oa is None:
        print("Stored OAuth session: none")
    else:
        state = (
            f"valid ({oa['expires_in_seconds']}s remaining)"
            if oa["valid"]
            else "access token expired (refreshable)"
        )
        print(
            f"Stored OAuth session: {state} | scope={oa['scope']} "
            f"| workspace={oa['organization_id'] or 'unknown'}"
        )
    return 0


def _cmd_auth_set_key(store: CredentialStore | None, *, color: bool) -> int:
    sec_store = _require_store(store)
    raw = getpass.getpass("Enter Context.dev API key (hidden): ").strip()
    if not raw:
        print("Aborted: empty API key.", file=sys.stderr)
        return 2
    sec_store.set_api_key(raw)
    print(_fmt(f"API key stored securely in {sec_store.backend_description()}.", "32", color=color))
    return 0


def _cmd_auth_remove_key(store: CredentialStore | None) -> int:
    sec_store = _require_store(store)
    sec_store.delete_api_key()
    print("Stored API key removed.")
    return 0


def _collect_tls_info() -> dict[str, Any]:
    ver_info = ssl.OPENSSL_VERSION_INFO[:3]
    has_tls13 = bool(getattr(ssl, "HAS_TLSv1_3", False))
    # OpenSSL >= 3.5 ships native hybrid post-quantum ML-KEM (X25519MLKEM768 / FIPS 203)
    pqc_supported = "openssl" in ssl.OPENSSL_VERSION.lower() and ver_info >= (3, 5, 0)
    return {
        "openssl_version": ssl.OPENSSL_VERSION,
        "tls13_supported": has_tls13,
        "pqc_hybrid_kem_supported": pqc_supported,
        "pqc_note": (
            "Native X25519MLKEM768 (FIPS 203) supported by this OpenSSL build."
            if pqc_supported
            else "Upgrade Python's OpenSSL to >= 3.5 for native X25519MLKEM768 hybrid PQC TLS."
        ),
    }


def _cmd_doctor(args: argparse.Namespace, store: CredentialStore | None) -> int:
    import scrapy

    status = _collect_status(store)
    tls_info = _collect_tls_info()
    payload = {
        "package_version": get_package_version(),
        "python": sys.version.split()[0],
        "scrapy": scrapy.__version__,
        "httpx": httpx.__version__,
        "tls": tls_info,
        "auth": status,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"scrapy-context-dev: {payload['package_version']}")
    print(f"Python: {payload['python']}")
    print(f"Scrapy: {payload['scrapy']}")
    print(f"httpx: {payload['httpx']}")
    print(
        f"TLS: {tls_info['openssl_version']} | TLS 1.3={tls_info['tls13_supported']} | "
        f"PQC hybrid KEM={tls_info['pqc_hybrid_kem_supported']}"
    )
    return _cmd_auth_status(args, store)


def _cmd_usage(args: argparse.Namespace, store: CredentialStore | None) -> int:
    mode = cast(AuthMode, args.mode)
    scraper = AsyncContextDevScraper(auth_mode=mode, credential_store=store)
    if scraper.effective_auth_mode == "anonymous":
        msg = (
            "Anonymous (keyless) mode has no organization credit balance. "
            "Run `scrapy-context test --mode anonymous` to inspect live keyless "
            "rate-limit headers, or authenticate with an API key / OAuth (`logs:read`) "
            "to query /org/usage."
        )
        if args.json:
            print(json.dumps({"mode": "anonymous", "usage": None, "message": msg}, indent=2))
        else:
            print(msg)
        asyncio.run(scraper.aclose())
        return 0

    async def _fetch_usage() -> int:
        try:
            headers = await scraper._build_headers()
            resp = await scraper._client.get(f"{DEFAULT_BASE_URL}/org/usage", headers=headers)
            if resp.status_code == 403:
                print(
                    "HTTP 403: Your current credentials lack the `logs:read` permission "
                    "required to query /org/usage (scraping with `data:execute` still works).",
                    file=sys.stderr,
                )
                return 1
            if resp.status_code >= 400:
                print(f"Failed to retrieve usage (HTTP {resp.status_code}).", file=sys.stderr)
                return 1
            print(resp.text)
            return 0
        finally:
            await scraper.aclose()

    return asyncio.run(_fetch_usage())


def _cmd_test(args: argparse.Namespace, store: CredentialStore | None, *, color: bool) -> int:
    mode = cast(AuthMode, args.mode)

    async def _run() -> int:
        scraper = AsyncContextDevScraper(
            auth_mode=mode,
            max_retries=0,
            timeout=30.0,
            credential_store=store,
        )
        try:
            html_out, meta = await scraper.scrape(args.url)
            print(
                _fmt(
                    f"OK ({meta.auth_mode_used}) -> {meta.final_url} ({len(html_out)} chars)",
                    "32;1",
                    color=color,
                )
            )
            print(
                f"Rate limit: {meta.rate_limit.remaining}/{meta.rate_limit.limit} "
                f"(reset={meta.rate_limit.reset_at}) | request_id={meta.request_id}"
            )
            if meta.credits_consumed is not None:
                print(
                    f"Credits: used={meta.credits_consumed}, remaining={meta.credits_remaining}"
                )
            return 0
        except ContextDevAPIError as exc:
            err_line = f"API error HTTP {exc.status_code} ({exc.error_code}): {exc}"
            print(_fmt(err_line, "31", color=color), file=sys.stderr)
            if exc.signup_url:
                print(f"Create a free API key: {exc.signup_url}", file=sys.stderr)
            if exc.error_code in {
                "KEYLESS_UNAVAILABLE",
                "KEYLESS_LIMIT_REACHED",
                "KEYLESS_OPTION_REQUIRES_KEY",
            }:
                print(
                    "Hint: Run 'scrapy-context auth login' (requires [auth]) "
                    "or set CONTEXT_DEV_API_KEY to continue authenticated.",
                    file=sys.stderr,
                )
            return 1
        finally:
            await scraper.aclose()

    return asyncio.run(_run())


def _cmd_capabilities(args: argparse.Namespace) -> int:
    rows = [
        {
            "format": cap.name,
            "anonymous": cap.anonymous_supported,
            "authenticated": cap.authenticated_supported,
            "binary": cap.is_binary,
            "extra_credits": cap.extra_credits,
            "requires_params": cap.requires_params,
            "summary": cap.summary,
        }
        for cap in SCRAPE_CAPABILITIES.values()
    ]
    if args.json:
        print(
            json.dumps(
                {
                    "endpoint": "POST /v1/web/scrape",
                    "contract_baseline_date": CAPABILITY_CONTRACT_DATE,
                    "openapi_url": "https://api.context.dev/openapi.json",
                    "base_credits_authenticated": 1,
                    "base_credits_with_actions": 2,
                    "formats": rows,
                },
                indent=2,
            )
        )
        return 0

    print(
        f"Context.dev POST /v1/web/scrape capabilities "
        f"(baseline: {CAPABILITY_CONTRACT_DATE}; live spec: https://api.context.dev/openapi.json)"
    )
    print(f"{'Format':<12} {'Keyless':<9} {'Auth':<6} {'Binary':<8} {'Extra cr.':<10} Summary")
    print("-" * 92)
    for row in rows:
        extra_str = f"+{row['extra_credits']}" if row["extra_credits"] else "0 (base)"
        print(
            f"{row['format']:<12} "
            f"{'yes' if row['anonymous'] else 'no':<9} "
            f"{'yes' if row['authenticated'] else 'no':<6} "
            f"{'yes' if row['binary'] else 'no':<8} "
            f"{extra_str:<10} "
            f"{row['summary']}"
        )
    print(
        "\nNote: Authenticated base cost is 1 credit (2 with browser actions on paid plans). "
        "Actual billed credits are always reported in key_metadata.credits_consumed."
    )
    return 0


def _cmd_scrape(
    args: argparse.Namespace, store: CredentialStore | None, *, color: bool
) -> int:
    selected_list: list[str] = []
    if args.formats:
        selected_list.extend(part.strip() for part in args.formats.split(",") if part.strip())
    if not selected_list:
        selected_list.append("html")
    if args.markdown:
        selected_list.append("markdown")
    if args.screenshot:
        selected_list.append("screenshot")
    if args.images:
        selected_list.append("images")
    if args.bytes:
        selected_list.append("bytes")
    if args.schema:
        selected_list.append("json")
    if args.highlights_query:
        selected_list.append("highlights")

    selected_formats = normalize_formats(selected_list)
    schema_obj: dict[str, Any] | None = None
    if args.schema:
        schema_path = Path(args.schema).expanduser()
        if not schema_path.is_file():
            print(
                _fmt(f"Error: Schema file not found: {schema_path}", "31", color=color),
                file=sys.stderr,
            )
            return 2
        try:
            loaded = json.loads(schema_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(
                _fmt(f"Error: Invalid JSON schema file: {exc}", "31", color=color),
                file=sys.stderr,
            )
            return 2
        if not isinstance(loaded, dict):
            print(
                _fmt("Error: Schema file must contain a JSON object.", "31", color=color),
                file=sys.stderr,
            )
            return 2
        schema_obj = validate_json_schema(loaded)

    screenshot_params: dict[str, Any] | None = None
    if selected_formats.get("screenshot"):
        screenshot_params = {
            "area": "fullPage" if args.screenshot_full_page else "viewport",
            "format": args.screenshot_format,
        }

    async def _run() -> int:
        active_store = store
        if args.mode in ("oauth", "auto") and active_store is None:
            active_store = try_get_default_store()
        scraper = AsyncContextDevScraper(
            auth_mode=args.mode,
            credential_store=active_store,
            max_retries=1,
        )
        try:
            estimate = estimate_scrape_credits(scraper.effective_auth_mode, selected_formats)
            if args.dry_run_estimate:
                est_payload = {
                    "url": args.url,
                    "auth_mode": scraper.effective_auth_mode,
                    "formats": sorted(selected_formats.keys()),
                    "estimated_min_credits": estimate.estimated_min_credits,
                    "base_credits": estimate.base_credits,
                    "modifier_credits": estimate.modifier_credits,
                    "paid_modifiers": list(estimate.paid_modifiers),
                    "is_estimate": True,
                    "notes": list(estimate.notes),
                }
                if args.json:
                    print(json.dumps(est_payload, indent=2))
                else:
                    print(f"Dry-run estimate for {args.url} ({scraper.effective_auth_mode}):")
                    print(f"  Formats: {', '.join(sorted(selected_formats.keys()))}")
                    print(f"  Estimated minimum credits: {estimate.estimated_min_credits}")
                    if estimate.paid_modifiers:
                        print(f"  Paid modifiers: {', '.join(estimate.paid_modifiers)}")
                    for note in estimate.notes:
                        print(f"  Note: {note}")
                return 0

            budget = (
                CreditBudgetTracker(max_credits_per_request=args.max_credits)
                if args.max_credits is not None
                else None
            )
            html_out, meta = await scraper.scrape(
                args.url,
                formats=selected_formats,
                screenshot_params=screenshot_params,
                json_schema=schema_obj,
                json_instructions=args.instructions,
                highlights_query=args.highlights_query,
                require_html=bool(selected_formats.get("html")),
                budget_tracker=budget,
            )
            saved_dir = save_scrape_bundle(
                args.out,
                url=args.url,
                html=html_out,
                metadata=meta,
            )
            files = sorted(p.name for p in saved_dir.iterdir())
            if args.json:
                print(
                    json.dumps(
                        {
                            "url": args.url,
                            "final_url": meta.final_url,
                            "auth_mode": meta.auth_mode_used,
                            "saved_dir": str(saved_dir),
                            "files": files,
                            "html_chars": len(html_out),
                            "markdown_chars": len(meta.markdown) if meta.markdown else 0,
                            "has_screenshot": bool(meta.screenshot_data_url),
                            "has_bytes": bool(meta.bytes_base64),
                            "has_extracted_json": meta.extracted_json is not None,
                            "is_partial": meta.is_partial,
                            "estimated_credits": meta.estimated_credits,
                            "credits_consumed": meta.credits_consumed,
                            "credits_remaining": meta.credits_remaining,
                            "request_id": meta.request_id,
                            "rate_limit_remaining": meta.rate_limit.remaining,
                        },
                        indent=2,
                    )
                )
            else:
                print(
                    _fmt(
                        f"Saved ({meta.auth_mode_used}) -> {saved_dir}",
                        "32;1",
                        color=color,
                    )
                )
                print(f"Files: {', '.join(files)}")
                parts = [f"HTML: {len(html_out)} chars"]
                if meta.markdown is not None:
                    parts.append(f"Markdown: {len(meta.markdown)} chars")
                if meta.credits_consumed is not None:
                    parts.append(
                        f"Credits: used={meta.credits_consumed}, remaining={meta.credits_remaining}"
                    )
                elif meta.rate_limit.limit is not None:
                    parts.append(f"Rate limit: {meta.rate_limit.remaining}/{meta.rate_limit.limit}")
                print(" | ".join(parts))
            return 0
        except ContextDevAPIError as exc:
            err_line = f"API error HTTP {exc.status_code} ({exc.error_code}): {exc}"
            print(_fmt(err_line, "31", color=color), file=sys.stderr)
            if exc.signup_url:
                print(f"Create a free API key: {exc.signup_url}", file=sys.stderr)
            if exc.error_code in {
                "KEYLESS_UNAVAILABLE",
                "KEYLESS_LIMIT_REACHED",
                "KEYLESS_OPTION_REQUIRES_KEY",
            }:
                print(
                    "Hint: Run 'scrapy-context auth login' (requires [auth]) "
                    "or set CONTEXT_DEV_API_KEY to continue authenticated.",
                    file=sys.stderr,
                )
            return 1
        finally:
            await scraper.aclose()

    return asyncio.run(_run())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scrapy-context",
        description=(
            "Independent CLI for scrapy-context-dev (Web Intelligence Lab): "
            "progressive authentication, diagnostics, usage inspection, and scrape testing."
        ),
        epilog=(
            "Examples:\n"
            "  scrapy-context test                 # Keyless scrape without an account\n"
            "  scrapy-context scrape https://quotes.toscrape.com/js/ --out ./scraped --markdown\n"
            "  scrapy-context auth login           # Connect Context.dev via OAuth PKCE\n"
            "  scrapy-context auth status --json   # Inspect active auth configuration\n"
            "  scrapy-context doctor               # Check Python, Scrapy, and keyring"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {get_package_version()}",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors (also respects the NO_COLOR environment variable)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # Top-level version & doctor
    sub.add_parser("version", help="Print the installed scrapy-context-dev version")
    doc_p = sub.add_parser("doctor", help="Diagnose Python, Scrapy, keyring, and auth setup")
    doc_p.add_argument("--json", action="store_true", help="Output diagnostics as JSON")

    # auth subcommands
    auth_p = sub.add_parser("auth", help="Manage Context.dev credentials (OAuth PKCE / API key)")
    auth_sub = auth_p.add_subparsers(dest="auth_command", required=True)

    login_p = auth_sub.add_parser(
        "login",
        help="Connect your Context.dev account via OAuth 2.0 PKCE (browser loopback)",
    )
    login_p.add_argument(
        "--client-id",
        default=None,
        help="Override the default public OAuth client_id (or set CONTEXT_DEV_OAUTH_CLIENT_ID)",
    )
    login_p.add_argument(
        "--scope",
        default=DEFAULT_OAUTH_SCOPE,
        help="Space-separated OAuth scopes (default: data:execute)",
    )
    login_p.add_argument(
        "--timeout", type=float, default=300.0, help="Browser callback timeout in seconds"
    )
    login_p.add_argument(
        "--no-browser",
        action="store_true",
        help="Print the authorization URL without opening a browser",
    )

    logout_p = auth_sub.add_parser(
        "logout", help="Revoke the active OAuth session remotely and delete local tokens"
    )
    logout_p.add_argument(
        "--force-local", action="store_true", help="Clear local tokens even if remote revoke fails"
    )

    status_p = auth_sub.add_parser(
        "status", help="Show active authentication status (never prints secrets)"
    )
    status_p.add_argument("--json", action="store_true", help="Output status as JSON")

    auth_sub.add_parser("set-key", help="Store a Context.dev API key securely (hidden prompt)")
    auth_sub.add_parser("remove-key", help="Remove the stored API key from the OS keyring")

    adoc_p = auth_sub.add_parser("doctor", help="Diagnose Scrapy, keyring, and auth configuration")
    adoc_p.add_argument("--json", action="store_true", help="Output diagnostics as JSON")

    usage_p = sub.add_parser(
        "usage", help="Inspect organization credit usage (requires API key or logs:read scope)"
    )
    usage_p.add_argument(
        "--mode", choices=["anonymous", "api_key", "oauth", "auto"], default="auto"
    )
    usage_p.add_argument("--json", action="store_true", help="Output usage as JSON when applicable")

    test_p = sub.add_parser(
        "test", help="Run a single scrape smoke test and display rate-limit metadata"
    )
    test_p.add_argument("--url", default="https://example.com", help="Public HTTP(S) URL to scrape")
    test_p.add_argument(
        "--mode", choices=["anonymous", "api_key", "oauth", "auto"], default="anonymous"
    )

    cap_p = sub.add_parser(
        "capabilities",
        help="Show /v1/web/scrape formats, auth requirements, and credit estimates",
    )
    cap_p.add_argument("--json", action="store_true", help="Output capability matrix as JSON")

    scrape_p = sub.add_parser(
        "scrape",
        help="Scrape a URL and save HTML, Markdown, screenshot, JSON, and metadata",
    )
    scrape_p.add_argument("url", help="Public HTTP(S) URL to scrape")
    scrape_p.add_argument(
        "--out",
        "-o",
        default="./scraped",
        help="Output base directory (default: ./scraped)",
    )
    scrape_p.add_argument(
        "--formats",
        default=None,
        help="Comma-separated formats (html,markdown,screenshot,images,bytes,json,...)",
    )
    scrape_p.add_argument(
        "--markdown",
        action="store_true",
        help="Also fetch and save page.md",
    )
    scrape_p.add_argument(
        "--screenshot",
        action="store_true",
        help="Capture and save screenshot.<png|jpg|webp> (authenticated)",
    )
    scrape_p.add_argument(
        "--screenshot-full-page",
        action="store_true",
        help="Capture full page instead of viewport when --screenshot is set",
    )
    scrape_p.add_argument(
        "--screenshot-format",
        choices=["png", "jpeg", "webp"],
        default="png",
        help="Image format for --screenshot (default: png)",
    )
    scrape_p.add_argument(
        "--images",
        action="store_true",
        help="Save page image metadata to images.json (authenticated; no auto-download)",
    )
    scrape_p.add_argument(
        "--bytes",
        action="store_true",
        help="Save original HTTP response body as document.<ext> (authenticated)",
    )
    scrape_p.add_argument(
        "--schema",
        default=None,
        help="Path to JSON Schema file (top-level object, <= 50 KB) for AI JSON (+4 credits)",
    )
    scrape_p.add_argument(
        "--instructions",
        default=None,
        help="Optional guidance for --schema JSON extraction",
    )
    scrape_p.add_argument(
        "--highlights-query",
        default=None,
        help="Extract relevant Markdown excerpts for this query (+1 credit)",
    )
    scrape_p.add_argument(
        "--max-credits",
        type=int,
        default=None,
        help="Abort before sending if estimated minimum credits exceed this ceiling",
    )
    scrape_p.add_argument(
        "--dry-run-estimate",
        action="store_true",
        help="Show estimated credits and selected formats without calling the API",
    )
    scrape_p.add_argument(
        "--mode", choices=["anonymous", "api_key", "oauth", "auto"], default="auto"
    )
    scrape_p.add_argument("--json", action="store_true", help="Output result summary as JSON")

    return parser


def main(argv: Sequence[str] | None = None, *, store: CredentialStore | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    color = _use_color(bool(getattr(args, "no_color", False)))
    try:
        if args.command == "version":
            print(get_package_version())
            return 0
        if args.command == "doctor":
            return _cmd_doctor(args, store)
        if args.command == "auth":
            if args.auth_command == "login":
                return _cmd_auth_login(args, store, color=color)
            if args.auth_command == "logout":
                return _cmd_auth_logout(args, store, color=color)
            if args.auth_command == "status":
                return _cmd_auth_status(args, store)
            if args.auth_command == "set-key":
                return _cmd_auth_set_key(store, color=color)
            if args.auth_command == "remove-key":
                return _cmd_auth_remove_key(store)
            if args.auth_command == "doctor":
                return _cmd_doctor(args, store)
        elif args.command == "usage":
            return _cmd_usage(args, store)
        elif args.command == "test":
            return _cmd_test(args, store, color=color)
        elif args.command == "capabilities":
            return _cmd_capabilities(args)
        elif args.command == "scrape":
            return _cmd_scrape(args, store, color=color)
    except (ContextDevError, CredentialStorageUnavailableError, ValueError) as exc:
        print(_fmt(f"Error: {exc}", "31", color=color), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
