"""Secure OS credential storage abstraction (optional ``keyring`` backend)
and cross-platform (POSIX + Windows) inter-process lock for OAuth refresh rotation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from .models import CredentialStorageUnavailableError

SERVICE_NAME = "scrapy-context-dev"
OAUTH_SESSION_KEY = "oauth_session"
API_KEY_ENTRY = "api_key"

_IN_PROCESS_LOCK = threading.Lock()


@dataclass(frozen=True)
class StoredOAuthSession:
    """Persisted OAuth 2.0 session metadata and tokens (never logged)."""

    access_token: str
    refresh_token: str
    expires_at: float  # Unix timestamp (seconds, UTC)
    scope: str
    client_id: str
    organization_id: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> StoredOAuthSession | None:
        try:
            data = json.loads(raw)
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        at = data.get("access_token")
        rt = data.get("refresh_token")
        exp = data.get("expires_at")
        scope = data.get("scope")
        cid = data.get("client_id")
        org = data.get("organization_id")
        if (
            not isinstance(at, str)
            or not isinstance(rt, str)
            or not isinstance(exp, (int, float))
            or not isinstance(scope, str)
            or not isinstance(cid, str)
        ):
            return None
        return cls(
            access_token=at,
            refresh_token=rt,
            expires_at=float(exp),
            scope=scope,
            client_id=cid,
            organization_id=org if isinstance(org, str) else None,
        )


class CredentialStore(Protocol):
    """Abstract interface for secure credential persistence."""

    def get_api_key(self) -> str | None: ...
    def set_api_key(self, api_key: str) -> None: ...
    def delete_api_key(self) -> None: ...
    def get_oauth_session(self) -> StoredOAuthSession | None: ...
    def set_oauth_session(self, session: StoredOAuthSession) -> None: ...
    def delete_oauth_session(self) -> None: ...
    def backend_description(self) -> str: ...


class MemoryCredentialStore:
    """In-memory store for deterministic tests (never writes to disk)."""

    def __init__(self) -> None:
        self._api_key: str | None = None
        self._oauth: StoredOAuthSession | None = None

    def get_api_key(self) -> str | None:
        return self._api_key

    def set_api_key(self, api_key: str) -> None:
        self._api_key = api_key

    def delete_api_key(self) -> None:
        self._api_key = None

    def get_oauth_session(self) -> StoredOAuthSession | None:
        return self._oauth

    def set_oauth_session(self, session: StoredOAuthSession) -> None:
        self._oauth = session

    def delete_oauth_session(self) -> None:
        self._oauth = None

    def backend_description(self) -> str:
        return "in-memory (test)"


_TRUSTED_OS_BACKEND_HINTS: tuple[str, ...] = (
    "keyring.backends.macos",
    "keyring.backends.windows",
    "keyring.backends.secretservice",
    "keyring.backends.kwallet",
    "keyring.backends.libsecret",
    "winvault",
)


def _is_backend_secure(backend: Any) -> bool:
    """Validate that the active keyring backend is a trusted OS-native encrypted store."""
    cls_name = type(backend).__name__.lower()
    mod_name = type(backend).__module__.lower()
    full_name = f"{mod_name}.{cls_name}"

    # For ChainerBackend, inspect the highest-priority child that actually stores secrets
    if "chainer" in cls_name and hasattr(backend, "backends"):
        children = list(getattr(backend, "backends", ()))
        if not children:
            return False
        children.sort(key=lambda b: getattr(b, "priority", 0.0), reverse=True)
        return _is_backend_secure(children[0])

    # Explicitly reject fail, null, and plaintext backends
    if any(bad in full_name for bad in ("fail", "null", "plaintext")):
        return False

    try:
        from keyring.backends.fail import Keyring as FailKeyring

        if isinstance(backend, FailKeyring):
            return False
    except Exception:
        pass
    try:
        from keyring.backends.null import Keyring as NullKeyring

        if isinstance(backend, NullKeyring):
            return False
    except Exception:
        pass

    return any(hint in full_name for hint in _TRUSTED_OS_BACKEND_HINTS)


class KeyringCredentialStore:
    """OS-native secure credential store backed by optional ``keyring``."""

    def __init__(self, service_name: str = SERVICE_NAME) -> None:
        self._service_name = service_name
        self._keyring = self._load_secure_keyring()

    @staticmethod
    def _load_secure_keyring() -> object:
        try:
            import keyring
        except ImportError as exc:
            raise CredentialStorageUnavailableError(
                "Optional dependency 'keyring' is not installed. "
                "Install with `pip install 'scrapy-context-dev[auth]'` for secure OS credential "
                "storage, or set CONTEXT_DEV_API_KEY in your environment for headless/CI usage."
            ) from exc

        backend = keyring.get_keyring()
        if not _is_backend_secure(backend):
            raise CredentialStorageUnavailableError(
                f"No secure OS keyring backend available (detected: {type(backend).__name__}). "
                "In headless Linux/Docker/CI environments, use CONTEXT_DEV_API_KEY instead of "
                "plaintext file storage."
            )
        return keyring

    def backend_description(self) -> str:
        import keyring

        backend = keyring.get_keyring()
        return f"{type(backend).__module__}.{type(backend).__name__}"

    def get_api_key(self) -> str | None:
        import keyring
        from keyring.errors import KeyringError

        try:
            val = keyring.get_password(self._service_name, API_KEY_ENTRY)
        except KeyringError as exc:
            raise CredentialStorageUnavailableError(
                f"OS keyring is locked or denied access ({exc}). "
                "Unlock your OS keychain or set CONTEXT_DEV_API_KEY."
            ) from exc
        return val if isinstance(val, str) and val.strip() else None

    def set_api_key(self, api_key: str) -> None:
        import keyring
        from keyring.errors import KeyringError

        try:
            keyring.set_password(self._service_name, API_KEY_ENTRY, api_key)
        except KeyringError as exc:
            raise CredentialStorageUnavailableError(
                f"Could not save API key to OS keyring ({exc})."
            ) from exc

    def delete_api_key(self) -> None:
        import keyring
        from keyring.errors import KeyringError, PasswordDeleteError

        try:
            keyring.delete_password(self._service_name, API_KEY_ENTRY)
        except PasswordDeleteError:
            pass
        except KeyringError as exc:
            raise CredentialStorageUnavailableError(
                f"Could not delete API key from OS keyring ({exc})."
            ) from exc

    def get_oauth_session(self) -> StoredOAuthSession | None:
        import keyring
        from keyring.errors import KeyringError

        try:
            raw = keyring.get_password(self._service_name, OAUTH_SESSION_KEY)
        except KeyringError as exc:
            raise CredentialStorageUnavailableError(
                f"OS keyring is locked or denied access ({exc}). "
                "Unlock your OS keychain or run `scrapy-context auth login`."
            ) from exc
        if not isinstance(raw, str):
            return None
        return StoredOAuthSession.from_json(raw)

    def set_oauth_session(self, session: StoredOAuthSession) -> None:
        import keyring
        from keyring.errors import KeyringError

        try:
            keyring.set_password(self._service_name, OAUTH_SESSION_KEY, session.to_json())
        except KeyringError as exc:
            raise CredentialStorageUnavailableError(
                f"Could not save OAuth session to OS keyring ({exc})."
            ) from exc

    def delete_oauth_session(self) -> None:
        import keyring
        from keyring.errors import KeyringError, PasswordDeleteError

        try:
            keyring.delete_password(self._service_name, OAUTH_SESSION_KEY)
        except PasswordDeleteError:
            pass
        except KeyringError as exc:
            raise CredentialStorageUnavailableError(
                f"Could not delete OAuth session from OS keyring ({exc})."
            ) from exc


def try_get_default_store() -> CredentialStore | None:
    """Return ``KeyringCredentialStore`` if available and secure, else ``None``."""
    try:
        return KeyringCredentialStore()
    except CredentialStorageUnavailableError:
        return None


def _private_lock_dir() -> Path:
    """Return a user-owned private directory for lock files (avoids shared /tmp)."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    lock_dir = base / SERVICE_NAME
    lock_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.chmod(lock_dir, 0o700)
    return lock_dir


