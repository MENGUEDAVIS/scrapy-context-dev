"""Multiprocess lock serialization, embedded HTML callback page security,
and CLI help/version/JSON tests for scrapy-context-dev.
"""

from __future__ import annotations

import json
import multiprocessing
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from scrapy_context_dev.cli import get_package_version
from scrapy_context_dev.cli import main as cli_main
from scrapy_context_dev.oauth import (
    DEFAULT_OAUTH_CLIENT_ID,
    OAuthConfig,
    render_callback_html,
    run_loopback_login,
)
from scrapy_context_dev.storage import MemoryCredentialStore, cross_process_refresh_lock


def _mp_worker(lock_dir_str: str, counter_file_str: str) -> None:
    """Separate spawned process that acquires cross_process_refresh_lock and increments counter."""
    lock_dir = Path(lock_dir_str)
    counter_file = Path(counter_file_str)
    with cross_process_refresh_lock("test-mp.lock", lock_dir=lock_dir, timeout_seconds=15.0):
        current = int(counter_file.read_text(encoding="utf-8"))
        time.sleep(0.05)  # amplify race window if lock were broken
        counter_file.write_text(str(current + 1), encoding="utf-8")


def test_cross_process_refresh_lock_serializes_spawned_processes(tmp_path: Path) -> None:
    counter_file = tmp_path / "counter.txt"
    counter_file.write_text("0", encoding="utf-8")
    lock_dir = tmp_path / "locks"

    ctx = multiprocessing.get_context("spawn")
    procs = [
        ctx.Process(target=_mp_worker, args=(str(lock_dir), str(counter_file)))
        for _ in range(4)
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=30)
        assert p.exitcode == 0

    assert int(counter_file.read_text(encoding="utf-8")) == 4


def test_render_callback_html_all_five_states_and_xss_escaping() -> None:
    for state in ("success", "denied", "error", "expired", "invalid"):
        doc = render_callback_html(state, detail="<script>alert(1)</script>")  # type: ignore[arg-type]
        assert "Scrapy Context Integration" in doc
        assert "Web Intelligence Lab" in doc
        assert "<script>alert(1)</script>" not in doc
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
        # Zero external assets or scripts
        assert "http://" not in doc
        assert "https://" not in doc
        assert "<script" not in doc.lower()


def test_loopback_callback_serves_security_headers_and_only_shows_success_after_storage() -> None:
    store = MemoryCredentialStore()
    cfg = OAuthConfig()  # uses DEFAULT_OAUTH_CLIENT_ID
    assert cfg.client_id == DEFAULT_OAUTH_CLIENT_ID

    observed: dict[str, object] = {}

    def browser(auth_url: str) -> None:
        qs = parse_qs(urlsplit(auth_url).query)
        uri, state = qs["redirect_uri"][0], qs["state"][0]

        def _hit() -> None:
            r_bad = httpx.get(f"{uri}?code=x&state=bad")
            observed["bad_status"] = r_bad.status_code
            observed["bad_csp"] = r_bad.headers.get("content-security-policy")
            observed["bad_cache"] = r_bad.headers.get("cache-control")
            observed["bad_body"] = r_bad.text

            r_ok = httpx.get(f"{uri}?code=good_code&state={state}")
            observed["ok_status"] = r_ok.status_code
            observed["ok_ct"] = r_ok.headers.get("content-type")
            observed["ok_body"] = r_ok.text

        import threading

        threading.Thread(target=_hit, daemon=True).start()

    with respx.mock(assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        router.post("https://www.context.dev/oauth2/token").mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "ctxt_oat_secret_token",
                    "refresh_token": "ctxt_ort_secret_refresh",
                    "expires_in": 3600,
                    "scope": "data:execute",
                },
            )
        )
        run_loopback_login(
            cfg, store, timeout_seconds=10.0, open_browser=False, on_authorize_url=browser
        )

    assert observed["bad_status"] == 400
    assert "default-src 'none'" in str(observed["bad_csp"])
    assert "no-store" in str(observed["bad_cache"])
    assert "Invalid or duplicate callback request" in str(observed["bad_body"])

    assert observed["ok_status"] == 200
    assert "text/html" in str(observed["ok_ct"])
    ok_body = str(observed["ok_body"])
    assert "You are connected to Context.dev" in ok_body
    # Never leak tokens or codes in HTML
    assert "ctxt_oat_secret_token" not in ok_body
    assert "ctxt_ort_secret_refresh" not in ok_body
    assert "good_code" not in ok_body


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["--version"],
        ["auth", "--help"],
        ["auth", "login", "--help"],
        ["auth", "logout", "--help"],
        ["auth", "status", "--help"],
        ["auth", "set-key", "--help"],
        ["auth", "remove-key", "--help"],
        ["auth", "doctor", "--help"],
        ["doctor", "--help"],
        ["usage", "--help"],
        ["test", "--help"],
    ],
)
def test_cli_help_and_version_exit_zero(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli_main(argv)
    assert exc_info.value.code == 0


def test_cli_version_and_json_diagnostics_and_no_color(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    store = MemoryCredentialStore()
    assert cli_main(["version"], store=store) == 0
    assert capsys.readouterr().out.strip() == get_package_version()

    assert cli_main(["doctor", "--json"], store=store) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["package_version"] == get_package_version()
    assert doc["auth"]["default_oauth_client_id"] == DEFAULT_OAUTH_CLIENT_ID
    assert "\033[" not in json.dumps(doc)
