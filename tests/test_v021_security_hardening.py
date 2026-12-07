"""Security hardening regression tests for v0.2.1 red-team findings."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from pathlib import Path

import httpx
import pytest
import respx

from scrapy_context_dev import (
    AsyncContextDevScraper,
    ContextDevBudgetExceededError,
    ContextDevConfigurationError,
    ContextDevUnsupportedRequestError,
    CreditBudgetTracker,
    MemoryCredentialStore,
    OAuthConfig,
    decode_bytes_payload,
    run_loopback_login,
    validate_target_url,
)
from scrapy_context_dev.cli import main as cli_main
from scrapy_context_dev.storage import _is_backend_secure, async_cross_process_refresh_lock

SCRAPE_URL = "https://api.context.dev/v1/web/scrape"


@pytest.mark.asyncio
async def test_concurrent_budget_reservation_prevents_toctou() -> None:
    """10 simultaneous coroutines with max_auth_requests=2 must send at most 2 HTTP calls."""
    tracker = CreditBudgetTracker(max_auth_requests=2, max_credits_per_crawl=2)
    with respx.mock as router:

        async def _slow_ok(request: httpx.Request) -> httpx.Response:
            await asyncio.sleep(0.05)
            return httpx.Response(
                200,
                json={
                    "url": "https://example.com/",
                    "request_id": "req-conc",
                    "html": {"requested": True, "success": True, "data": "<p>ok</p>"},
                    "key_metadata": {"credits_consumed": 1, "credits_remaining": 99},
                },
            )

        route = router.post(SCRAPE_URL).mock(side_effect=_slow_ok)
        scraper = AsyncContextDevScraper(auth_mode="api_key", api_key="ctxt_secret_test")

        async def _one() -> str:
            try:
                await scraper.scrape("https://example.com/", budget_tracker=tracker)
                return "ok"
            except ContextDevBudgetExceededError:
                return "blocked"

        outcomes = await asyncio.gather(*(_one() for _ in range(10)))
        await scraper.aclose()

    assert route.call_count == 2
    assert outcomes.count("ok") == 2
    assert outcomes.count("blocked") == 8
    assert tracker.actual_credits_used == 2


def test_service_url_requires_https_and_disables_redirects() -> None:
    with pytest.raises(ContextDevConfigurationError, match="HTTPS is required"):
        AsyncContextDevScraper(
            auth_mode="api_key",
            api_key="ctxt_secret_test",
            base_url="http://attacker.example.com/v1",
        )

    # Loopback HTTP allowed for local tests; redirects explicitly disabled
    local_scraper = AsyncContextDevScraper(
        auth_mode="anonymous",
        base_url="http://127.0.0.1:9999/v1",
    )
    assert local_scraper._client.follow_redirects is False


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
    ],
)
def test_ssrf_blocks_non_canonical_and_mapped_ips(bad_url: str) -> None:
    with pytest.raises(ContextDevUnsupportedRequestError):
        validate_target_url(bad_url, block_private_urls=True)


def test_svg_export_is_neutralized_to_bin() -> None:
    svg_b64 = base64.b64encode(b"<svg><script>alert(1)</script></svg>").decode("ascii")
    decoded = decode_bytes_payload(content_type="image/svg+xml", base64_data=svg_b64)
    assert decoded.extension == ".bin"


def test_keyring_whitelist_and_chainer_priority_enforcement() -> None:
    class FakeJsonFileKeyring:
        priority = 9.0

    class FakeMacKeyring:
        priority = 5.0

    FakeMacKeyring.__module__ = "keyring.backends.macOS"

    class FakeChainerBackend:
        def __init__(self, backends: list[object]) -> None:
            self.backends = backends

    # Unknown third-party backend must be rejected
    assert _is_backend_secure(FakeJsonFileKeyring()) is False
    # Trusted OS backend accepted
    assert _is_backend_secure(FakeMacKeyring()) is True
    # Chainer where highest-priority backend is untrusted must be rejected
    chainer_bad = FakeChainerBackend([FakeMacKeyring(), FakeJsonFileKeyring()])
    assert _is_backend_secure(chainer_bad) is False
    # Chainer where highest-priority backend is trusted is accepted
    FakeMacKeyring.priority = 10.0
    assert _is_backend_secure(FakeChainerBackend([FakeMacKeyring(), FakeJsonFileKeyring()])) is True


@pytest.mark.asyncio
async def test_async_refresh_lock_does_not_block_event_loop(tmp_path: Path) -> None:
    counter = 0

    async def _worker() -> None:
        nonlocal counter
        async with async_cross_process_refresh_lock("async-test.lock", lock_dir=tmp_path):
            cur = counter
            await asyncio.sleep(0.01)
            counter = cur + 1

    await asyncio.gather(*(_worker() for _ in range(4)))
    assert counter == 4


def test_oauth_loopback_rejects_dns_rebinding_host_header() -> None:
    store = MemoryCredentialStore()
    cfg = OAuthConfig(client_id="ctxt_app_test")
    status_holder: dict[str, int] = {}

    def _probe(auth_url: str) -> None:
        from urllib.parse import parse_qs, urlsplit

        qs = parse_qs(urlsplit(auth_url).query)
        redirect_uri = qs["redirect_uri"][0]
        state = qs["state"][0]

        def _send() -> None:
            # 1. Spoofed Host header (DNS rebinding) must be rejected with 403
            r_bad = httpx.get(
                f"{redirect_uri}?state={state}&error=access_denied",
                headers={"Host": "evil.attacker.com:12345"},
                timeout=5.0,
            )
            status_holder["rebinding_status"] = r_bad.status_code
            # 2. Clean cancellation with genuine Host to terminate server cleanly
            httpx.get(f"{redirect_uri}?state={state}&error=access_denied", timeout=5.0)

        threading.Thread(target=_send, daemon=True).start()

    with pytest.raises(Exception, match="access_denied"):
        run_loopback_login(
            cfg, store, timeout_seconds=10.0, open_browser=False, on_authorize_url=_probe
        )

    assert status_holder["rebinding_status"] == 403


def test_cli_doctor_reports_tls_and_pqc_status(capsys: pytest.CaptureFixture[str]) -> None:
    store = MemoryCredentialStore()
    assert cli_main(["doctor", "--json"], store=store) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "tls" in payload
    assert "openssl_version" in payload["tls"]
    assert isinstance(payload["tls"]["tls13_supported"], bool)
    assert isinstance(payload["tls"]["pqc_hybrid_kem_supported"], bool)


def test_cli_doctor_handles_locked_keyring_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    from scrapy_context_dev import CredentialStorageUnavailableError

    class LockedStore(MemoryCredentialStore):
        def get_api_key(self) -> str | None:
            raise CredentialStorageUnavailableError("Keychain Access Denied (-128)")

        def get_oauth_session(self) -> None:
            raise CredentialStorageUnavailableError("Keychain Access Denied (-128)")

    rc = cli_main(["doctor", "--json"], store=LockedStore())
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["auth"]["keyring_locked"] is True
    assert "Keychain Access Denied" in payload["auth"]["keyring_error"]

    rc_text = cli_main(["auth", "status"], store=LockedStore())
    assert rc_text == 0
    out_text = capsys.readouterr().out
    assert "locked / access denied" in out_text
