"""OAuth 2.0 PKCE loopback, rotating refresh token, concurrency, keyring,
and CLI tests for scrapy-context-dev.
"""

from __future__ import annotations

import asyncio
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from scrapy_context_dev import (
    AsyncContextDevScraper,
    ContextDevError,
    ContextDevReauthRequiredError,
    CredentialStorageUnavailableError,
    KeyringCredentialStore,
    MemoryCredentialStore,
    OAuthConfig,
    OAuthTokenManager,
    StoredOAuthSession,
    generate_pkce_pair,
    run_loopback_login,
)
from scrapy_context_dev.cli import main as cli_main

TOKEN_URL = "https://www.context.dev/oauth2/token"
REVOKE_URL = "https://www.context.dev/oauth2/revoke"
SCRAPE_URL = "https://api.context.dev/v1/web/scrape"


def test_pkce_pair_conforms_to_rfc7636() -> None:
    p = generate_pkce_pair()
    assert 43 <= len(p.code_verifier) <= 128
    assert "=" not in p.code_challenge
    assert len(p.state) >= 24


def test_loopback_oauth_login_success_and_replay_protection() -> None:
    store = MemoryCredentialStore()
    cfg = OAuthConfig(client_id="ctxt_app_test123", scope="data:execute")
    captured_replay_status: list[int] = []

    def simulate_browser(auth_url: str) -> None:
        parsed = urlsplit(auth_url)
        qs = parse_qs(parsed.query)
        assert qs["code_challenge_method"] == ["S256"]
        assert qs["client_id"] == ["ctxt_app_test123"]
        assert qs["scope"] == ["data:execute"]
        redirect_uri = qs["redirect_uri"][0]
        state = qs["state"][0]

        def _hit() -> None:
            # 1. Invalid state must be rejected with 400
            r_bad = httpx.get(f"{redirect_uri}?code=xyz&state=wrong_state")
            assert r_bad.status_code == 400
            # 2. Valid callback succeeds
            r_ok = httpx.get(f"{redirect_uri}?code=auth_code_1&state={state}")
            assert r_ok.status_code == 200
            # 3. Replay attempt (if server still shutting down) must not return 200
            try:
                r_dup = httpx.get(f"{redirect_uri}?code=auth_code_2&state={state}")
                captured_replay_status.append(r_dup.status_code)
            except httpx.HTTPError:
                pass

        threading.Thread(target=_hit, daemon=True).start()

    with respx.mock(assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        token_route = router.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "ctxt_oat_initial",
                    "refresh_token": "ctxt_ort_initial",
                    "expires_in": 3600,
                    "scope": "data:execute",
                    "organization_id": "org_123",
                },
            )
        )
        session = run_loopback_login(
            cfg,
            store,
            timeout_seconds=10.0,
            open_browser=False,
            on_authorize_url=simulate_browser,
        )

    assert session.access_token == "ctxt_oat_initial"
    assert session.refresh_token == "ctxt_ort_initial"
    assert session.organization_id == "org_123"
    assert store.get_oauth_session() == session
    assert token_route.call_count == 1
    # Verify NO client_secret was sent (public client)
    assert b"client_secret" not in token_route.calls[0].request.content
    assert b"code_verifier=" in token_route.calls[0].request.content
    assert all(code != 200 for code in captured_replay_status)


def test_loopback_oauth_access_denied_and_expired_code() -> None:
    store = MemoryCredentialStore()
    cfg = OAuthConfig(client_id="ctxt_app_test123")

    def deny_browser(auth_url: str) -> None:
        qs = parse_qs(urlsplit(auth_url).query)
        uri, state = qs["redirect_uri"][0], qs["state"][0]
        threading.Thread(
            target=lambda: httpx.get(f"{uri}?error=access_denied&state={state}"),
            daemon=True,
        ).start()

    with pytest.raises(ContextDevError, match="access_denied"):
        run_loopback_login(
            cfg, store, timeout_seconds=5.0, open_browser=False, on_authorize_url=deny_browser
        )

    def approve_expired(auth_url: str) -> None:
        qs = parse_qs(urlsplit(auth_url).query)
        uri, state = qs["redirect_uri"][0], qs["state"][0]
        threading.Thread(
            target=lambda: httpx.get(f"{uri}?code=expired_code&state={state}"),
            daemon=True,
        ).start()

    with respx.mock(assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        router.post(TOKEN_URL).mock(
            return_value=httpx.Response(400, json={"error": "invalid_grant"})
        )
        with pytest.raises(ContextDevError, match="invalid_grant"):
            run_loopback_login(
                cfg,
                store,
                timeout_seconds=5.0,
                open_browser=False,
                on_authorize_url=approve_expired,
            )


@pytest.mark.asyncio
async def test_concurrent_oauth_refresh_rotates_atomically_once() -> None:
    store = MemoryCredentialStore()
    store.set_oauth_session(
        StoredOAuthSession(
            access_token="ctxt_oat_old",
            refresh_token="ctxt_ort_v1",
            expires_at=time.time() - 10,  # expired
            scope="data:execute",
            client_id="ctxt_app_test",
        )
    )
    mgr = OAuthTokenManager(store)

    with respx.mock:
        route = respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "ctxt_oat_v2",
                    "refresh_token": "ctxt_ort_v2",
                    "expires_in": 3600,
                    "scope": "data:execute",
                },
            )
        )
        tokens = await asyncio.gather(*(mgr.get_access_token() for _ in range(5)))

    assert tokens == ["ctxt_oat_v2"] * 5
    assert route.call_count == 1
    saved = store.get_oauth_session()
    assert saved is not None and saved.refresh_token == "ctxt_ort_v2"