@contextlib.contextmanager
def cross_process_refresh_lock(
    lock_name: str = "oauth-refresh.lock",
    *,
    lock_dir: Path | None = None,
    timeout_seconds: float = 30.0,
) -> Iterator[None]:
    """Acquire an in-process thread lock plus a cross-platform (POSIX + Windows) file lock.

    - Uses a private user-owned directory (not shared ``/tmp``) to avoid symlink races.
    - Refuses symlinks (``O_NOFOLLOW`` on POSIX + explicit symlink check).
    - Contains zero credentials; lock is always released in ``finally``.
    """
    directory = lock_dir if lock_dir is not None else _private_lock_dir()
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / lock_name
    if lock_path.is_symlink():
        raise CredentialStorageUnavailableError(
            f"Refusing to use symlink lock file: {lock_path}"
        )

    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    with _IN_PROCESS_LOCK:
        fd = os.open(str(lock_path), flags, 0o600)
        try:
            if os.name == "posix":
                import fcntl

                deadline = time.monotonic() + timeout_seconds
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "Timed out waiting for cross-process OAuth refresh lock."
                            ) from exc
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    with contextlib.suppress(OSError):
                        fcntl.flock(fd, fcntl.LOCK_UN)
            elif os.name == "nt":
                import msvcrt

                # Lock byte 0 without writing first: Windows LockFile supports locking
                # beyond EOF, whereas writing before locking races with another process
                # holding a mandatory lock on byte 0 (PermissionError / Errno 13).
                deadline = time.monotonic() + timeout_seconds
                while True:
                    try:
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(
                                "Timed out waiting for cross-process OAuth refresh lock."
                            ) from exc
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    with contextlib.suppress(OSError):
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
            else:
                yield
        finally:
            os.close(fd)


@contextlib.asynccontextmanager
async def async_cross_process_refresh_lock(
    lock_name: str = "oauth-refresh.lock",
    *,
    lock_dir: Path | None = None,
    timeout_seconds: float = 30.0,
) -> AsyncIterator[None]:
    """Non-blocking asyncio variant of ``cross_process_refresh_lock``.

    Uses ``await asyncio.sleep(0.02)`` instead of blocking ``time.sleep`` and never holds a
    ``threading.Lock`` across an ``await`` boundary.
    """
    directory = lock_dir if lock_dir is not None else _private_lock_dir()
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / lock_name
    if lock_path.is_symlink():
        raise CredentialStorageUnavailableError(
            f"Refusing to use symlink lock file: {lock_path}"
        )

    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    fd = os.open(str(lock_path), flags, 0o600)
    try:
        if os.name == "posix":
            import fcntl

            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "Timed out waiting for cross-process OAuth refresh lock."
                        ) from exc
                    await asyncio.sleep(0.02)
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        elif os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout_seconds
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            "Timed out waiting for cross-process OAuth refresh lock."
                        ) from exc
                    await asyncio.sleep(0.02)
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        else:
            yield
    finally:
        os.close(fd)
