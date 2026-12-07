"""Opt-in structured filesystem export for scraped pages and metadata."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .models import ContextDevMetadata

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _sanitize_segment(raw: str, *, fallback: str, max_len: int = 64) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("-", raw).strip(".-_")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:max_len]


def save_scrape_bundle(
    output_dir: str | Path,
    *,
    url: str,
    html: str,
    metadata: ContextDevMetadata,
    timestamp: datetime | None = None,
) -> Path:
    """Persist a structured bundle for a scraped page under ``output_dir``.

    Directory layout::

        <output_dir>/
          <hostname>/
            <YYYYMMDD-HHMMSS>_<slug>/
              page.html
              page.md             (only when metadata.markdown is present)
              metadata.json
              extra_formats.json  (only when metadata.extra_formats is present)

    Returns the created bundle directory ``Path``.
    """
    base = Path(output_dir).expanduser().resolve()
    parsed = urlsplit(metadata.final_url or url)
    host_dir = _sanitize_segment(parsed.hostname or "unknown-host", fallback="unknown-host")
    raw_path = parsed.path.strip("/") or "index"
    slug = _sanitize_segment(raw_path.replace("/", "_"), fallback="page", max_len=48)
    ts = (timestamp or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")

    target_dir = base / host_dir / f"{ts}_{slug}"
    counter = 1
    while target_dir.exists():
        target_dir = base / host_dir / f"{ts}_{slug}_{counter}"
        counter += 1

    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "page.html").write_text(html, encoding="utf-8")

    files_written = ["page.html"]
    if metadata.markdown is not None:
        (target_dir / "page.md").write_text(metadata.markdown, encoding="utf-8")
        files_written.append("page.md")

    if metadata.extra_formats:
        (target_dir / "extra_formats.json").write_text(
            json.dumps(dict(metadata.extra_formats), indent=2, ensure_ascii=False, default=str),
            encoding="utf-8",
        )
        files_written.append("extra_formats.json")

    meta_payload: dict[str, Any] = {
        "requested_url": url,
        "final_url": metadata.final_url,
        "saved_at": (timestamp or datetime.now(UTC)).isoformat(),
        "auth_mode_used": metadata.auth_mode_used,
        "request_id": metadata.request_id,
        "provider_status_code": metadata.provider_status_code,
        "status_is_synthetic": metadata.status_is_synthetic,
        "html_fidelity": metadata.html_fidelity,
        "html_bytes": len(html.encode("utf-8")),
        "markdown_chars": len(metadata.markdown) if metadata.markdown is not None else 0,
        "cache_status": metadata.cache_status,
        "cache_age_ms": metadata.cache_age_ms,
        "retries_taken": metadata.retries_taken,
        "credits_consumed": metadata.credits_consumed,
        "credits_remaining": metadata.credits_remaining,
        "rate_limit": {
            "limit": metadata.rate_limit.limit,
            "remaining": metadata.rate_limit.remaining,
            "reset_at": (
                metadata.rate_limit.reset_at.isoformat()
                if metadata.rate_limit.reset_at is not None
                else None
            ),
            "mode": metadata.rate_limit.mode,
        },
        "page_metadata": dict(metadata.page_metadata) if metadata.page_metadata else None,
        "extra_formats_keys": sorted(metadata.extra_formats.keys())
        if metadata.extra_formats
        else [],
        "files": files_written + ["metadata.json"],
    }
    (target_dir / "metadata.json").write_text(
        json.dumps(meta_payload, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    return target_dir