@pytest.mark.asyncio
async def test_oauth_401_refreshes_once_and_revoked_raises_reauth() -> None:
    store = MemoryCredentialStore()
    store.set_oauth_session(
        StoredOAuthSession(
            access_token="ctxt_oat_stale",
            refresh_token="ctxt_ort_1",
            expires_at=time.time() + 3600,
            scope="data:execute",
            client_id="ctxt_app_test",
        )
    )

    with respx.mock:
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "ctxt_oat_fresh",
                    "refresh_token": "ctxt_ort_2",
                    "expires_in": 3600,
                    "scope": "data:execute",
                },
            )
        )
        scrape_route = respx.post(SCRAPE_URL).mock(
            side_effect=[
                httpx.Response(401, json={"error_code": "UNAUTHORIZED"}),
                httpx.Response(
                    200,
                    json={
                        "url": "https://example.com/",
                        "request_id": "req-oa",
                        "html": {"requested": True, "success": True, "data": "<h1>OK</h1>"},
                    },
                ),
            ]
        )
        scraper = AsyncContextDevScraper(
            auth_mode="oauth", credential_store=store, max_retries=0
        )
        html, meta = await scraper.scrape("https://example.com")
        await scraper.aclose()

    assert html == "<h1>OK</h1>"
    assert meta.auth_mode_used == "oauth"
    assert scrape_route.call_count == 2
    assert scrape_route.calls[1].request.headers.get("Authorization") == "Bearer ctxt_oat_fresh"

    # Now simulate revoked refresh token -> ContextDevReauthRequiredError (NO anonymous fallback)
    store.set_oauth_session(
        StoredOAuthSession(
            access_token="ctxt_oat_dead",
            refresh_token="ctxt_ort_revoked",
            expires_at=time.time() - 5,
            scope="data:execute",
            client_id="ctxt_app_test",
        )
    )
    with respx.mock:
        respx.post(TOKEN_URL).mock(
            return_value=httpx.Response(400, json={"error": "invalid_grant"})
        )
        scraper2 = AsyncContextDevScraper(
            auth_mode="oauth", credential_store=store, max_retries=0
        )
        with pytest.raises(ContextDevReauthRequiredError):
            await scraper2.scrape("https://example.com")
        await scraper2.aclose()


@pytest.mark.asyncio
async def test_revoke_logout_and_anonymous_isolation_from_stored_oauth() -> None:
    store = MemoryCredentialStore()
    store.set_api_key("ctxt_stored_api_key")
    store.set_oauth_session(
        StoredOAuthSession(
            access_token="ctxt_oat_live",
            refresh_token="ctxt_ort_live",
            expires_at=time.time() + 3600,
            scope="data:execute",
            client_id="ctxt_app_test",
        )
    )

    # Anonymous mode MUST ignore both stored API key and stored OAuth session
    with respx.mock:
        route = respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "url": "https://example.com/",
                    "request_id": "req-anon",
                    "html": {"requested": True, "success": True, "data": "<p>anon</p>"},
                },
            )
        )
        anon = AsyncContextDevScraper(auth_mode="anonymous", credential_store=store, max_retries=0)
        _, meta = await anon.scrape("https://example.com")
        await anon.aclose()
    assert meta.auth_mode_used == "anonymous"
    assert "Authorization" not in route.calls[0].request.headers

    # Logout revokes remotely then deletes local session
    mgr = OAuthTokenManager(store)
    with respx.mock:
        rev = respx.post(REVOKE_URL).mock(return_value=httpx.Response(200))
        ok = await mgr.revoke_and_logout()
    assert ok is True
    assert rev.call_count == 1
    assert store.get_oauth_session() is None


def test_insecure_or_missing_keyring_raises_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    real_import = builtins.__import__

    def _no_keyring(name: str, *args: object, **kwargs: object) -> object:
        if name == "keyring":
            raise ImportError("No module named 'keyring'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _no_keyring)
    with pytest.raises(CredentialStorageUnavailableError, match="scrapy-context-dev\\[auth\\]"):
        KeyringCredentialStore()


def test_cli_auth_set_remove_status_doctor_and_usage(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = MemoryCredentialStore()
    monkeypatch.delenv("CONTEXT_DEV_API_KEY", raising=False)
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": "ctxt_secret_cli_key")

    assert cli_main(["auth", "set-key"], store=store) == 0
    assert store.get_api_key() == "ctxt_secret_cli_key"
    out = capsys.readouterr().out
    assert "ctxt_secret_cli_key" not in out  # never echo secret

    assert cli_main(["auth", "status"], store=store) == 0
    assert "Stored API key: present" in capsys.readouterr().out

    assert cli_main(["auth", "remove-key"], store=store) == 0
    assert store.get_api_key() is None

    assert cli_main(["auth", "doctor"], store=store) == 0
    assert "Scrapy:" in capsys.readouterr().out

    assert cli_main(["usage", "--mode", "anonymous"], store=store) == 0
    assert "no organization credit balance" in capsys.readouterr().out


def test_cli_keyless_unavailable_shows_auth_login_hint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = MemoryCredentialStore()
    with respx.mock:
        respx.post(SCRAPE_URL).mock(
            return_value=httpx.Response(
                401,
                json={
                    "message": "Keyless access isn't available for this request.",
                    "error_code": "KEYLESS_UNAVAILABLE",
                    "signup_url": "https://www.context.dev/signup",
                },
            )
        )
        rc = cli_main(["test", "--mode", "anonymous", "--url", "https://example.com"], store=store)
    assert rc == 1
    err = capsys.readouterr().err
    assert "KEYLESS_UNAVAILABLE" in err
    assert "scrapy-context auth login" in err
    assert "CONTEXT_DEV_API_KEY" in err
