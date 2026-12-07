"""Official Context.dev /v1/web/scrape capability catalog and credit estimation/budgeting.

Contract baseline: Context.dev OpenAPI 3.1.0 & docs.context.dev/account/credits.md (2026-12-07).
Estimates are client-side approximations based on published pricing; actual billed credits are
always read from ``key_metadata.credits_consumed`` / ``X-Credits-Used``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .models import ContextDevBudgetExceededError, EffectiveAuthMode

CAPABILITY_CONTRACT_DATE = "2026-12-07"


@dataclass(frozen=True)
class FormatCapability:
    """Published contract metadata for a ``/v1/web/scrape`` format."""

    name: str
    anonymous_supported: bool
    authenticated_supported: bool
    is_binary: bool
    extra_credits: int
    requires_params: str | None
    summary: str
    plan_note: str | None = None


SCRAPE_CAPABILITIES: dict[str, FormatCapability] = {
    "html": FormatCapability(
        name="html",
        anonymous_supported=True,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=0,
        requires_params=None,
        summary="Rendered DOM HTML after JavaScript execution.",
    ),
    "markdown": FormatCapability(
        name="markdown",
        anonymous_supported=True,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=0,
        requires_params=None,
        summary="Page content (or supported video transcript) converted to Markdown.",
    ),
    "screenshot": FormatCapability(
        name="screenshot",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=True,
        extra_credits=0,
        requires_params="screenshotParams (optional: area, format=png|jpeg|webp)",
        summary="Viewport, full-page, element, or rectangle capture as base64 image data URL.",
    ),
    "bytes": FormatCapability(
        name="bytes",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=True,
        extra_credits=0,
        requires_params=None,
        summary="Original HTTP response body as base64 + contentType (up to 50 MiB decoded).",
    ),
    "json": FormatCapability(
        name="json",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=4,
        requires_params="jsonParams.schema (required top-level object JSON Schema <= 50 KB)",
        summary=(
            "AI-powered structured JSON object matching your JSON Schema (+4 credits on success)."
        ),
    ),
    "images": FormatCapability(
        name="images",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=0,
        requires_params="imageParams (optional: enrich, dedupe)",
        summary="Image URLs and metadata found on the page (no automatic remote asset download).",
    ),
    "highlights": FormatCapability(
        name="highlights",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=1,
        requires_params="highlightsParams.query (required)",
        summary="Markdown excerpts relevant to a query (+1 credit when >= 1 passage returned).",
    ),
    "parse": FormatCapability(
        name="parse",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=0,
        requires_params="parseParams (custom CSS rules or prebuilt parser)",
        summary="Named fields extracted with custom CSS rules or a prebuilt parser.",
    ),
    "product": FormatCapability(
        name="product",
        anonymous_supported=False,
        authenticated_supported=True,
        is_binary=False,
        extra_credits=1,
        requires_params="productParams (optional: dedupeImages)",
        summary="E-commerce product details (+1 credit on successful product result).",
    ),
}

SUPPORTED_FORMATS: frozenset[str] = frozenset(SCRAPE_CAPABILITIES.keys())


@dataclass(frozen=True)
class CreditEstimate:
    """Client-side pre-flight credit estimate (never a server-enforced ceiling)."""

    auth_mode: EffectiveAuthMode
    estimated_min_credits: int
    base_credits: int
    modifier_credits: int
    paid_modifiers: tuple[str, ...]
    notes: tuple[str, ...]
    is_estimate: bool = True


def normalize_formats(formats: Iterable[str] | Mapping[str, Any] | None) -> dict[str, bool]:
    """Normalize format selections into ``{format_name: True}`` and reject unknown names."""
    if formats is None:
        return {"html": True}
    if isinstance(formats, Mapping):
        selected = {str(k).strip().lower(): bool(v) for k, v in formats.items() if bool(v)}
    else:
        selected = {str(item).strip().lower(): True for item in formats if str(item).strip()}
    unknown = sorted(set(selected.keys()) - SUPPORTED_FORMATS)
    if unknown:
        raise ValueError(
            f"Unsupported /v1/web/scrape format(s): {', '.join(unknown)}. "
            f"Supported formats: {', '.join(sorted(SUPPORTED_FORMATS))}."
        )
    if not selected:
        return {"html": True}
    return selected


def estimate_scrape_credits(
    auth_mode: EffectiveAuthMode,
    formats: Mapping[str, bool],
    *,
    has_actions: bool = False,
    has_pdf_ocr: bool = False,
) -> CreditEstimate:
    """Estimate minimum credit cost for a ``/v1/web/scrape`` call based on published pricing."""
    if auth_mode == "anonymous":
        return CreditEstimate(
            auth_mode="anonymous",
            estimated_min_credits=0,
            base_credits=0,
            modifier_credits=0,
            paid_modifiers=(),
            notes=("Keyless requests are never billed; only basic html and markdown are allowed.",),
        )

    base = 2 if has_actions else 1
    modifiers = 0
    paid_mods: list[str] = []
    notes: list[str] = []

    if has_actions:
        paid_mods.append("actions (base=2, paid plan required)")
        notes.append("Browser actions require a paid Context.dev plan and skip cache.")

    for fmt_name, enabled in sorted(formats.items()):
        if not enabled:
            continue
        cap = SCRAPE_CAPABILITIES.get(fmt_name)
        if cap is not None and cap.extra_credits > 0:
            modifiers += cap.extra_credits
            paid_mods.append(f"{fmt_name} (+{cap.extra_credits})")

    if has_pdf_ocr:
        notes.append("PDF OCR adds +1 credit per recovered page on fresh fetches (variable).")

    notes.append(
        "Client-side estimate only; actual billed credits are reported in "
        "key_metadata.credits_consumed."
    )
    return CreditEstimate(
        auth_mode=auth_mode,
        estimated_min_credits=base + modifiers,
        base_credits=base,
        modifier_credits=modifiers,
        paid_modifiers=tuple(paid_mods),
        notes=tuple(notes),
    )


@dataclass(frozen=True)
class CreditReservation:
    """In-flight budget reservation held while an authenticated request executes."""

    auth_mode: EffectiveAuthMode
    reserved_credits: int


class CreditBudgetTracker:
    """Explicit client-side budget guard with atomic in-flight reservation for concurrency."""

    def __init__(
        self,
        *,
        max_credits_per_request: int | None = None,
        max_credits_per_crawl: int | None = None,
        max_auth_requests: int | None = None,
    ) -> None:
        self.max_credits_per_request = max_credits_per_request
        self.max_credits_per_crawl = max_credits_per_crawl
        self.max_auth_requests = max_auth_requests
        self.actual_credits_used: int = 0
        self.estimated_credits_total: int = 0
        self.auth_requests_sent: int = 0
        self._in_flight_credits: int = 0
        self._in_flight_auth_requests: int = 0

    def check_before_request(self, estimate: CreditEstimate) -> None:
        """Raise ``ContextDevBudgetExceededError`` before sending a request that breaches limits."""
        if estimate.auth_mode == "anonymous":
            return

        total_reqs = self.auth_requests_sent + self._in_flight_auth_requests
        if self.max_auth_requests is not None and total_reqs >= self.max_auth_requests:
            raise ContextDevBudgetExceededError(
                f"Authenticated request limit reached ({total_reqs}/{self.max_auth_requests}).",
                estimated_credits=estimate.estimated_min_credits,
                actual_credits_used=self.actual_credits_used,
            )

        if (
            self.max_credits_per_request is not None
            and estimate.estimated_min_credits > self.max_credits_per_request
        ):
            raise ContextDevBudgetExceededError(
                f"Estimated request cost ({estimate.estimated_min_credits} credits) exceeds "
                f"CONTEXT_DEV_MAX_CREDITS_PER_REQUEST ({self.max_credits_per_request}).",
                estimated_credits=estimate.estimated_min_credits,
                actual_credits_used=self.actual_credits_used,
            )

        projected = (
            self.actual_credits_used + self._in_flight_credits + estimate.estimated_min_credits
        )
        if self.max_credits_per_crawl is not None and projected > self.max_credits_per_crawl:
            raise ContextDevBudgetExceededError(
                f"Projected crawl credits ({projected}) would exceed "
                f"CONTEXT_DEV_MAX_CREDITS_PER_CRAWL ({self.max_credits_per_crawl}; "
                f"actual used: {self.actual_credits_used}, reserved: {self._in_flight_credits}).",
                estimated_credits=estimate.estimated_min_credits,
                actual_credits_used=self.actual_credits_used,
            )

    def reserve_before_request(self, estimate: CreditEstimate) -> CreditReservation:
        """Synchronously check and reserve budget before awaiting network I/O (prevents TOCTOU)."""
        self.check_before_request(estimate)
        if estimate.auth_mode == "anonymous":
            return CreditReservation(auth_mode="anonymous", reserved_credits=0)
        reserved = max(0, estimate.estimated_min_credits)
        self._in_flight_credits += reserved
        self._in_flight_auth_requests += 1
        return CreditReservation(auth_mode=estimate.auth_mode, reserved_credits=reserved)

    def release_reservation(self, reservation: CreditReservation) -> None:
        """Release an in-flight reservation when a request fails before being billed."""
        if reservation.auth_mode == "anonymous":
            return
        self._in_flight_credits = max(0, self._in_flight_credits - reservation.reserved_credits)
        self._in_flight_auth_requests = max(0, self._in_flight_auth_requests - 1)

    def settle_reservation(
        self, reservation: CreditReservation, *, actual_credits: int | None
    ) -> None:
        """Convert an in-flight reservation into actual settled usage."""
        self.release_reservation(reservation)
        self.record_completed_request(
            auth_mode=reservation.auth_mode,
            estimated_credits=reservation.reserved_credits,
            actual_credits=actual_credits,
        )

    def record_completed_request(
        self,
        *,
        auth_mode: EffectiveAuthMode,
        estimated_credits: int,
        actual_credits: int | None,
    ) -> None:
        if auth_mode == "anonymous":
            return
        self.auth_requests_sent += 1
        self.estimated_credits_total += max(0, estimated_credits)
        if actual_credits is not None and actual_credits >= 0:
            self.actual_credits_used += actual_credits
        else:
            self.actual_credits_used += max(0, estimated_credits)
