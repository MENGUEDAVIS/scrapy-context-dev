"""Opt-in structured & binary filesystem export for scraped pages and metadata.

Guarantees:
- Only writes files corresponding to actual successful extraction outputs.
- Atomic writes (temp file + fsync + os.replace) with SHA-256 checksums in ``metadata.json``.
- Strict MIME + magic-byte validation and bounded base64 decoding for binary formats.
- Path traversal, symbolic link, and concurrent non-overwrite protections.
- Never downloads remote third-party image/asset URLs automatically.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .artifacts import (
    DEFAULT_MAX_ARTIFACT_BYTES,
    ArtifactRecord,
    atomic_write_bytes,
    atomic_write_text,
    decode_bytes_payload,
    decode_screenshot_data_url,
    ensure_no_symlink_in_path,
)
from .models import ContextDevArtifactError, ContextDevMetadata

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def _sanitize_segment(raw: str, *, fallback: str, max_len: int = 64) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("-", raw).strip(".-_")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:max_len]


def _create_unique_bundle_dir(base: Path, host_dir: str, ts: str, slug: str) -> Path:
    """Create a unique, symlink-safe bundle directory without silent overwrites."""
    if base.is_symlink():
        raise ContextDevArtifactError(f"Refusing to export into symbolic link: {base}")
    base.mkdir(parents=True, exist_ok=True)
    host_path = base / host_dir
    ensure_no_symlink_in_path(host_path, stop_at=base)
    host_path.mkdir(exist_ok=True)

    candidate = host_path / f"{ts}_{slug}"
    for attempt in range(100):
        try:
            ensure_no_symlink_in_path(candidate, stop_at=base)
            candidate.mkdir(exist_ok=False)
            if not candidate.resolve().is_relative_to(base.resolve()):
                raise ContextDevArtifactError("Resolved export directory escapes output_dir.")
            return candidate
        except FileExistsError:
            suffix = str(attempt + 1) if attempt < 10 else secrets.token_hex(4)
            candidate = host_path / f"{ts}_{slug}_{suffix}"
    raise ContextDevArtifactError("Could not allocate a unique export bundle directory.")


def save_scrape_bundle(
    output_dir: str | Path,
    *,
    url: str,
    html: str,
    metadata: ContextDevMetadata,
    timestamp: datetime | None = None,
    max_artifact_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
) -> Path:
    """Persist a structured bundle for a scraped page under ``output_dir``.

    Directory layout (only files for actual successful outputs are created)::

        <output_dir>/
          <hostname>/
            <YYYYMMDD-HHMMSS>_<slug>/
              page.html
              page.md               (if markdown succeeded)
              screenshot.<ext>      (if screenshot succeeded; .png/.jpg/.webp)
              document.<ext>        (if bytes succeeded; MIME-validated extension)
              extracted.json        (if structured json extraction succeeded)
              images.json           (if images succeeded; URLs/metadata only)
              highlights.json       (if highlights succeeded)
              parsed.json           (if parse succeeded)
              product.json          (if product succeeded)
              extra_formats.json    (if other non-empty raw format fields exist)
              metadata.json         (always written with SHA-256 artifact manifest)

    Returns the created bundle directory ``Path``.
    """
    base = Path(output_dir).expanduser().resolve()
    parsed_url = urlsplit(metadata.final_url or url)
    host_dir = _sanitize_segment(parsed_url.hostname or "unknown-host", fallback="unknown-host")
    raw_path = parsed_url.path.strip("/") or "index"
    slug = _sanitize_segment(raw_path.replace("/", "_"), fallback="page", max_len=48)
    ts_dt = timestamp or datetime.now(UTC)
    ts = ts_dt.strftime("%Y%m%d-%H%M%S")

    target_dir = _create_unique_bundle_dir(base, host_dir, ts, slug)
    artifacts: list[ArtifactRecord] = []

    def _record_text(filename: str, text: str, mime: str, source_format: str) -> None:
        digest = atomic_write_text(target_dir / filename, text)
        artifacts.append(
            ArtifactRecord(
                filename=filename,
                sha256=digest,
                size_bytes=len(text.encode("utf-8")),
                mime_type=mime,
                source_format=source_format,
            )
        )

    def _record_bytes(filename: str, raw: bytes, mime: str, source_format: str) -> None:
        digest = atomic_write_bytes(target_dir / filename, raw)
        artifacts.append(
            ArtifactRecord(
                filename=filename,
                sha256=digest,
                size_bytes=len(raw),
                mime_type=mime,
                source_format=source_format,
            )
        )

    # 1. Rendered HTML (if non-empty)
    if html:
        _record_text("page.html", html, "text/html", "html")

    # 2. Markdown
    if metadata.markdown is not None:
        _record_text("page.md", metadata.markdown, "text/markdown", "markdown")

    # 3. Binary screenshot (base64 data URL -> validated image file)
    if metadata.screenshot_data_url:
        decoded_shot = decode_screenshot_data_url(
            metadata.screenshot_data_url, max_bytes=max_artifact_bytes
        )
        _record_bytes(
            f"screenshot{decoded_shot.extension}",
            decoded_shot.data,
            decoded_shot.mime_type,
            "screenshot",
        )

    # 4. Binary original bytes (contentType + base64 -> MIME-validated file)
    if metadata.bytes_base64 and metadata.bytes_content_type:
        decoded_bin = decode_bytes_payload(
            content_type=metadata.bytes_content_type,
            base64_data=metadata.bytes_base64,
            max_bytes=max_artifact_bytes,
        )
        _record_bytes(
            f"document{decoded_bin.extension}",
            decoded_bin.data,
            decoded_bin.mime_type,
            "bytes",
        )

    # 5. Structured JSON extraction (note: empty dict {} is still a valid successful result!)
    if metadata.extracted_json is not None and (
        metadata.json_outcome is None or metadata.json_outcome.success is True
    ):
        _record_text(
            "extracted.json",
            json.dumps(dict(metadata.extracted_json), indent=2, ensure_ascii=False, default=str),
            "application/json",
            "json",
        )

    # 6. Images metadata (never auto-downloads remote third-party URLs)
    if metadata.images is not None:
        _record_text(
            "images.json",
            json.dumps(
                [dict(img) for img in metadata.images], indent=2, ensure_ascii=False, default=str
            ),
            "application/json",
            "images",
        )

    # 7. Highlights
    if metadata.highlights is not None:
        _record_text(
            "highlights.json",
            json.dumps(list(metadata.highlights), indent=2, ensure_ascii=False, default=str),
            "application/json",
            "highlights",
        )

    # 8. Custom / prebuilt parsed fields
    if metadata.parsed is not None:
        _record_text(
            "parsed.json",
            json.dumps(metadata.parsed, indent=2, ensure_ascii=False, default=str),
            "application/json",
            "parse",
        )

    # 9. Product extraction
    if metadata.product is not None:
        _record_text(
            "product.json",
            json.dumps(dict(metadata.product), indent=2, ensure_ascii=False, default=str),
            "application/json",
            "product",
        )

    # 10. Any remaining unrecognized extra format fields
    if metadata.extra_formats:
        _record_text(
            "extra_formats.json",
            json.dumps(dict(metadata.extra_formats), indent=2, ensure_ascii=False, default=str),
            "application/json",
            "extra_formats",
        )

    outcomes_dict = (
        {
            name: {
                "requested": out.requested,
                "success": out.success,
                "is_truncated": out.is_truncated,
                "error_code": out.error_code,
                "message": out.message,
            }
            for name, out in metadata.format_outcomes.items()
        }
        if metadata.format_outcomes
        else None
    )

    meta_payload: dict[str, Any] = {
        "requested_url": url,
        "final_url": metadata.final_url,
        "saved_at": ts_dt.isoformat(),
        "auth_mode_used": metadata.auth_mode_used,
        "request_id": metadata.request_id,
        "provider_status_code": metadata.provider_status_code,
        "status_is_synthetic": metadata.status_is_synthetic,
        "is_partial": metadata.is_partial,
        "html_fidelity": metadata.html_fidelity,
        "html_bytes": len(html.encode("utf-8")),
        "markdown_chars": len(metadata.markdown) if metadata.markdown is not None else 0,
        "cache_status": metadata.cache_status,
        "cache_age_ms": metadata.cache_age_ms,
        "retries_taken": metadata.retries_taken,
        "estimated_credits": metadata.estimated_credits,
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
        "format_outcomes": outcomes_dict,
        "extra_formats_keys": sorted(metadata.extra_formats.keys())
        if metadata.extra_formats
        else [],
        "artifacts": [
            {
                "filename": rec.filename,
                "sha256": rec.sha256,
                "size_bytes": rec.size_bytes,
                "mime_type": rec.mime_type,
                "source_format": rec.source_format,
            }
            for rec in artifacts
        ],
        "files": [rec.filename for rec in artifacts] + ["metadata.json"],
    }
    atomic_write_text(
        target_dir / "metadata.json",
        json.dumps(meta_payload, indent=2, ensure_ascii=False, default=str),
    )
    return target_dir
