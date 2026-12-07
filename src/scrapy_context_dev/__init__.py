"""Independent Scrapy 2.20+ Download Handler for Context.dev."""

from .client import AsyncContextDevScraper
from .export import save_scrape_bundle
from .handler import ContextDevDownloadHandler
from .models import (
    AuthMode,
    ContextDevAPIError,
    ContextDevConfigurationError,
    ContextDevError,
    ContextDevMetadata,
    ContextDevReauthRequiredError,
    ContextDevResponseTooLargeError,
    ContextDevTargetError,
    ContextDevUnsupportedRequestError,
    CredentialStorageUnavailableError,
    EffectiveAuthMode,
    RateLimitInfo,
    validate_target_url,
)
from .oauth import OAuthConfig, OAuthTokenManager, generate_pkce_pair, run_loopback_login
from .storage import (
    CredentialStore,
    KeyringCredentialStore,
    MemoryCredentialStore,
    StoredOAuthSession,
)

__all__ = [
    "AsyncContextDevScraper",
    "AuthMode",
    "ContextDevAPIError",
    "ContextDevConfigurationError",
    "ContextDevDownloadHandler",
    "ContextDevError",
    "ContextDevMetadata",
    "ContextDevReauthRequiredError",
    "ContextDevResponseTooLargeError",
    "ContextDevTargetError",
    "ContextDevUnsupportedRequestError",
    "CredentialStorageUnavailableError",
    "CredentialStore",
    "EffectiveAuthMode",
    "KeyringCredentialStore",
    "MemoryCredentialStore",
    "OAuthConfig",
    "OAuthTokenManager",
    "RateLimitInfo",
    "StoredOAuthSession",
    "generate_pkce_pair",
    "run_loopback_login",
    "save_scrape_bundle",
    "validate_target_url",
]
